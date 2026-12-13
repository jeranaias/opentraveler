"""Seeded synthetic job-shop parts: STEP + ground-truth JSON per part.

    python -m testbench.synth --n 1000 --seed 1 --out <dir> [--validate] [--workers 8]

Part ``i`` of seed ``s`` depends only on (s, i): any subset can be regenerated
and the truth JSON is byte-identical across runs.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import tempfile
from pathlib import Path

from testbench import TRUTH_SCHEMA

log = logging.getLogger(__name__)

# Fallback codes when mfgr is not installed; kept synced with demo_shop() at runtime.
_DEFAULT_SHOP_MATERIALS = frozenset({"AL6061-T6", "AL7075-T6", "SS304", "CS1018", "AS4140", "A36", "POM"})


def _load_shop_materials() -> set[str]:
    try:
        from mfgr.routing.shop import demo_shop
        return {m.code for m in demo_shop().materials}
    except ImportError:
        return set(_DEFAULT_SHOP_MATERIALS)


SHOP_MATERIALS = _load_shop_materials()

FAMILY_ORDER = ["plate", "l_bracket", "housing", "shaft", "bushing", "sheet_bracket", "weldment"]


def part_rng(seed: int, index: int) -> random.Random:
    return random.Random(f"mfgr-testbench:{seed}:{index}")


def family_for(index: int) -> str:
    """Round-robin so any N gives a balanced family mix."""
    return FAMILY_ORDER[index % len(FAMILY_ORDER)]


def step_path_for(out_dir: str | os.PathLike, truth: dict) -> Path:
    """Canonical STEP artifact path for a generated truth record."""
    return Path(out_dir) / "parts" / truth["step_file"]


def build_truth(index: int, seed: int, family: str, spec: dict, rng: random.Random) -> dict:
    from .families import FAMILIES, FINISHES
    from .truth import characteristics, cylinders_from_features, drawing_dims, r3

    code, _, materials = FAMILIES[family]
    pid = f"TB-{code}-{seed:02d}{index:04d}"
    mn, mx = spec["bbox"]["min"], spec["bbox"]["max"]
    if len(mn) != 3 or len(mx) != 3:
        raise ValueError(f"family={family} index={index}: expected 3D bbox min/max, got {len(mn)}/{len(mx)}")
    size = tuple(r3(b - a) for a, b in zip(mn, mx))
    feats = spec["features"].items
    chars = characteristics(feats, size)
    part_input = {
        "part_number": pid,
        "revision": "A",
        "description": spec["description"],
        "material": rng.choice(materials),
        "quantity": rng.choice([1, 5, 10, 25, 50, 100]),
        "finish": rng.choice(FINISHES) if family not in ("weldment",) else rng.choice([None, "paint"]),
    }
    ops = [dict(o) for o in spec["operations"]]
    expected_questions = []
    if part_input["material"] not in _load_shop_materials():
        expected_questions.append("material")
    fin = part_input["finish"]
    if fin and "anodize" in fin:
        # the demo shop has an outside anodize work center: after deburr, before inspection
        at = next((i for i, o in enumerate(ops) if o["kind"] == "inspect"), None)
        if at is None:
            raise ValueError(f"family={family} index={index}: no inspect operation in spec")
        base_template = {k: None for k in ops[0]} if ops else {}
        outside_op = {
            **base_template,
            "seq": 0,
            "kind": "outside",
            "description": f"Outside processing: {fin}",
            "setup_axis": None,
            "feature_ids": [],
        }
        ops.insert(at, outside_op)
    elif fin:
        expected_questions.append("finish")  # no work center for it: the draft must ask
    for i, o in enumerate(ops):
        o["seq"] = 10 * (i + 1)
    return {
        "schema": TRUTH_SCHEMA,
        "part_id": pid,
        "index": index,
        "seed": seed,
        "family": family,
        "step_file": f"{pid}.step",
        "part_input": part_input,
        "expected_questions": expected_questions,
        "params": spec["params"],
        "bodies": spec["bodies"],
        "bbox": {"min": [r3(v) for v in mn], "max": [r3(v) for v in mx]},
        "bbox_size": list(size),
        "volume_mm3": r3(spec["volume_mm3"]),
        "stock": spec["stock"],
        "is_rotational": spec["is_rotational"],
        "is_sheet_metal": spec["is_sheet_metal"],
        "sheet_thickness_mm": spec["sheet_thickness_mm"],
        "features": feats,
        "feature_counts": spec["features"].counts(),
        "operations_expected": ops,
        "characteristics_expected": chars,
        "characteristic_count": len(chars),
        "drawing_required_dims": drawing_dims(chars),
        "measure_checks": {"cylinders": cylinders_from_features(feats)},
    }


def _atomic_write_text(path: Path, text: str) -> None:
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            delete=False,
            prefix=f".{path.name}.",
            suffix=".tmp",
        ) as f:
            tmp_path = Path(f.name)
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def generate_one(index: int, seed: int, out_dir: str | os.PathLike, *, force: bool = True) -> dict:
    from build123d import export_step

    from .families import FAMILIES

    family = family_for(index)
    rng = part_rng(seed, index)
    shape, spec = FAMILIES[family][1](rng)
    truth = build_truth(index, seed, family, spec, rng)
    if truth["volume_mm3"] <= 0:
        raise ValueError(f"{truth['part_id']}: non-positive volume {truth['volume_mm3']}")
    if not all(s > 0 for s in truth["bbox_size"]):
        raise ValueError(f"{truth['part_id']}: degenerate bbox size {truth['bbox_size']}")
    if truth["characteristic_count"] != len(truth["characteristics_expected"]):
        raise ValueError(f"{truth['part_id']}: characteristic_count mismatch")

    parts_dir = Path(out_dir) / "parts"
    parts_dir.mkdir(parents=True, exist_ok=True)
    step_dst = parts_dir / truth["step_file"]
    json_dst = parts_dir / f"{truth['part_id']}.json"
    if not force and (step_dst.exists() or json_dst.exists()):
        raise FileExistsError(f"part artifacts already exist for {truth['part_id']} (pass force=True to overwrite)")

    step_tmp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=parts_dir, delete=False, prefix=f".{step_dst.name}.", suffix=".step.tmp"
        ) as stmp:
            step_tmp = Path(stmp.name)
        export_step(shape, str(step_tmp))
        if not step_tmp.exists() or step_tmp.stat().st_size <= 0:
            raise RuntimeError(f"{truth['part_id']}: STEP export produced empty file")
        os.replace(step_tmp, step_dst)
        step_tmp = None
    finally:
        if step_tmp is not None:
            step_tmp.unlink(missing_ok=True)

    _atomic_write_text(json_dst, json.dumps(truth, indent=1, sort_keys=True))
    return truth


def load_truths(out_dir: str | os.PathLike) -> list[dict]:
    parts = Path(out_dir) / "parts"
    out: list[dict] = []
    for p in sorted(parts.glob("TB-*.json")):
        try:
            t = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("skipping unreadable truth file %s: %s", p.name, exc)
            continue
        if (
            not isinstance(t, dict)
            or t.get("schema") != TRUTH_SCHEMA
            or not isinstance(t.get("seed"), int)
            or not isinstance(t.get("index"), int)
        ):
            log.warning("skipping non-truth JSON file %s", p.name)
            continue
        out.append(t)
    return sorted(out, key=lambda t: (t["seed"], t["index"]))


def synth_code_digest() -> str:
    h = hashlib.sha256()
    here = Path(__file__).resolve().parent
    for fname in ("__init__.py", "families.py", "truth.py", "cli.py"):
        fp = here / fname
        if fp.exists():
            h.update(fp.read_bytes())
    return h.hexdigest()[:12]
