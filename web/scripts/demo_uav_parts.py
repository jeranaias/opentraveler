"""Generate 3 synthetic small-UAV airframe parts from build123d geometric primitives
and sync checker-passed hero drawing sheets for the web UI's mock mode (web/src/mock/hero/).

Usage:
    uv run python web/scripts/demo_uav_parts.py

All geometry is 100% synthetic code-generated primitives (cylinders, boxes, pockets, holes):
  - UAV-101 (uav_motor_firewall) : flanged circular motor firewall bulkhead with central bore & 4-bolt pattern
  - UAV-102 (uav_wing_rib)       : milled wing rib bulkhead with spar bore & pocket
  - UAV-103 (uav_avionics_tray)  : pocketed avionics mounting tray with corner holes
"""

from __future__ import annotations

from datetime import datetime, timezone
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
HERO = ROOT / "examples" / "hero"
MOCK_HERO = ROOT / "web" / "src" / "mock" / "hero"
CHECKED = ROOT / "docs" / "samples" / "checked"
STATUS_DRAWINGS = ROOT / "docs" / "status" / "drawings.json"

if importlib.util.find_spec("mfgr") is None and str(ROOT / "src") not in sys.path:
    sys.path.append(str(ROOT / "src"))
if str(HERO) not in sys.path:
    sys.path.append(str(HERO))


def _build_motor_firewall():
    """Synthetic rectangular motor firewall bulkhead (110 x 86 x 10 mm, R6 corners, Ø24 center bore, 4x Ø5 mount holes)."""
    from build123d import Align, Box, BuildPart, Cylinder, Locations, Mode, fillet

    with BuildPart() as p:
        Box(110.0, 86.0, 10.0, align=(Align.CENTER, Align.CENTER, Align.MIN))
        fillet(p.edges().filter_by(lambda e: abs(e.length - 10.0) < 0.2), radius=6.0)
        Cylinder(radius=12.0, height=12.0, align=(Align.CENTER, Align.CENTER, Align.MIN), mode=Mode.SUBTRACT)
        for x in (-40.0, 40.0):
            for y in (-28.0, 28.0):
                with Locations((x, y, 0.0)):
                    Cylinder(radius=2.5, height=12.0, align=(Align.CENTER, Align.CENTER, Align.MIN), mode=Mode.SUBTRACT)
    return p.part


def _build_wing_rib():
    """Synthetic milled wing rib bulkhead (150 x 64 x 10 mm) with spar bore, pocket, and 4 mount holes."""
    from build123d import Align, Box, BuildPart, Cylinder, Locations, Mode, fillet

    with BuildPart() as p:
        Box(150.0, 64.0, 10.0, align=(Align.CENTER, Align.CENTER, Align.MIN))
        fillet(p.edges().filter_by(lambda e: abs(e.length - 10.0) < 0.2), radius=5.0)
        with Locations((-25.0, 0.0, 0.0)):
            Cylinder(radius=8.0, height=12.0, align=(Align.CENTER, Align.CENTER, Align.MIN), mode=Mode.SUBTRACT)
        with Locations((32.0, 0.0, 4.0)):
            Box(58.0, 32.0, 8.0, align=(Align.CENTER, Align.CENTER, Align.MIN), mode=Mode.SUBTRACT)
        for x in (-62.0, 62.0):
            for y in (-20.0, 20.0):
                with Locations((x, y, 0.0)):
                    Cylinder(radius=2.5, height=12.0, align=(Align.CENTER, Align.CENTER, Align.MIN), mode=Mode.SUBTRACT)
    return p.part


def _build_avionics_tray():
    """Synthetic avionics mounting tray (130 x 84 x 8 mm) with central pocket and 4 corner mount holes."""
    from build123d import Align, Box, BuildPart, Cylinder, Locations, Mode, fillet

    with BuildPart() as p:
        Box(130.0, 84.0, 8.0, align=(Align.CENTER, Align.CENTER, Align.MIN))
        fillet(p.edges().filter_by(lambda e: abs(e.length - 8.0) < 0.2), radius=4.0)
        with Locations((0.0, 0.0, 3.0)):
            Box(92.0, 52.0, 6.0, align=(Align.CENTER, Align.CENTER, Align.MIN), mode=Mode.SUBTRACT)
        for x in (-54.0, 54.0):
            for y in (-32.0, 32.0):
                with Locations((x, y, 0.0)):
                    Cylinder(radius=2.25, height=10.0, align=(Align.CENTER, Align.CENTER, Align.MIN), mode=Mode.SUBTRACT)
    return p.part


