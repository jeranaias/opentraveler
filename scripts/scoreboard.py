"""Drawing scoreboard: aggregate the drawing matrix (.github/workflows/drawings.yml).

The sheets, lint.json, audit.md and golden.json come from scripts/review_drawings.py;
nothing here drafts or lints.

    python scripts/scoreboard.py aggregate <artifacts dir>
        Collects every <artifacts dir>/**/summary.json and writes the per-sheet table
        (critical/major/minor, weighted score, top rules, timings), the golden IR diff and
        each part's balloon audit to $GITHUB_STEP_SUMMARY (or --summary, or stdout) and to
        <artifacts dir>/aggregate.md and aggregate.json. Exit 1 when a sheet that
        docs/status/drawings.json lists as passed no longer lints 0 critical, 0 major, at
        most 2 minor, or did not draw. A worse weighted score than docs/drawings/scoreboard.json
        (1000 critical / 100 major / 1 minor) is a warning.

    python scripts/scoreboard.py write <artifacts dir> [--out docs/drawings/scoreboard.json]
        Writes the scoreboard from a run's results (after a change that improves a sheet).

    python scripts/scoreboard.py golden <artifacts dir> [--dir tests/golden/drawing]
        Copies each part's golden.json to tests/golden/drawing/<part>.json.

    python scripts/scoreboard.py publish <part> <run-id> --round N [--source docs/reviews/round-N.md]
        After the checker passes a sheet: downloads the run's drawing-<part> artifact (gh), copies
        its SVG and PNG to docs/samples/checked/ and its golden IR to tests/golden/drawing/, and
        lists the part as passed in docs/status/drawings.json with the round, source and run.
        Refuses a sheet that does not pass the linter. Commit the result in a PR.

    python scripts/scoreboard.py pixdiff <new.png> <old.png> <diff.png>
        Information only: writes a diff image (changed pixels in red over the new sheet, faded)
        and prints the changed fraction.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEIGHTS = {"critical": 1000, "major": 100, "minor": 1}
MAX_MINOR = 2
GOLDEN = ROOT / "tests" / "golden" / "drawing"


def score(counts: dict) -> int:
    return sum(WEIGHTS[k] * int(counts.get(k, 0)) for k in WEIGHTS)


def passes(counts: dict) -> bool:
    return counts.get("critical", 0) == 0 and counts.get("major", 0) == 0 and counts.get("minor", 0) <= MAX_MINOR


def _md(s: object) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


def _read(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def collect(root: Path) -> dict[str, dict]:
    """Every part's summary entry (review_drawings.py summary.json) with its dir, lint findings,
    job timing and pixel-diff result."""
    out: dict[str, dict] = {}
    for sj in sorted(root.rglob("summary.json")):
        data = _read(sj)
        if not isinstance(data, dict):
            continue
        for name, s in data.items():
            if not isinstance(s, dict) or ("counts" not in s and "error" not in s):
                continue
            d = sj.parent / name
            s = dict(s, dir=str(d))
            s["findings"] = (_read(d / "lint.json") or {}).get("findings", [])
            s["timing"] = _read(d / "timing.json") or {}
            s["pixdiff"] = _read(d / "pixdiff.json")
            out[name] = s
    return out


def top_rules(findings: list[dict], n: int = 4) -> str:
    sev = {"critical": 0, "major": 1, "minor": 2}
    c = Counter((f.get("severity"), f.get("rule")) for f in findings if f.get("severity") in sev)
    best = sorted(c.items(), key=lambda kv: (sev[kv[0][0]], -kv[1], kv[0][1]))[:n]
    tag = {"critical": "C", "major": "M", "minor": "m"}
    return ", ".join(f"{r} {tag[s]}{'x' + str(k) if k > 1 else ''}" for (s, r), k in best)


def golden_diff(name: str, d: Path) -> str:
    """One line on how the sheet's golden IR differs from tests/golden/drawing/<name>.json."""
    new, old = _read(d / "golden.json"), _read(GOLDEN / f"{name}.json")
    if new is None:
        return "no golden.json"
    if old is None:
        return "no golden yet"
    if new == old:
        return "same"
    key = lambda x: json.dumps(x, sort_keys=True)  # noqa: E731
    nd, od = {key(x) for x in new.get("dimensions", [])}, {key(x) for x in old.get("dimensions", [])}
    nc = {c["id"]: c["description"] for c in new.get("characteristics", [])}
    oc = {c["id"]: c["description"] for c in old.get("characteristics", [])}
    parts = []
    if nd != od:
        parts.append(f"dims +{len(nd - od)} -{len(od - nd)}")
    rows = sum(1 for k in nc.keys() | oc.keys() if nc.get(k) != oc.get(k))
    if rows:
        parts.append(f"rows changed {rows}")
    if new.get("views") != old.get("views"):
        parts.append("views changed")
    return ", ".join(parts) or "header changed"


