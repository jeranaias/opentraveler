"""Re-lint the sheets of a review_drawings.py run without regenerating them
(after a linter change). Run on the test machine:

    uv run python scripts/relint_drawings.py out/review/round-3
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERO = ROOT / "examples" / "hero"
_SAFE_DIR_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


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


def main(out: Path, *, refresh_status: bool = False) -> int:
    if not out.is_dir():
        print(f"usage: python scripts/relint_drawings.py <review-out-dir> [--refresh-status]\nnot a directory: {out}", file=sys.stderr)
        return 2

    from mfgr.drawing_lint import lint, verdict

    out_root = out.resolve()
    failed = 0
    errors = 0
    results: dict[str, dict] = {}

    for d in sorted(out.iterdir()):
        if d.is_symlink():
            print(f"error: refusing symlink directory {d}", file=sys.stderr)
            errors += 1
            continue
        if not d.is_dir():
            continue
        if not _SAFE_DIR_RE.fullmatch(d.name) or d.name in (".", "..") or ".." in d.name:
            print(f"error: unsafe directory name {d.name!r}", file=sys.stderr)
            errors += 1
            continue
        d_res = d.resolve()
        if not d_res.is_relative_to(out_root):
            print(f"error: directory escapes {out_root}: {d}", file=sys.stderr)
            errors += 1
            continue

        svgs = sorted(p for p in d.glob("*_?.svg") if not p.is_symlink())
        if not svgs:
            print(f"{d.name:22s} SKIP (no *_?.svg)", file=sys.stderr)
            results[d.name] = {"status": "skipped", "reason": "no *_?.svg"}
            continue

        sheet_results = []
        for svg in svgs:
            lint_target = (d / "lint.json") if len(svgs) == 1 else (d / f"{svg.stem}.lint.json")
            if not lint_target.resolve().is_relative_to(d_res):
                print(f"error: output path escapes {d_res}: {lint_target}", file=sys.stderr)
                errors += 1
                continue
            try:
                run_meta = d / "meta.json"
                hero_meta = HERO / f"{d.name}.meta.json"
                if run_meta.is_file():
                    meta = json.loads(run_meta.read_text(encoding="utf-8"))
                    meta_source = "run"
                elif hero_meta.is_file():
                    meta = json.loads(hero_meta.read_text(encoding="utf-8"))
                    meta_source = "hero"
                else:
                    meta = None
                    meta_source = None

                found = lint(
                    str(svg),
                    plan=str(d / "plan.json"),
                    meta=meta,
                    drawing=str(d / "drawing.json"),
                    geometry=str(d / "geometry.json"),
                )
                ok, counts = verdict(found)
                payload = {
                    "sheet": svg.name,
                    "pass": ok,
                    "counts": counts,
                    "meta_source": meta_source,
                    "findings": [v.to_dict() for v in found],
                }
                _atomic_write_text(lint_target, json.dumps(payload, indent=1, ensure_ascii=False))
                if not ok:
                    failed += 1
                sheet_results.append(payload)
                print(f"{d.name:22s} {svg.name:18s} {'PASS' if ok else 'FAIL'} {counts}", flush=True)
            except Exception as exc:  # noqa: BLE001
                errors += 1
                err_payload = {
                    "sheet": svg.name,
                    "pass": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "counts": {"critical": 0, "major": 0, "minor": 0},
                    "findings": [],
                }
                _atomic_write_text(lint_target, json.dumps(err_payload, indent=1, ensure_ascii=False))
                sheet_results.append(err_payload)
                print(f"{d.name:22s} ERROR {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)

        if len(svgs) > 1:
            all_ok = all(r.get("pass") for r in sheet_results)
            agg_counts = {
                sev: sum(r.get("counts", {}).get(sev, 0) for r in sheet_results)
                for sev in ("critical", "major", "minor")
            }
            _atomic_write_text(
                d / "lint.json",
                json.dumps(
                    {
                        "pass": all_ok,
                        "counts": agg_counts,
                        "sheets": {r["sheet"]: r for r in sheet_results},
                        "findings": [f for r in sheet_results for f in r.get("findings", [])],
                    },
                    indent=1,
                    ensure_ascii=False,
                ),
            )
        results[d.name] = {
            "pass": all(r.get("pass") for r in sheet_results),
            "sheets": [{"sheet": r["sheet"], "pass": r.get("pass"), "counts": r.get("counts")} for r in sheet_results],
        }

    gate_payload = {
        "rule": "0 critical, 0 major and at most 2 minor findings per sheet",
        "failed": failed,
        "errors": errors,
        "passed": [name for name, info in sorted(results.items()) if info.get("pass") is True],
        "sheets": results,
    }
    _atomic_write_text(out / "drawings_status.json", json.dumps(gate_payload, indent=2, ensure_ascii=False) + "\n")

    if refresh_status:
        status_script = ROOT / "site" / "scripts" / "drawings-status.mjs"
        if status_script.is_file() and shutil.which("node"):
            subprocess.run(["node", str(status_script), "--force"], cwd=ROOT, check=False)
        status_file = ROOT / "docs" / "status" / "drawings.json"
        if status_file.is_file():
            st = json.loads(status_file.read_text(encoding="utf-8"))
            st["passed"] = [
                p for p in st.get("passed", [])
                if results.get(p.get("sheet"), {}).get("pass", True)
            ]
            _atomic_write_text(status_file, json.dumps(st, indent=2, ensure_ascii=False) + "\n")

    return 1 if (failed or errors) else 0


if __name__ == "__main__":
    args = sys.argv[1:]
    refresh = "--refresh-status" in args
    pos = [a for a in args if a != "--refresh-status"]
    if len(pos) != 1:
        print("usage: python scripts/relint_drawings.py <review-out-dir> [--refresh-status]", file=sys.stderr)
        sys.exit(2)
    sys.exit(main(Path(pos[0]), refresh_status=refresh))
