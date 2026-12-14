"""Regenerate every review sheet, lint it, and render it for the visual check.

Run on the test machine from a tree that has both the drawing generator (mfgr.drawing)
and the linter (mfgr.drawing_lint):

    uv run --with pypdfium2 --with pillow python scripts/review_drawings.py --out out/review/round-2

For each hero part (examples/hero) and each test part (tests/test_drawing_parts)
it writes <out>/<name>/: the STEP, the sheet (SVG/PDF/DXF), geometry.json,
plan.json, drawing.json, lint.json, sheet.png (full sheet) and q1..q4.png
(quadrants at full resolution, for reading small text). <out>/summary.json and
<out>/summary.md collect the linter verdicts, with each part's stage timings.

Each part dir also gets audit.md (the balloon audit: printed balloon -> characteristic ->
plan row -> printed text -> view, flagging rows the sheet does not carry and one printed
value carrying several rows) and golden.json (characteristic, balloon, view and text per
printed dimension, no coordinates; compared with tests/golden/drawing/<part>.json).

    --part NAME[,NAME]   only these parts (same as --only)
    --step-cache DIR     reuse DIR/<name>.step for a hero part; write it there after a build
    --json               print summary.json to stdout when done

Exit code: 0 every sheet drew and passes the linter, 1 a sheet drew but fails the linter,
2 a sheet did not draw (an exception in the chain) or a part name is unknown.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERO = ROOT / "examples" / "hero"
GOLDEN_DIR = ROOT / "tests" / "golden" / "drawing"
HERO_PARTS = ["robot_elbow_bracket", "gearbox_housing", "quad_motor_mount", "spindle_shaft", "sheet_enclosure",
              "heatsink_block", "pump_hub", "welded_bracket"]
TEST_PARTS = ["make_plate", "make_shaft", "make_bracket"]
COUNT_TEXT = re.compile(r"^\s*\d+\s*[xX×]")
LOCATION = re.compile(r"\bposition\b|\bfrom\b|\bpitch\b|\bPCD\b", re.I)


def _feature(row) -> str | None:
    """The feature a plan row is about (a pattern row: its first feature), None for a part-level row."""
    if row is None:
        return None
    return row.feature_id or (row.feature_ids[0] if row.feature_ids else None)


def _md(s: object) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


def golden(plan, dwg) -> dict:
    """What the sheet says, without where: each printed dimension's characteristic, balloon,
    view and text, and each plan row the sheet should carry. Stable across layout moves."""
    dims = sorted(
        ({"characteristic": d.characteristic_id, "balloon": d.balloon, "view": d.view, "text": d.text}
         for d in dwg.dimensions),
        key=lambda d: (d["characteristic"] or "~", d["view"] or "", d["text"] or ""),
    )
    return {"part_number": dwg.part_number, "revision": dwg.revision, "sheet": dwg.sheet, "views": list(dwg.views),
            "characteristics": [{"id": c.id, "description": c.description} for c in plan.characteristics],
            "dimensions": dims}


def _compare_golden(name: str, got_golden: dict) -> dict:
    """Compare generated golden.json against tests/golden/drawing/<name>.json."""
    baseline = GOLDEN_DIR / f"{name}.json"
    if not baseline.is_file():
        return {"status": "missing_baseline"}
    want = json.loads(baseline.read_text(encoding="utf-8"))
    if got_golden == want:
        return {"status": "match"}
    key = lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False)  # noqa: E731
    want_dims = {key(x) for x in want.get("dimensions", [])}
    got_dims = {key(x) for x in got_golden.get("dimensions", [])}
    return {
        "status": "drift",
        "dims_added": len(got_dims - want_dims),
        "dims_removed": len(want_dims - got_dims),
        "chars_changed": got_golden.get("characteristics") != want.get("characteristics"),
    }


def audit(plan, dwg) -> tuple[str, int]:
    """The balloon audit table for one sheet (markdown) and the number of rows it flags."""
    rows = {c.id: c for c in plan.characteristics}
    printed: dict[str, list] = {}
    for d in dwg.dimensions:
        if d.characteristic_id:
            printed.setdefault(d.characteristic_id, []).append(d)
    # the balloons as the sheet prints them (a range balloon "8-9" is one mark for two rows)
    marks: list[tuple[str, list[str]]] = []
    try:
        from mfgr.drawing_lint.svgsheet import read_svg

        for b in sorted(read_svg(dwg.svg_path).balloons, key=lambda b: (b.numbers or [10 ** 6], b.label)):
            marks.append((b.label, list(b.char_ids)))
    except Exception:  # noqa: BLE001 - fall back to the drawing's own balloon numbers
        marks = []
    if not any(c for _, c in marks):
        by_no: dict[int, list[str]] = {}
        for cid, ds in printed.items():
            for d in ds:
                if d.balloon is not None:
                    by_no.setdefault(int(d.balloon), []).append(cid)
        # consecutive numbers on one printed value are the range balloon the sheet prints ("8-9")
        runs: list[tuple[int, int, tuple, list[str]]] = []
        for n, cs in sorted(by_no.items()):
            key = next(((printed[c][0].view, printed[c][0].text) for c in cs), None)
            if runs and runs[-1][1] == n - 1 and runs[-1][2] == key:
                lo, _, k, acc = runs[-1]
                runs[-1] = (lo, n, k, acc + cs)
            else:
                runs.append((n, n, key, list(cs)))
        marks = [(str(lo) if lo == hi else f"{lo}-{hi}", sorted(set(cs))) for lo, hi, _, cs in runs]
    lines = [f"### {dwg.part_number}", "",
             "| balloon | characteristic | plan row | printed text | view | flag |", "|---|---|---|---|---|---|"]
    flagged, seen = 0, set()
    for label, cids in marks:
        for cid in cids or ["-"]:
            seen.add(cid)
            row, ds, flag = rows.get(cid), printed.get(cid, []), []
            if row is None:
                flag.append("balloon names no plan row")
            if not ds:
                flag.append("no printed value")
            note = ""
            if ds:
                key = (ds[0].view, ds[0].text)
                mates = [c for c in cids if printed.get(c) and (printed[c][0].view, printed[c][0].text) == key]
                feats = {_feature(rows.get(c)) for c in mates} - {None}
                if len(mates) > 1:
                    # round 22: one printed value ('8', no '2X') standing for two different features,
                    # so the second is never inspected. A callout carrying one feature's size and its
                    # frame, or its ID and OD, is several rows on purpose: noted, not flagged.
                    # As the linter's INS-10: a shared ordinate may locate several collinear features.
                    located = any(LOCATION.search(rows[c].description) for c in mates if c in rows)
                    # an AWS both-sides weld symbol states the arrow-side and other-side weld (INS-10 too)
                    both_sides = len(mates) == 2 and re.search(r"\bBOTH SIDES\b", ds[0].text, re.I)
                    if both_sides:
                        note = "both-sides weld symbol carries its two welds"
                    elif len(feats) > 1 and not COUNT_TEXT.match(ds[0].text) and not located:
                        flag.append(f"one printed '{ds[0].text}' stands for {len(feats)} features with no nX")
                    elif len(feats) > 1 and located:
                        note = f"shared ordinate locates {len(feats)} features"
                    else:
                        note = f"callout carries {len(mates)} rows"
            flagged += bool(flag)
            lines.append(f"| {_md(label)} | {cid} | {_md(row.description) if row else ''} | "
                         f"{_md('; '.join(d.text for d in ds))} | {_md(', '.join(sorted({d.view for d in ds})))} | "
                         f"{'**' + _md('; '.join(flag)) + '**' if flag else note} |")
    for cid, row in rows.items():
        if cid not in seen:
            flagged += 1
            ds = printed.get(cid, [])
            lines.append(f"| - | {cid} | {_md(row.description)} | {_md('; '.join(d.text for d in ds))} | "
                         f"{_md(', '.join(sorted({d.view for d in ds})))} | **no balloon on the sheet** |")
    lines += ["", f"{len(rows)} plan rows, {len(marks)} balloons, {flagged} flagged.", ""]
    return "\n".join(lines), flagged


def chain(part, step: str, out: Path, meta: dict | None = None):
    """The same chain the pipeline runs, with the part requirements (tolerances,
    notes) passed in wherever the generator accepts them."""
    import inspect

    from mfgr.drawing import draft_drawing
    from mfgr.geometry import analyze
    from mfgr.inspection import draft_plan
    from mfgr.routing import draft_routing
    from mfgr.routing.shop import demo_shop

    meta = meta or {}
    geo = analyze(step, str(out))
    routing = draft_routing(part, geo, demo_shop())
    kw = {}
    # a part built from its meta carries the requirements itself; passing the tolerances
    # again would add each row twice
    if not getattr(part, "requirements", None) and "engineer_tolerances" in inspect.signature(draft_plan).parameters:
        kw["engineer_tolerances"] = meta.get("tolerances")
    plan = draft_plan(part, geo, routing, **kw)
    kw = {"notes": meta.get("notes")} if "notes" in inspect.signature(draft_drawing).parameters else {}
    dwg = draft_drawing(part, step, geo, plan, str(out), **kw)
    for name, obj in (("geometry", geo), ("plan", plan), ("drawing", dwg)):
        (out / f"{name}.json").write_text(obj.model_dump_json(indent=1), encoding="utf-8")
    return geo, plan, dwg


def _atomic_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=dst.parent, prefix=f".{dst.name}.", suffix=".tmp", delete=False
        ) as fh:
            tmp_name = fh.name
            fh.write(src.read_bytes())
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, dst)
        tmp_name = None
    finally:
        if tmp_name is not None:
            Path(tmp_name).unlink(missing_ok=True)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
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


def _hero_inputs_sha256(name: str) -> str:
    h = hashlib.sha256()
    for p in (HERO / "_common.py", HERO / f"{name}.py", HERO / f"{name}.meta.json"):
        h.update(p.name.encode("utf-8"))
        h.update(b"\0")
        h.update(p.read_bytes() if p.is_file() else b"")
        h.update(b"\0")
    return h.hexdigest()


def render(pdf: str, out: Path, dpi: int) -> str:
    try:
        import pypdfium2 as pdfium  # Apache-2.0 / BSD-3

        # PdfDocument is not a context manager in pypdfium2 4.x (CI pins 4.30.1), so close it
        # explicitly; close() exists on every version.
        doc = pdfium.PdfDocument(pdf)
        try:
            page = doc[0]
            try:
                page.render(scale=dpi / 2 / 72).to_pil().save(str(out / "sheet.png"))
                w, h = page.get_width() / 2, page.get_height() / 2
                # crop is (left, bottom, right, top) points trimmed from each edge
                for k, crop in enumerate(((0, h, w, 0), (w, h, 0, 0), (0, 0, w, h), (w, 0, 0, h)), 1):
                    page.render(scale=dpi / 72, crop=crop).to_pil().save(str(out / f"q{k}.png"))
            finally:
                page.close()
        finally:
            doc.close()
        return "ok"
    except ModuleNotFoundError:
        try:
            import fitz
        except ModuleNotFoundError:
            print("warning: neither pypdfium2 nor fitz (PyMuPDF) is installed; skipping PNG render", file=sys.stderr)
            return "skipped:no-backend"

        doc = fitz.open(pdf)
        try:
            page = doc[0]
            page.get_pixmap(dpi=max(72, dpi // 2)).save(str(out / "sheet.png"))
            r = page.rect
            mx, my = (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2
            clips = (
                fitz.Rect(r.x0, r.y0, mx, my),
                fitz.Rect(mx, r.y0, r.x1, my),
                fitz.Rect(r.x0, my, mx, r.y1),
                fitz.Rect(mx, my, r.x1, r.y1),
            )
            for k, clip in enumerate(clips, 1):
                page.get_pixmap(dpi=dpi, clip=clip).save(str(out / f"q{k}.png"))
        finally:
            doc.close()
        return "ok"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", default="")
    ap.add_argument("--part", default="", help="same as --only")
    ap.add_argument("--json", action="store_true", help="print summary.json to stdout when done")
    ap.add_argument("--dpi", type=int, default=220)
    ap.add_argument("--step-cache", default="", help="directory of built hero STEP files to reuse")
    a = ap.parse_args(argv)
    out_root = Path(a.out)
    out_root.mkdir(parents=True, exist_ok=True)
    if str(ROOT / "tests") not in sys.path:
        sys.path.append(str(ROOT / "tests"))
    if str(HERO) not in sys.path:
        sys.path.append(str(HERO))
    from mfgr.drawing_lint import lint, verdict
    from mfgr.pipeline import part_from_meta

    names = HERO_PARTS + TEST_PARTS
    only = [n.strip() for n in f"{a.only},{a.part}".split(",") if n.strip()]
    if only:
        unknown = sorted(set(only) - set(names))
        if unknown:
            print(f"unknown part(s): {', '.join(unknown)}", file=sys.stderr)
            return 2
        names = [n for n in names if n in only]
    summary = {}
    for name in names:
        out = out_root / name
        out.mkdir(parents=True, exist_ok=True)
        secs: dict[str, float] = {}
        t = time.perf_counter()

        def lap(stage: str) -> None:
            nonlocal t
            now = time.perf_counter()
            secs[stage] = round(now - t, 2)
            t = now

        try:
            meta = None
            cache_info: dict[str, object] = {}
            if name in HERO_PARTS:
                meta = json.loads((HERO / f"{name}.meta.json").read_text(encoding="utf-8"))
                step = str(out / f"{name}.step")
                cached = Path(a.step_cache) / f"{name}.step" if a.step_cache else None
                sidecar = cached.with_suffix(".step.sha256") if cached is not None else None
                inputs_hash = _hero_inputs_sha256(name) if cached is not None else None
                used_cache = False
                if cached is not None and cached.is_file() and sidecar is not None and sidecar.is_file():
                    try:
                        sc = json.loads(sidecar.read_text(encoding="utf-8"))
                        cached_step_hash = hashlib.sha256(cached.read_bytes()).hexdigest()
                        if sc.get("inputs_sha256") == inputs_hash and sc.get("step_sha256") == cached_step_hash:
                            shutil.copyfile(cached, step)
                            used_cache = True
                            secs["step_cached"] = 1
                            cache_info = {"cache_hit": True, "step_sha256": cached_step_hash}
                    except (OSError, ValueError):
                        used_cache = False
                if not used_cache:
                    from build123d import export_step

                    export_step(importlib.import_module(name).build(), step)
                    step_hash = hashlib.sha256(Path(step).read_bytes()).hexdigest()
                    if cached is not None and sidecar is not None:
                        _atomic_copy(Path(step), cached)
                        _atomic_write_text(
                            sidecar,
                            json.dumps({"inputs_sha256": inputs_hash, "step_sha256": step_hash}, indent=1) + "\n",
                        )
                        cache_info = {"cache_hit": False, "stale": cached.is_file(), "step_sha256": step_hash}
                # the print's requirements and notes (its datum reference frame) reach the
                # plan exactly as the pipeline reads a part meta
                part = part_from_meta(meta, step)
            else:
                try:
                    import test_drawing_parts as tdp
                except ModuleNotFoundError as exc:
                    msg = f"test_drawing_parts unavailable ({exc}); skipping {name}"
                    print(f"{name:22s} SKIPPED {msg}", file=sys.stderr, flush=True)
                    summary[name] = {"status": "SKIPPED", "skipped": True, "reason": msg}
                    continue

                part, step, _, _ = getattr(tdp, name)(str(out))
                meta = {"part_number": part.part_number, "revision": part.revision}
            lap("build")
            geo, plan, dwg = chain(part, step, out, meta)
            lap("chain")
            found = lint(dwg.svg_path, plan=plan, meta=meta, drawing=dwg, geometry=geo)
            ok, counts = verdict(found)
            _atomic_write_text(
                out / "lint.json",
                json.dumps({"pass": ok, "counts": counts, "findings": [v.to_dict() for v in found]},
                           indent=1, ensure_ascii=False),
            )
            lap("lint")
        except Exception as e:  # report and carry on with the other parts
            summary[name] = {"error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-2000:]}
            print(f"{name:22s} ERROR {type(e).__name__}: {e}", flush=True)
            continue

        # Post-lint stages: preserve the lint verdict even if audit/golden/render fail.
        stage_errors: list[dict[str, str]] = []
        flagged = None
        golden_drift = None
        try:
            text, flagged = audit(plan, dwg)
            _atomic_write_text(out / "audit.md", text)
        except Exception as e:  # noqa: BLE001
            stage_errors.append({"stage": "audit", "error": f"{type(e).__name__}: {e}"})
        try:
            g = golden(plan, dwg)
            _atomic_write_text(out / "golden.json", json.dumps(g, indent=1, ensure_ascii=False) + "\n")
            golden_drift = _compare_golden(name, g)
        except Exception as e:  # noqa: BLE001
            stage_errors.append({"stage": "golden", "error": f"{type(e).__name__}: {e}"})
        lap("audit")
        render_status = "error"
        try:
            render_status = render(dwg.pdf_path, out, a.dpi)
        except Exception as e:  # noqa: BLE001
            stage_errors.append({"stage": "render", "error": f"{type(e).__name__}: {e}"})
        lap("render")
        render_ok = render_status == "ok" and (out / "sheet.png").is_file() and all(
            (out / f"q{k}.png").is_file() for k in range(1, 5)
        )
        entry = {
            "part": part.part_number,
            "pass": ok,
            "counts": counts,
            "svg": dwg.svg_path,
            "generator_ready": dwg.confidence.ready,
            "generator_reasons": dwg.confidence.reasons[:15],
            "audit_flagged": flagged,
            "render": render_status,
            "render_ok": render_ok,
            "seconds": secs,
        }
        if golden_drift is not None:
            entry["golden_drift"] = golden_drift
        if cache_info:
            entry.update(cache_info)
        if stage_errors:
            entry["stage_errors"] = stage_errors
        summary[name] = entry
        print(f"{name:22s} {'PASS' if ok else 'FAIL'} {counts} render={render_status}", flush=True)

    _atomic_write_text(out_root / "summary.json", json.dumps(summary, indent=1, ensure_ascii=False))
    lines = ["| part | linter | critical | major | minor | render |", "|---|---|---|---|---|---|"]
    for name, s in summary.items():
        if s.get("skipped"):
            lines.append(f"| {name} | SKIPPED | | | | skipped |")
        elif "error" in s:
            lines.append(f"| {name} | ERROR | | | | error |")
        else:
            c = s["counts"]
            r_tag = s.get("render", "unknown")
            lines.append(f"| {name} ({s['part']}) | {'PASS' if s['pass'] else 'FAIL'} | {c['critical']} | "
                         f"{c['major']} | {c['minor']} | {r_tag} |")
    _atomic_write_text(out_root / "summary.md", "\n".join(lines) + "\n")
    if a.json:
        print(json.dumps(summary, indent=1, ensure_ascii=False))
    if any("error" in s or s.get("stage_errors") for s in summary.values()):
        return 2
    drawn = [s for s in summary.values() if not s.get("skipped")]
    if not drawn:
        return 2
    return 0 if all(s.get("pass") for s in drawn) else 1


if __name__ == "__main__":
    sys.exit(main())