def aggregate(root: Path, scoreboard: Path, status: Path, summary: Path | None) -> int:
    got = collect(root)
    board = (_read(scoreboard) or {}).get("sheets", {})
    published = [p["sheet"] for p in (_read(status) or {}).get("passed", [])]
    names = list(dict.fromkeys([*board, *got]))
    lines = ["## Drawing matrix", "",
             "| sheet | part | linter | C | M | m | score | vs scoreboard | top rules | audit flags | golden IR |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    errors: list[str] = []
    warnings: list[str] = []
    for name in names:
        s, ref = got.get(name), board.get(name)
        tag = " **published**" if name in published else ""
        if s is None or "error" in s:
            why = "no result (job failed or was skipped)" if s is None else s["error"]
            lines.append(f"| {name}{tag} | | ERROR | | | | | | {_md(why)[:160]} | | |")
            (errors if name in published else warnings).append(f"{name}: {why[:300]}")
            continue
        c = s["counts"]
        sc, delta = score(c), "new"
        if ref is not None:
            dlt = sc - int(ref["score"])
            delta = "same" if dlt == 0 else (f"worse +{dlt}" if dlt > 0 else f"better {dlt}")
            if dlt > 0:
                warnings.append(f"{name}: weighted score {ref['score']} -> {sc} (worse)")
        ok = passes(c)
        if name in published and not ok:
            errors.append(f"{name} is published as passed but now lints "
                          f"{c['critical']} critical / {c['major']} major / {c['minor']} minor")
        lines.append(f"| {name}{tag} | {s.get('part', '')} | {'PASS' if ok else 'FAIL'} | {c['critical']} | "
                     f"{c['major']} | {c['minor']} | {sc} | {delta} | {_md(top_rules(s['findings']))} | "
                     f"{s.get('audit_flagged', '')} | {golden_diff(name, Path(s['dir']))} |")
    for name in published:
        if name not in got:
            errors.append(f"{name} is published as passed but produced no sheet")
    total = sum(score(s["counts"]) for s in got.values() if "counts" in s)
    ref_total = sum(int(r["score"]) for n, r in board.items() if n in got and "counts" in got[n])
    lines += ["", f"Total score {total}" + (f" (scoreboard {ref_total})" if board else "") +
              ". Score = 1000 x critical + 100 x major + minor. A published sheet (docs/status/drawings.json "
              "`passed`) must lint 0 critical, 0 major, at most 2 minor; anything else here is a warning.", ""]
    timed = [(n, s) for n, s in got.items() if "counts" in s]
    if timed:
        lines += ["### Timings (s)", "", "| sheet | STEP | chain | lint+audit | render | script | job | pixel diff |",
                  "|---|---|---|---|---|---|---|---|"]
        for n, s in timed:
            sec, tm, px = s.get("seconds") or {}, s["timing"], s.get("pixdiff") or {}
            step = "cached" if sec.get("step_cached") else sec.get("build", "")
            pd = f"{px['changed'] * 100:.2f}% changed" if "changed" in px else px.get("note", "")
            lines.append(f"| {n} | {step} | {sec.get('chain', '')} | {sec.get('lint', '')} | {sec.get('render', '')} | "
                         f"{tm.get('script_seconds', '')} | {tm.get('job_seconds', '')} | {pd} |")
        lines.append("")
    if errors:
        lines += ["### Hard failures", ""] + [f"- {e}" for e in errors] + [""]
    if warnings:
        lines += ["### Warnings", ""] + [f"- {w}" for w in warnings] + [""]
    lines += ["## Balloon audit", "",
              "Printed balloon -> characteristic -> plan row -> printed text -> view. Flags: a row with no balloon "
              "or no printed value, and one printed value carrying several rows with no nX (round 22).", ""]
    for name, s in got.items():
        am = Path(s["dir"]) / "audit.md"
        if am.is_file():
            lines += ["<details><summary>" + f"{name}: {s.get('audit_flagged', '?')} flagged" + "</summary>", "",
                      am.read_text(encoding="utf-8"), "</details>", ""]
    text = "\n".join(lines) + "\n"
    (root / "aggregate.md").write_text(text, encoding="utf-8")
    (root / "aggregate.json").write_text(json.dumps(
        {"total": total, "errors": errors, "warnings": warnings,
         "sheets": {n: {"part": s.get("part"), "counts": s.get("counts"),
                        "score": score(s["counts"]) if "counts" in s else None,
                        "pass": passes(s["counts"]) if "counts" in s else False, "error": s.get("error"),
                        "audit_flagged": s.get("audit_flagged"), "seconds": s.get("seconds"),
                        "timing": s.get("timing"), "pixdiff": s.get("pixdiff")} for n, s in got.items()}},
        indent=1), encoding="utf-8")
    if summary is not None:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text)
    else:
        print(text)
    gh = os.environ.get("GITHUB_ACTIONS") == "true"
    for w in warnings:
        print(f"::warning title=drawing score::{w}" if gh else f"WARNING {w}")
    for e in errors:
        print(f"::error title=published drawing::{e}" if gh else f"ERROR {e}")
    return 1 if errors else 0


