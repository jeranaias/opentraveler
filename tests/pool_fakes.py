"""Worker-side fakes for the job runner tests: handlers the pool runs in its worker processes
(importable by dotted path), and a fake drafting module with the same handler names as
mfgr.jobs.tasks. Synthetic data only."""

from __future__ import annotations

import os
import time
from pathlib import Path

import numpy as np


def square(args: dict, progress) -> int:
    progress("squaring")
    return args["x"] * args["x"]


def crash(args: dict, progress) -> None:
    progress("sectioning")
    os._exit(7)


def hang(args: dict, progress) -> None:
    progress("sleeping")
    time.sleep(3600)


def boom(args: dict, progress) -> None:
    progress("routing")
    raise ValueError("no work center for this")


def pid(args: dict, progress) -> int:
    return os.getpid()


def slow(args: dict, progress) -> int:
    progress("waiting")
    time.sleep(args.get("s", 1.0))
    return args.get("x", 0)


# ---------- a fake drafting module (Service(job_tasks="pool_fakes")) ----------

def _cube_glb(path: Path, size: float) -> None:
    from mfgr.assets import write_glb

    v = np.array([[x, y, z] for x in (0, size) for y in (0, size) for z in (0, size)], dtype=float)
    f = np.array([[0, 1, 3], [0, 3, 2], [4, 6, 7], [4, 7, 5], [0, 4, 5], [0, 5, 1],
                  [2, 3, 7], [2, 7, 6], [0, 2, 6], [0, 6, 4], [1, 5, 7], [1, 7, 3]])
    write_glb(path, v, f)


def _stages(progress):
    import api_fakes as af

    def analyze(step_path, out_dir):
        progress("analysing the model")
        geo = af.analyze(step_path, out_dir)
        glb = Path(out_dir) / "model.glb"
        _cube_glb(glb, 10.0 + (len(step_path) % 7))
        return geo

    def drawing(*a):
        progress("drawing")
        return af.draft_drawing(*a)

    return af.fake_stages(analyze=analyze, draft_drawing=drawing)


def _step_action(step_path: str, progress) -> None:
    text = Path(step_path).read_bytes()[:2048]
    if b"FAKE_CRASH" in text:
        progress("sectioning")
        os._exit(9)
    if b"FAKE_HANG" in text:
        progress("projecting views")
        time.sleep(3600)


def _finish(d, args: dict) -> dict:
    from mfgr.assets import build_assets

    manifest = build_assets(d, args["out_dir"], args["assets_dir"]) if args.get("assets_dir") else {}
    return {"draft": d.model_dump_json(), "gate": None, "assets": manifest}


def draft(args: dict, progress) -> dict:
    from mfgr import pipeline
    from mfgr.model import PartInput

    part = PartInput.model_validate(args["part"])
    _step_action(part.step_path, progress)
    if os.environ.get("MFGR_FAKE_SLOW_S"):
        time.sleep(float(os.environ["MFGR_FAKE_SLOW_S"]))
    d = pipeline.run(part, args["out_dir"], _stages(progress), draft_id=args["draft_id"])
    return _finish(d, args)


def redraw(args: dict, progress) -> dict:
    from mfgr import pipeline
    from mfgr.model import Draft

    d = Draft.model_validate_json(args["draft"])
    drawing = pipeline.redraw(d, args["out_dir"], _stages(progress))
    out = _finish(d.model_copy(update={"drawing": drawing}), args)
    out["drawing"] = drawing.model_dump_json()
    return out


def redraft(args: dict, progress) -> dict:
    from mfgr import pipeline
    from mfgr.model import Draft

    d = Draft.model_validate_json(args["draft"])
    return _finish(pipeline.redraft(d, args["out_dir"], _stages(progress)), args)


def derive(args: dict, progress) -> dict:
    from mfgr.model import Draft

    return _finish(Draft.model_validate_json(args["draft"]), args)


def gate(args: dict, progress) -> dict:
    return {"gate": {"ok": True, "critical": 0, "major": 0, "minor": 0}}


def hog(args: dict, progress) -> None:
    progress("allocating")
    keep = []
    for _ in range(64):
        keep.append(np.ones(128 * 1024 * 1024 // 8))  # 128 MB each, touched: 8 GB in all
    return None
