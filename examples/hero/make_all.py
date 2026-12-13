"""Build every hero part into examples/hero/out/ (STEP) and optionally render PNGs.

usage: python examples/hero/make_all.py [--render] [--only name,name]
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib
import json
import math
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))

PARTS = [
    "robot_elbow_bracket",
    "gearbox_housing",
    "quad_motor_mount",
    "spindle_shaft",
    "sheet_enclosure",
    "heatsink_block",
    "pump_hub",
    "welded_bracket",
]

ALUMINIUM = (0.80, 0.83, 0.87)   # cool silver
STEEL = (0.56, 0.61, 0.68)       # darker blue-grey
STAINLESS = (0.78, 0.76, 0.72)   # slightly warm
COLORS = {  # rendering only
    "robot_elbow_bracket": ALUMINIUM,
    "gearbox_housing": (0.76, 0.78, 0.81),
    "quad_motor_mount": ALUMINIUM,
    "spindle_shaft": STEEL,
    "sheet_enclosure": ALUMINIUM,
    "heatsink_block": ALUMINIUM,
    "pump_hub": STAINLESS,
    "welded_bracket": STEEL,
}


def _validate_rotations(rotations) -> list[tuple[object, float]]:
    """Validate RENDER_ROTATE contract: sequence of (axis, angle_degrees) 2-tuples."""
    if rotations is None:
        return []
    if isinstance(rotations, (str, bytes)):
        raise ValueError("RENDER_ROTATE must be a sequence of (axis, angle_deg) pairs")
    validated: list[tuple[object, float]] = []
    for item in rotations:
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            raise ValueError(f"invalid RENDER_ROTATE entry {item!r}: expected (axis, angle_deg)")
        axis, angle = item
        if isinstance(angle, bool) or not isinstance(angle, (int, float)) or not math.isfinite(float(angle)):
            raise ValueError(f"invalid RENDER_ROTATE angle {angle!r}: expected finite degrees")
        validated.append((axis, float(angle)))
    return validated


def _atomic_write_text(path: Path, text: str) -> None:
    tmp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
        ) as fh:
            tmp_name = fh.name
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
        tmp_name = None
    finally:
        if tmp_name is not None:
            Path(tmp_name).unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--render", action="store_true", help="also write img/<name>.png and img/<name>_dark.png")
    ap.add_argument("--only", default="", help="comma-separated part names")
    ap.add_argument("--out", default=str(HERE / "out"), help="output directory for STEP and summary.json")
    args = ap.parse_args(argv)

    out = Path(args.out)
    img = HERE / "img"
    out.mkdir(parents=True, exist_ok=True)

    if args.only:
        requested = [t.strip() for t in args.only.split(",") if t.strip()]
        if not requested:
            print("error: --only specified no valid part names", file=sys.stderr)
            return 2
        unknown = [t for t in requested if t not in PARTS]
        if unknown:
            print(f"error: unknown part(s): {', '.join(unknown)}", file=sys.stderr)
            return 2
        names = [n for n in PARTS if n in requested]
    else:
        names = list(PARTS)
    if not names:
        print("error: empty build set", file=sys.stderr)
        return 2

    # Prune stale *.step artifacts that are no longer part of PARTS (or not in full build)
    active_set = set(PARTS) if args.only else set(names)
    for old_step in sorted(out.glob("*.step")):
        if old_step.stem not in active_set:
            print(f"prune stale {old_step.name}")
            old_step.unlink(missing_ok=True)

    from _common import clear_skipped_ops, save, skipped_ops, valid

    render_fn = None
    if args.render:
        from render import render as render_fn

    summary, failed = {}, []
    for name in names:
        t0 = time.monotonic()
        clear_skipped_ops()
        try:
            mod = importlib.import_module(name)
            part = mod.build()
            if not valid(part):
                raise RuntimeError("shape is not valid")
            if part.volume <= 0 or len(part.solids()) < 1:
                raise RuntimeError(f"degenerate shape: volume={part.volume}, solids={len(part.solids())}")
            bb = part.bounding_box()
            if any(s <= 0 for s in (bb.size.X, bb.size.Y, bb.size.Z)):
                raise RuntimeError(f"degenerate bounding box: {(bb.size.X, bb.size.Y, bb.size.Z)}")
            step = save(part, name, out)
            if not step.is_file() or step.stat().st_size <= 0:
                raise RuntimeError(f"exported STEP missing or empty: {step}")
            step_sha = hashlib.sha256(step.read_bytes()).hexdigest()
            try:
                step_rel = str(step.relative_to(HERE))
            except ValueError:
                step_rel = step.name
            info = {
                "step": step_rel,
                "sha256": step_sha,
                "units": "mm",
                "volume_mm3": round(part.volume, 1),
                "faces": len(part.faces()),
                "solids": len(part.solids()),
                "bbox_mm": [round(bb.size.X, 2), round(bb.size.Y, 2), round(bb.size.Z, 2)],
            }
            skips = skipped_ops()
            if skips:
                info["skipped_ops"] = skips
            if args.render and render_fn is not None:
                rotations = _validate_rotations(getattr(mod, "RENDER_ROTATE", []))
                shape = part
                for axis, angle_deg in rotations:
                    shape = shape.rotate(axis, angle_deg)
                img.mkdir(exist_ok=True)
                render_fn(shape, img / f"{name}.png", view=getattr(mod, "VIEW", (1, -1.3, 1)),
                          color=COLORS.get(name, (0.74, 0.77, 0.81)), dark_variant=img / f"{name}_dark.png")
            info["seconds"] = round(max(0.0, time.monotonic() - t0), 1)
            summary[name] = info
            print(f"OK   {name}: {info}")
        except Exception:  # noqa: BLE001
            failed.append(name)
            print(f"FAIL {name}\n{traceback.format_exc()}")

    payload = {
        "generated_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "units": "mm",
        "parts": summary,
        "failed": failed,
    }
    _atomic_write_text(out / "summary.json", json.dumps(payload, indent=2) + "\n")
    print(f"SUMMARY built={len(summary)} failed={len(failed)} {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
