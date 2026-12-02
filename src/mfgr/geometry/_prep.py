"""Model preparation for the process families, run in the same sandbox as the analysis:
``python -m mfgr.geometry._prep <mode> <step> <out_step> <result.json> [thickness]``.

* ``fuse``: a stack of bodies (a sandwich panel modelled skin / core / skin) fused into
  the one panel it is, so its holes and outline are recognised once, through the stack;
* ``thicken``: a shell modelled as a surface (the moulded part's design intent) made into a
  closed solid of the declared laminate thickness, so it can be analysed and drawn.
"""

from __future__ import annotations

import json
import sys
import traceback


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
    mk = BRepOffsetAPI_MakeThickSolid()
    mk.MakeThickSolidBySimple(src, -float(thickness))  # inward: the model surface is the mould face
    mk.Build()
    if not mk.IsDone():
        raise RuntimeError("thickening the shell failed")
    out = mk.Shape()
    if count_solids(out) == 0:
        raise ValueError("thickening the shell gave no solid")
    _write(out, out_step)
    return {"faces": len(faces), "shells": len(shells)}


def main(argv: list[str]) -> int:
    mode, step_path, out_step, result_path = argv[1:5]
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
    with open(result_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv))