def write(root: Path, out: Path, source: str) -> int:
    got = collect(root)
    sheets = {n: {"part": s.get("part"), "counts": s["counts"], "score": score(s["counts"]), "pass": passes(s["counts"])}
              for n, s in sorted(got.items()) if "counts" in s}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"note": "Linter results the drawing matrix compares against "
                                       "(.github/workflows/drawings.yml). Score = 1000 x critical + 100 x major + "
                                       "minor. Rewrite with scripts/scoreboard.py write <artifacts> after a change "
                                       "that improves a sheet.",
                               "source": source, "sheets": sheets}, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {out} ({len(sheets)} sheets)")
    return 0


def golden(root: Path, dest: Path) -> int:
    dest.mkdir(parents=True, exist_ok=True)
    n = 0
    for name, s in collect(root).items():
        g = Path(s["dir"]) / "golden.json"
        if g.is_file():
            shutil.copyfile(g, dest / f"{name}.json")
            n += 1
    print(f"wrote {n} golden files to {dest}")
    return 0


HERO_ORDER = ["robot_elbow_bracket", "gearbox_housing", "quad_motor_mount", "spindle_shaft", "sheet_enclosure",
              "heatsink_block", "pump_hub", "welded_bracket"]


def publish(part: str, run_id: str, rnd: int, source: str, from_dir: Path | None, status: Path) -> int:
    """Publish a checked sheet from a drawing-matrix run: its SVG and PNG to docs/samples/checked/,
    its golden IR to tests/golden/drawing/, and the part onto docs/status/drawings.json's passed
    list with the review round and source. Refuses a sheet whose lint does not pass; the visual
    pass is the checker's review (the round and source name it). Nothing is committed."""
    import subprocess
    import tempfile

    if part not in HERO_ORDER:
        print(f"unknown part {part}", file=sys.stderr)
        return 2
    tmp = None
    if from_dir is None:
        tmp = tempfile.mkdtemp(prefix=f"publish-{part}-")
        subprocess.run(["gh", "run", "download", str(run_id), "-n", f"drawing-{part}", "-D", tmp], check=True)
        from_dir = Path(tmp)
    try:
        d = next((p.parent for p in from_dir.rglob("lint.json") if p.parent.name == part), None)
        if d is None:
            print(f"no {part}/lint.json in {from_dir}", file=sys.stderr)
            return 2
        summ = _read(d.parent / "summary.json")
        lint = _read(d / "lint.json") or {}
        counts = lint.get("counts") or {}
        if not passes(counts):
            print(f"{part} does not pass the linter ({counts}); not published", file=sys.stderr)
            return 1
        svg = next(iter(sorted(d.glob("*.svg"))), None)
        png, gold = d / "sheet.png", d / "golden.json"
        missing = [str(p) for p in (svg, png, gold) if p is None or not p.is_file()]
        if missing:
            print(f"missing in the artifact: {missing}", file=sys.stderr)
            return 2
        checked = ROOT / "docs" / "samples" / "checked"
        checked.mkdir(parents=True, exist_ok=True)
        svg_rel = f"docs/samples/checked/drawing_hero_{part}.svg"
        shutil.copyfile(svg, ROOT / svg_rel)
        shutil.copyfile(png, checked / f"drawing_hero_{part}.png")
        GOLDEN.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(gold, GOLDEN / f"{part}.json")

        st = _read(status) or {}
        pn = ((summ or {}).get(part) or {}).get("part") or next(
            (s.get("part_number") for s in st.get("sheets", []) if s.get("sheet") == part), None)
        entry = {"sheet": part, "part_number": pn, "svg": svg_rel, "round": rnd, "source": source,
                 "ci_run": str(run_id)}
        passed = list(st.get("passed", []))
        at = next((i for i, p in enumerate(passed) if p.get("sheet") == part), None)
        if at is None:
            passed.append(entry)
        else:  # a re-publish keeps the sheet's place in the list
            passed[at] = entry
        st["passed"] = passed
        for s in st.get("sheets", []):
            if s.get("sheet") == part:
                s["verdict"], s["status"] = "pass", f"passed checker review, round {rnd}"
        n, total = len(st["passed"]), len(st.get("sheets", [])) or len(HERO_ORDER)
        st["status"] = (f"{n} of {total} sheets pass the drawing checker; the rest are in progress" if n < total
                        else f"all {total} sheets pass the drawing checker")
        status.write_text(json.dumps(st, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"published {part} ({pn}) from run {run_id}: {svg_rel}, docs/samples/checked/drawing_hero_{part}.png, "
              f"tests/golden/drawing/{part}.json; {status.relative_to(ROOT)} now lists {n} passed. "
              "Review the diff and commit.")
        return 0
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def pixdiff(new: Path, old: Path, out: Path) -> int:
    """Information only: never fails the job."""
    from PIL import Image, ImageChops

    a = Image.open(new).convert("L")
    b = Image.open(old).convert("L")
    note = None
    if a.size != b.size:
        note = f"sheet size changed {b.size} -> {a.size}"
        b = b.resize(a.size)
    mask = ImageChops.difference(a, b).point(lambda v: 255 if v > 48 else 0)
    changed = sum(1 for v in mask.getdata() if v) / (a.size[0] * a.size[1])
    base = Image.blend(Image.new("L", a.size, 255), a, 0.35).convert("RGB")
    base.paste((220, 30, 30), mask=mask)
    base.save(out)
    res = {"changed": round(changed, 5)}
    if note:
        res["note"] = note
    out.with_name("pixdiff.json").write_text(json.dumps(res) + "\n", encoding="utf-8")
    print(json.dumps(res))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a1 = sub.add_parser("aggregate")
    a1.add_argument("root")
    a1.add_argument("--scoreboard", default=str(ROOT / "docs" / "drawings" / "scoreboard.json"))
    a1.add_argument("--status", default=str(ROOT / "docs" / "status" / "drawings.json"))
    a1.add_argument("--summary", default=os.environ.get("GITHUB_STEP_SUMMARY", ""))
    a2 = sub.add_parser("write")
    a2.add_argument("root")
    a2.add_argument("--out", default=str(ROOT / "docs" / "drawings" / "scoreboard.json"))
    a2.add_argument("--source", default="")
    a3 = sub.add_parser("golden")
    a3.add_argument("root")
    a3.add_argument("--dir", default=str(GOLDEN))
    a5 = sub.add_parser("publish", help="publish a checked sheet from a drawing-matrix run")
    a5.add_argument("part")
    a5.add_argument("run_id")
    a5.add_argument("--round", type=int, required=True, help="the checker review round that passed it")
    a5.add_argument("--source", default="", help="the review file (default docs/reviews/round-<round>.md)")
    a5.add_argument("--from-dir", default="", help="an already downloaded artifact instead of gh run download")
    a5.add_argument("--status", default=str(ROOT / "docs" / "status" / "drawings.json"))
    a4 = sub.add_parser("pixdiff")
    a4.add_argument("new")
    a4.add_argument("old")
    a4.add_argument("out")
    a = ap.parse_args()
    if a.cmd == "aggregate":
        return aggregate(Path(a.root), Path(a.scoreboard), Path(a.status), Path(a.summary) if a.summary else None)
    if a.cmd == "write":
        return write(Path(a.root), Path(a.out), a.source)
    if a.cmd == "golden":
        return golden(Path(a.root), Path(a.dir))
    if a.cmd == "publish":
        return publish(a.part, a.run_id, a.round, a.source or f"docs/reviews/round-{a.round}.md",
                       Path(a.from_dir) if a.from_dir else None, Path(a.status))
    return pixdiff(Path(a.new), Path(a.old), Path(a.out))


if __name__ == "__main__":
    sys.exit(main())
