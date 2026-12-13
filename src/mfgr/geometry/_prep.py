"""Model preparation for the process families, run in the same sandbox as the analysis:
``python -m mfgr.geometry._prep <mode> <step> <out_step> <result.json> [thickness]``.

* ``fuse``: a stack of bodies (a sandwich panel modelled skin / core / skin) fused into
  the one panel it is, so its holes and outline are recognised once, through the stack;
* ``thicken``: a shell modelled as a surface (the moulded part's design intent) made into a
  closed solid of the declared laminate thickness, so it can be analysed and drawn.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import traceback
from pathlib import Path

log = logging.getLogger(__name__)


def _write(shape, out_step: str) -> None:
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    w = STEPControl_Writer()
    w.Transfer(shape, STEPControl_AsIs)
    if w.Write(out_step) != IFSelect_RetDone:
        raise RuntimeError(f"could not write {out_step}")


def fuse(step_path: str, out_step: str) -> dict:
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
    from OCP.TopAbs import TopAbs_SOLID

    from ._occ import count_solids, sub_shapes
    from ._step import load_shape

    shape = load_shape(step_path)
    sols = sub_shapes(shape, TopAbs_SOLID)
    if len(sols) < 2:
        raise ValueError("nothing to fuse: the model has one body")
    acc = sols[0]
    for s in sols[1:]:
        op = BRepAlgoAPI_Fuse(acc, s)
        if not op.IsDone():
            raise RuntimeError("fuse failed")
        acc = op.Shape()
    u = ShapeUpgrade_UnifySameDomain(acc, True, True, True)
    u.Build()
    out = u.Shape()
    n = count_solids(out)
    if n != 1:
        raise ValueError(f"the bodies do not fuse into one panel ({n} bodies after fusing)")
    _write(out, out_step)
    return {"bodies_in": len(sols)}


def _shell_outward_score(shape) -> float:
    """Positive when face normals point predominantly away from the shape's bbox centroid."""
    import numpy as np
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.TopAbs import TopAbs_FACE

    from ._occ import _FACE, _interior_uv, _normal, area_and_centroid, bbox, sub_shapes, vec

    lo, hi = bbox(shape)
    center = 0.5 * (lo + hi)
    dot_sum = 0.0
    for raw_face in sub_shapes(shape, TopAbs_FACE):
        f = _FACE(raw_face)
        ad = BRepAdaptor_Surface(f)
        u, v = _interior_uv(f, ad)
        n = _normal(ad, f, u, v)
        if n is None:
            continue
        p = vec(ad.Value(u, v))
        area = area_and_centroid(f)[0]
        dot_sum += area * float(np.dot(n, p - center))
    return dot_sum


def _validate_and_orient_solid(shape):
    """Ensure ``shape`` has exactly one valid, outward-oriented (positive-volume) solid."""
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepGProp import BRepGProp
    from OCP.BRepLib import BRepLib
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopoDS import TopoDS

    from ._occ import count_solids, sub_shapes

    if count_solids(shape) != 1:
        return None
    sols = sub_shapes(shape, TopAbs_SOLID)
    if len(sols) != 1:
        return None
    cast_solid = getattr(TopoDS, "Solid_s", None) or TopoDS.Solid
    solid = cast_solid(sols[0])

    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(solid, props)
    vol = float(props.Mass())
    if vol < 0:
        BRepLib.OrientClosedSolid_s(solid)
        props = GProp_GProps()
        BRepGProp.VolumeProperties_s(solid, props)
        vol = float(props.Mass())
    if vol <= 1e-6:
        return None
    if not BRepCheck_Analyzer(solid).IsValid():
        return None
    return solid, vol


def thicken(step_path: str, out_step: str, thickness: float) -> dict:
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing
    from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeThickSolid
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL

    from ._occ import count_solids, sub_shapes
    from ._step import load_shape

    if not thickness or thickness <= 0:
        raise ValueError("a shell needs a positive thickness")
    shape = load_shape(step_path)
    faces = sub_shapes(shape, TopAbs_FACE)
    if not faces:
        raise ValueError("the model has no surfaces to thicken")
    sew = BRepBuilderAPI_Sewing(1e-3)
    for f in faces:
        sew.Add(f)
    sew.Perform()
    sewn = sew.SewedShape()
    shells = sub_shapes(sewn, TopAbs_SHELL)
    src = shells[0] if len(shells) == 1 else sewn

    t = float(thickness)
    score = _shell_outward_score(src)
    # Inward thickening opposes face normals when normals face outward (score >= 0),
    # and follows face normals when the shell's normals were modeled inward (score < 0).
    primary = t if score < -1e-6 else -t
    fallback = -primary

    chosen = None
    last_reason = "thickening the shell failed"
    for offset in (primary, fallback):
        mk = BRepOffsetAPI_MakeThickSolid()
        try:
            mk.MakeThickSolidBySimple(src, offset)
            mk.Build()
        except Exception as exc:
            last_reason = f"thickening the shell failed ({type(exc).__name__}: {exc})"
            log.warning("MakeThickSolidBySimple(offset=%g) raised %s", offset, exc)
            continue
        if not mk.IsDone():
            last_reason = "thickening the shell failed"
            continue
        cand = mk.Shape()
        n_sols = count_solids(cand)
        if n_sols == 0:
            last_reason = "thickening the shell gave no solid"
            continue
        if n_sols != 1:
            last_reason = f"thickening the shell gave {n_sols} solids (expected 1)"
            continue
        oriented = _validate_and_orient_solid(cand)
        if oriented is None:
            last_reason = "thickening the shell produced an invalid or non-positive-volume solid"
            continue
        chosen = (oriented[0], offset, oriented[1])
        break

    if chosen is None:
        raise ValueError(last_reason) if "solid" in last_reason else RuntimeError(last_reason)

    out_solid, used_offset, used_vol = chosen
    _write(out_solid, out_step)
    return {
        "faces": len(faces),
        "shells": len(shells),
        "offset_mm": float(used_offset),
        "volume_mm3": round(used_vol, 3),
    }


def main(argv: list[str]) -> int:
    mode, step_path, out_step, result_path = argv[1:5]
    res = Path(result_path)
    tmp = Path(f"{result_path}.tmp")
    res.unlink(missing_ok=True)
    tmp.unlink(missing_ok=True)
    try:
        if mode == "fuse":
            info = fuse(step_path, out_step)
        elif mode == "thicken":
            info = thicken(step_path, out_step, float(argv[5]))
        else:
            raise ValueError(f"unknown mode {mode}")
        payload, rc = {"ok": True, "info": info}, 0
    except Exception as exc:  # report, never raise across the process boundary
        payload = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc(limit=8)}
        rc = 3
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, res)
    finally:
        tmp.unlink(missing_ok=True)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv))