UAV_SPECS = [
    {
        "folder": "uav_motor_firewall",
        "part_number": "UAV-101",
        "revision": "A",
        "description": "Motor firewall bulkhead",
        "material": "AL6061-T6",
        "finish": "Clear anodize",
        "quantity": 25,
        "project": "Mini UAV Airframe",
        "builder": _build_motor_firewall,
        "color": (0.78, 0.82, 0.86),
        "view": (1.0, -1.25, 0.9),
        "notes": ["1. Break sharp edges 0.25 mm max.", "2. Deburr all mounting holes."],
    },
    {
        "folder": "uav_wing_rib",
        "part_number": "UAV-102",
        "revision": "A",
        "description": "Milled wing rib bulkhead",
        "material": "AL7075-T6",
        "finish": "Clear anodize",
        "quantity": 20,
        "project": "Mini UAV Airframe",
        "builder": _build_wing_rib,
        "color": (0.80, 0.83, 0.87),
        "view": (0.9, -1.3, 1.0),
        "notes": ["1. Break sharp edges 0.25 mm max.", "2. Deburr lightening pocket and mounting bores."],
    },
    {
        "folder": "uav_avionics_tray",
        "part_number": "UAV-103",
        "revision": "A",
        "description": "Avionics mounting tray",
        "material": "AL6061-T6",
        "finish": "Black anodize",
        "quantity": 15,
        "project": "Mini UAV Airframe",
        "builder": _build_avionics_tray,
        "color": (0.74, 0.78, 0.82),
        "view": (1.0, -1.25, 0.95),
        "notes": ["1. Break sharp edges 0.25 mm max.", "2. Corner mounting holes on 108 x 64 mm pattern."],
    },
]


def _validate_rel_subpath(raw: Any, name: str) -> Path | None:
    if not isinstance(raw, str) or not raw.strip():
        print(f"warning: skipping {name}: empty or non-string value {raw!r}", file=sys.stderr)
        return None
    p = Path(raw.strip())
    if p.is_absolute() or ".." in p.parts:
        print(f"warning: skipping unsafe {name} path traversal candidate: {raw!r}", file=sys.stderr)
        return None
    return p


