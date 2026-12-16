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
import math
import os
import sys
import tempfile
import traceback
from pathlib import Path

log = logging.getLogger(__name__)

MAX_THICKNESS_MM = 500.0


def _list_of_shape():
    try:  # OCP < 7.8
        from OCP.TopTools import TopTools_ListOfShape
    except ImportError:  # OCP 7.8+
        from OCP.collections import List_TopoDS_Shape as TopTools_ListOfShape
    return TopTools_ListOfShape


def _write(shape, out_step: str) -> None:
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    out = Path(out_step)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=out.parent, prefix=f".{out.name}.", suffix=".step", delete=False
        ) as fh:
            tmp_path = fh.name
        w = STEPControl_Writer()
        w.Transfer(shape, STEPControl_AsIs)
        if w.Write(tmp_path) != IFSelect_RetDone:
            raise RuntimeError(f"could not write {out_step}")
        with open(tmp_path, "rb") as fh:
            os.fsync(fh.fileno())
        os.replace(tmp_path, out)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError as exc:
                log.debug("Failed to unlink temporary STEP %s: %s", tmp_path, exc)


def _fuse_solids(sols: list):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain

    TopTools_ListOfShape = _list_of_shape()
    args = TopTools_ListOfShape()
    args.Append(sols[0])
    tools = TopTools_ListOfShape()
    for s in sols[1:]:
        tools.Append(s)
    op = BRepAlgoAPI_Fuse()
    op.SetArguments(args)
    op.SetTools(tools)
    op.Build()
    if not op.IsDone():
        raise RuntimeError("fuse failed")
    u = ShapeUpgrade_UnifySameDomain(op.Shape(), True, True, True)
    u.Build()
    return u.Shape()


def fuse(step_path: str, out_step: str, allow_disjoint: bool = False) -> dict:
    from OCP.TopAbs import TopAbs_SOLID

    from ._occ import count_solids, sub_shapes
    from ._step import load_shape

    shape = load_shape(step_path)
    sols = sub_shapes(shape, TopAbs_SOLID)
    if len(sols) < 2:
        raise ValueError("nothing to fuse: the model has one body")
    out = _fuse_solids(sols)
    n = count_solids(out)
    warnings: list[str] = []
    if n != 1:
        msg = f"the bodies do not fuse into one panel ({n} bodies after fusing)"
        if not allow_disjoint:
            raise ValueError(msg)
        log.warning("%s; writing %d disjoint bodies as requested", msg, n)
        warnings.append(msg)
    _write(out, out_step)
    return {"bodies_in": len(sols), "bodies_out": n, "warnings": warnings}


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
        uv = _interior_uv(f, ad)
        if uv is None:
            continue
        u, v = uv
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
    cast_solid = getattr(TopoDS, "Solid_s", None)
    if cast_solid is None or not callable(cast_solid):
        cast_solid = TopoDS.Solid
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


def _thicken_single_shell(src, t: float):
    from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeThickSolid

    from ._occ import count_solids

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
    return chosen


def _sewn_components(sewn) -> list:
    """Return shells plus any standalone faces in ``sewn`` not belonging to a shell."""
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL
    from OCP.TopExp import TopExp

    from ._occ import TopTools_IndexedMapOfShape, sub_shapes

    shells = sub_shapes(sewn, TopAbs_SHELL)
    if not shells:
        return sub_shapes(sewn, TopAbs_FACE)
    in_shells = TopTools_IndexedMapOfShape()
    for sh in shells:
        TopExp.MapShapes_s(sh, TopAbs_FACE, in_shells)
    standalone = [f for f in sub_shapes(sewn, TopAbs_FACE) if in_shells.FindIndex(f) == 0]
    return list(shells) + standalone


def thicken(step_path: str, out_step: str, thickness: float) -> dict:
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL

    from ._occ import bbox, sub_shapes
    from ._step import load_shape

    if isinstance(thickness, bool) or not math.isfinite(thickness) or thickness <= 0:
        raise ValueError("a shell needs a finite positive thickness")
    if thickness > MAX_THICKNESS_MM:
        raise ValueError(f"thickness {thickness:g} mm exceeds maximum supported thickness ({MAX_THICKNESS_MM:g} mm)")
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
    components = _sewn_components(sewn)
    if not components:
        raise ValueError("the model has no shell or surface to thicken after sewing")

    t = float(thickness)
    lo, hi = bbox(sewn)
    dims = [float(x) for x in hi - lo]
    max_dim = max(dims)
    min_dim = min(dims)
    if max_dim > 0 and min_dim > 1.0 and t >= max_dim:
        raise ValueError(f"thickness {t:g} mm exceeds shell bounding extent ({max_dim:g} mm)")

    if len(components) == 1:
        out_solid, used_offset, used_vol = _thicken_single_shell(components[0], t)
    else:
        log.warning("thickening %d shells individually before fusing", len(components))
        thick_solids = []
        used_offsets = []
        for idx, sh in enumerate(components):
            try:
                sol, off, _ = _thicken_single_shell(sh, t)
            except Exception as exc:
                raise ValueError(f"shell has {len(components)} shells; failed on shell {idx}: {exc}") from exc
            thick_solids.append(sol)
            used_offsets.append(off)
        fused = _fuse_solids(thick_solids)
        oriented = _validate_and_orient_solid(fused)
        if oriented is None:
            raise ValueError(
                f"shell has {len(components)} shells; thickening and fusing did not yield one valid solid"
            )
        out_solid, used_vol = oriented
        used_offset = used_offsets[0]

    _write(out_solid, out_step)
    return {
        "faces": len(faces),
        "shells": len(shells),
        "offset_mm": float(used_offset),
        "volume_mm3": round(used_vol, 3),
    }


def _write_result_json(res: Path, payload: dict) -> int | None:
    tmp = Path(f"{res}.tmp")
    tmp.unlink(missing_ok=True)
    try:
        res.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, res)
        return None
    except OSError as exc:
        err_msg = f"failed to write result JSON: {type(exc).__name__}: {exc}"
        sys.stderr.write(json.dumps({"ok": False, "error": err_msg}) + "\n")
        return 4
    finally:
        tmp.unlink(missing_ok=True)


def main(argv: list[str]) -> int:
    if len(argv) < 5:
        err = "usage: _prep <mode> <step> <out_step> <result.json> [thickness|--allow-disjoint]"
        sys.stderr.write(json.dumps({"ok": False, "error": err}) + "\n")
        return 2

    mode, step_path, out_step, result_path = argv[1:5]
    extra = argv[5:]
    res = Path(result_path)
    res.unlink(missing_ok=True)
    Path(f"{res}.tmp").unlink(missing_ok=True)
    try:
        if mode == "fuse":
            allow_disjoint = "--allow-disjoint" in extra
            info = fuse(step_path, out_step, allow_disjoint=allow_disjoint)
        elif mode == "thicken":
            if not extra:
                raise ValueError("thicken requires a positive thickness argument")
            info = thicken(step_path, out_step, float(extra[0]))
        else:
            raise ValueError(f"unknown mode {mode}")
        payload, rc = {"ok": True, "info": info}, 0
    except Exception as exc:  # report, never raise across the process boundary
        Path(out_step).unlink(missing_ok=True)
        payload = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc(limit=8)}
        rc = 3
    write_rc = _write_result_json(res, payload)
    if write_rc is not None:
        return write_rc
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv))