def sync_checked_hero_drawings() -> int:
    """Sync verified checker-passed hero drawing SVGs and real lint verdicts into web/src/mock/hero/."""
    from mfgr.api.service import lint_drawing
    from mfgr.model import Draft

    if not STATUS_DRAWINGS.exists():
        print(f"warning: status file missing ({STATUS_DRAWINGS}); keeping existing mock drawings", file=sys.stderr)
        return 0
    try:
        status = json.loads(STATUS_DRAWINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"warning: could not parse {STATUS_DRAWINGS}: {exc}", file=sys.stderr)
        return 0
    if not isinstance(status, dict) or status.get("hold"):
        print(f"warning: {STATUS_DRAWINGS} is on hold or malformed; skipped drawing sync", file=sys.stderr)
        return 0
    passed = status.get("passed", [])
    if not isinstance(passed, list):
        print(f"warning: {STATUS_DRAWINGS} 'passed' field is not a list; skipped", file=sys.stderr)
        return 0

    root_real = ROOT.resolve()
    hero_real = MOCK_HERO.resolve()
    synced_at = datetime.now(timezone.utc).isoformat()
    count = 0
    for item in passed:
        if not isinstance(item, dict):
            continue
        sheet_rel = _validate_rel_subpath(item.get("sheet"), "sheet")
        svg_rel = _validate_rel_subpath(item.get("svg"), "svg")
        if sheet_rel is None or svg_rel is None:
            continue
        src_svg = (root_real / svg_rel).resolve()
        dst_dir = (hero_real / sheet_rel).resolve()
        if not src_svg.is_relative_to(root_real) or not dst_dir.is_relative_to(hero_real):
            print(f"warning: rejected escaped path pair sheet={item.get('sheet')!r} svg={item.get('svg')!r}", file=sys.stderr)
            continue
        if not src_svg.is_file() or not dst_dir.is_dir():
            continue
        dj = dst_dir / "draft.json"
        if not dj.exists():
            continue
        data = json.loads(dj.read_text(encoding="utf-8"))
        part_num = str(data.get("part", {}).get("part_number") or "")
        part_rev = str(data.get("part", {}).get("revision") or "")
        svg_text = src_svg.read_text(encoding="utf-8")
        if part_num and part_num not in svg_text and str(item.get("part_number") or "") != part_num:
            print(f"warning: skipping {sheet_rel}: SVG {svg_rel} does not reference part {part_num} {part_rev}", file=sys.stderr)
            continue

        dst_svg = dst_dir / "drawing.svg"
        shutil.copyfile(src_svg, dst_svg)
        draft_obj = Draft.model_validate(data)
        linted = lint_drawing(
            draft_obj.model_copy(
                update={
                    "drawing": draft_obj.drawing.model_copy(update={"svg_path": str(dst_svg)})
                }
            )
        )
        round_val = item.get("round", status.get("round"))
        if isinstance(round_val, (int, str)):
            linted["round"] = round_val
        data["drawing_checker"] = linted
        data["synced_at"] = synced_at
        if isinstance(data.get("drawing"), dict):
            lint_ok = bool(linted.get("ok"))
            data["drawing"]["confidence"] = {
                **(data["drawing"].get("confidence") or {}),
                "score": 0.96 if lint_ok else 0.4,
                "ready": lint_ok,
                "reasons": [
                    (
                        f"drawing checker passed (c={linted.get('critical', 0)}, "
                        f"M={linted.get('major', 0)}, m={linted.get('minor', 0)})"
                    )
                ],
            }
        dj.write_text(json.dumps(data, indent=1), encoding="utf-8")
        count += 1
    return count


def main() -> int:
    import _common
    import render as render_mod

    hero_real = HERO.resolve()
    if not Path(_common.__file__).resolve().is_relative_to(hero_real) or not Path(render_mod.__file__).resolve().is_relative_to(hero_real):
        raise RuntimeError(f"Expected _common and render modules from {hero_real}")

    save = _common.save
    render = render_mod.render
    from mfgr.api.service import lint_drawing
    from mfgr.drawing import draft_drawing
    from mfgr.geometry import analyze
    from mfgr.inspection import draft_plan
    from mfgr.model import Confidence, Draft, DraftStatus, Drawing, PartInput
    from mfgr.routing import Calibrator, draft_routing
    from mfgr.routing.synthetic import synthetic_history
    from mfgr.shopconf.store import seed_shop

    t0 = time.time()
    shop = seed_shop(sample=True)
    cal = Calibrator(synthetic_history(shop, n_parts=200, seed=1))
    degraded = 0
    failed = 0
    synced_at = datetime.now(timezone.utc).isoformat()

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_str:
        tmp = Path(tmp_str)
        for spec in UAV_SPECS:
            ts = time.time()
            name = spec["folder"]
            stage_dir = tmp / f"stage_{name}"
            stage_dir.mkdir(parents=True, exist_ok=True)
            try:
                shape = spec["builder"]()
                step = save(shape, name, tmp)
                created_files: list[str] = []

                part = PartInput(
                    part_number=spec["part_number"],
                    revision=spec["revision"],
                    description=spec["description"],
                    material=spec["material"],
                    finish=spec["finish"],
                    quantity=spec["quantity"],
                    project=spec["project"],
                    step_path=None,
                    notes=spec["notes"],
                )
                geo = analyze(str(step), str(stage_dir))
                has_glb = (stage_dir / "model.glb").is_file()
                if has_glb:
                    created_files.append("model.glb")
                geo = geo.model_copy(
                    update={
                        "glb_path": f"out/{name}/model.glb" if has_glb else None,
                        "source_file": f"{name}.step",
                    }
                )
                routing = draft_routing(part, geo, shop, cal)
                plan = draft_plan(part, geo, routing)

                draw_out = tmp / f"{name}_draw"
                try:
                    real = draft_drawing(part, str(step), geo, plan, str(draw_out), notes=part.notes)
                    (stage_dir / "drawing.svg").write_bytes(Path(real.svg_path).read_bytes())
                    created_files.append("drawing.svg")
                    pdf_rel = None
                    if getattr(real, "pdf_path", None) and Path(real.pdf_path).is_file():
                        (stage_dir / "drawing.pdf").write_bytes(Path(real.pdf_path).read_bytes())
                        created_files.append("drawing.pdf")
                        pdf_rel = f"out/{name}/drawing.pdf"
                    dxf_rel = None
                    if getattr(real, "dxf_path", None) and Path(real.dxf_path).is_file():
                        (stage_dir / "drawing.dxf").write_bytes(Path(real.dxf_path).read_bytes())
                        created_files.append("drawing.dxf")
                        dxf_rel = f"out/{name}/drawing.dxf"
                    drawing = real.model_copy(
                        update={
                            "svg_path": f"out/{name}/drawing.svg",
                            "pdf_path": pdf_rel,
                            "dxf_path": dxf_rel,
                        }
                    )
                except Exception as exc:  # noqa: BLE001
                    degraded += 1
                    print(f"error drafting drawing for {name}: {exc}", file=sys.stderr)
                    traceback.print_exc(file=sys.stderr)
                    (stage_dir / "drawing.svg").write_text(
                        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 420 297">'
                        '<rect width="420" height="297" fill="#fff"/></svg>',
                        encoding="utf-8",
                    )
                    created_files.append("drawing.svg")
                    drawing = Drawing(
                        part_number=part.part_number,
                        revision=part.revision,
                        sheet="A3",
                        views=[],
                        dimensions=[],
                        svg_path=f"out/{name}/drawing.svg",
                        checks={"views_present": False},
                        confidence=Confidence(score=0.2, ready=False, reasons=[f"Drawing error: {exc}"]),
                    )

                draft = Draft(
                    id=name,
                    part=part,
                    geometry=geo,
                    routing=routing,
                    inspection=plan,
                    drawing=drawing,
                    status=DraftStatus.drafted,
                )
                checker = lint_drawing(
                    draft.model_copy(update={"drawing": drawing.model_copy(update={"svg_path": str(stage_dir / "drawing.svg")})})
                )
                data = json.loads(draft.model_dump_json())
                data["drawing_checker"] = checker
                data["synced_at"] = synced_at
                (stage_dir / "draft.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
                created_files.append("draft.json")

                render(
                    shape,
                    stage_dir / "thumb.png",
                    view=spec["view"],
                    size=(520, 390),
                    ss=2,
                    color=spec["color"],
                    dark_variant=stage_dir / "thumb_dark.png",
                )
                created_files.extend(["thumb.png", "thumb_dark.png"])

                dest = MOCK_HERO / name
                dest.mkdir(parents=True, exist_ok=True)
                for fname in created_files:
                    src_f = stage_dir / fname
                    if src_f.is_file():
                        tmp_f = dest / f".{fname}.tmp"
                        shutil.copyfile(src_f, tmp_f)
                        os.replace(tmp_f, dest / fname)

                print(
                    f"OK {spec['part_number']:8s} ({name:18s}) | faces={geo.face_count:2d} feats={len(geo.features):2d} "
                    f"ops={len(routing.operations):2d} chars={len(plan.characteristics):2d} "
                    f"lint_ok={checker.get('ok')} c/M/m={checker.get('critical')}/{checker.get('major')}/{checker.get('minor')} "
                    f"({time.time() - ts:.1f}s)"
                )
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print(f"FAIL {name}: {exc}", file=sys.stderr)
                traceback.print_exc(file=sys.stderr)

    synced = sync_checked_hero_drawings()
    print(f"Synced {synced} checker-passed hero sheets (failed={failed}, degraded={degraded}, total {time.time() - t0:.1f}s)")
    return 1 if (failed or degraded) else 0


if __name__ == "__main__":
    raise SystemExit(main())
