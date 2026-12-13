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
import re
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEIGHTS = {"critical": 1000, "major": 100, "minor": 1}
MAX_MINOR = 2
GOLDEN = ROOT / "tests" / "golden" / "drawing"
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def _validate_name(name: str) -> str:
    if (
        not isinstance(name, str)
        or not name
        or name in (".", "..")
        or ".." in name
        or "/" in name
        or "\\" in name
        or "\x00" in name
        or Path(name).name != name
        or not _SAFE_NAME_RE.fullmatch(name)
    ):
        raise ValueError(f"unsafe sheet/part name {name!r}")
    return name


def score(counts: dict) -> int:
    return sum(WEIGHTS[k] * int(counts.get(k, 0)) for k in WEIGHTS)


def passes(counts: dict) -> bool:
    return counts.get("critical", 0) == 0 and counts.get("major", 0) == 0 and counts.get("minor", 0) <= MAX_MINOR


def _md(s: object) -> str:
    return (
        str(s)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("|", "\\|")
        .replace("`", "\\`")
        .replace("\r", " ")
        .replace("\n", " ")
    )


def _fence_block(text: str) -> list[str]:
    clean = text.replace("</details>", "&lt;/details&gt;")
    max_ticks = max((len(m.group(0)) for m in re.finditer(r"`+", clean)), default=2)
    fence = "`" * max(3, max_ticks + 1)
    return [fence, clean.rstrip("\n"), fence]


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


def _read(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _read_required_json(p: Path, label: str) -> dict | None:
    if not p.exists():
        return None
    data = _read(p)
    if not isinstance(data, dict):
        raise ValueError(f"corrupt or non-object {label} file: {p}")
    return data


def collect(root: Path) -> dict[str, dict]:
    """Every part's summary entry (review_drawings.py summary.json) with its dir, lint findings,
    job timing and pixel-diff result."""
    out: dict[str, dict] = {}
    for sj in sorted(root.rglob("summary.json")):
        data = _read(sj)
        if not isinstance(data, dict):
            continue
        sj_parent = sj.parent.resolve()
        for name, s in data.items():
            _validate_name(name)
            if not isinstance(s, dict) or ("counts" not in s and "error" not in s):
                continue
            d = sj.parent / name
            if not d.resolve().is_relative_to(sj_parent):
                raise ValueError(f"sheet directory escapes {sj_parent}: {d}")
            s = dict(s, dir=str(d))
            lint_obj = _read(d / "lint.json")
            s["findings"] = lint_obj.get("findings", []) if isinstance(lint_obj, dict) else []
            timing_obj = _read(d / "timing.json")
            s["timing"] = timing_obj if isinstance(timing_obj, dict) else {}
            pixdiff_obj = _read(d / "pixdiff.json")
            s["pixdiff"] = pixdiff_obj if isinstance(pixdiff_obj, dict) else None
            out[name] = s
    return out


def top_rules(findings: list[dict], n: int = 4) -> str:
    sev = {"critical": 0, "major": 1, "minor": 2}
    c = Counter((f.get("severity"), f.get("rule")) for f in findings if isinstance(f, dict) and f.get("severity") in sev)
    best = sorted(c.items(), key=lambda kv: (sev[kv[0][0]], -kv[1], kv[0][1]))[:n]
    tag = {"critical": "C", "major": "M", "minor": "m"}
    return ", ".join(f"{r} {tag[s]}{'x' + str(k) if k > 1 else ''}" for (s, r), k in best)


def golden_diff(name: str, d: Path) -> str:
    """One line on how the sheet's golden IR differs from tests/golden/drawing/<name>.json."""
    _validate_name(name)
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
    try:
        board_doc = _read_required_json(scoreboard, "scoreboard")
        status_doc = _read_required_json(status, "status")
    except ValueError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 2

    board = board_doc.get("sheets", {}) if board_doc is not None else {}
    if not isinstance(board, dict):
        print(f"ERROR invalid scoreboard.sheets in {scoreboard}", file=sys.stderr)
        return 2

    published: list[str] = []
    if status_doc is not None:
        raw_passed = status_doc.get("passed", [])
        if not isinstance(raw_passed, list):
            print(f"ERROR invalid status.passed in {status}", file=sys.stderr)
            return 2
        for p in raw_passed:
            if not isinstance(p, dict) or not isinstance(p.get("sheet"), str) or not p["sheet"]:
                print(f"ERROR malformed passed entry in {status}: {p!r}", file=sys.stderr)
                return 2
            published.append(_validate_name(p["sheet"]))

    got = collect(root)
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
            lines.append(f"| {_md(name)}{tag} | | ERROR | | | | | | {_md(why)[:160]} | | |")
            (errors if name in published else warnings).append(f"{name}: {str(why)[:300]}")
            continue
        c = s["counts"]
        sc, delta = score(c), "new"
        if isinstance(ref, dict) and "score" in ref:
            dlt = sc - int(ref["score"])
            delta = "same" if dlt == 0 else (f"worse +{dlt}" if dlt > 0 else f"better {dlt}")
            if dlt > 0:
                warnings.append(f"{name}: weighted score {ref['score']} -> {sc} (worse)")
        ok = passes(c)
        if name in published and not ok:
            errors.append(f"{name} is published as passed but now lints "
                          f"{c['critical']} critical / {c['major']} major / {c['minor']} minor")
        lines.append(f"| {_md(name)}{tag} | {_md(s.get('part', ''))} | {'PASS' if ok else 'FAIL'} | {c['critical']} | "
                     f"{c['major']} | {c['minor']} | {sc} | {delta} | {_md(top_rules(s['findings']))} | "
                     f"{_md(s.get('audit_flagged', ''))} | {_md(golden_diff(name, Path(s['dir'])))} |")
    for name in published:
        if name not in got:
            errors.append(f"{name} is published as passed but produced no sheet")
    total = sum(score(s["counts"]) for s in got.values() if "counts" in s)
    ref_total = sum(
        int(r["score"]) for n, r in board.items()
        if n in got and "counts" in got[n] and isinstance(r, dict) and "score" in r
    )
    lines += ["", f"Total score {total}" + (f" (scoreboard {ref_total})" if board else "") +
              ". Score = 1000 x critical + 100 x major + minor. A published sheet (docs/status/drawings.json "
              "`passed`) must lint 0 critical, 0 major, at most 2 minor; anything else here is a warning.", ""]
    timed = [(n, s) for n, s in got.items() if "counts" in s]
    if timed:
        lines += ["### Timings (s)", "", "| sheet | STEP | chain | lint+audit | render | script | job | pixel diff |",
                  "|---|---|---|---|---|---|---|---|"]
        for n, s in timed:
            sec = s.get("seconds") if isinstance(s.get("seconds"), dict) else {}
            tm = s.get("timing") if isinstance(s.get("timing"), dict) else {}
            px = s.get("pixdiff") if isinstance(s.get("pixdiff"), dict) else {}
            step = "cached" if sec.get("step_cached") else sec.get("build", "")
            chg = px.get("changed")
            pd = f"{float(chg) * 100:.2f}% changed" if isinstance(chg, (int, float)) else px.get("note", "")
            lines.append(f"| {_md(n)} | {_md(step)} | {_md(sec.get('chain', ''))} | {_md(sec.get('lint', ''))} | "
                         f"{_md(sec.get('render', ''))} | {_md(tm.get('script_seconds', ''))} | "
                         f"{_md(tm.get('job_seconds', ''))} | {_md(pd)} |")
        lines.append("")
    if errors:
        lines += ["### Hard failures", ""] + [f"- {_md(e)}" for e in errors] + [""]
    if warnings:
        lines += ["### Warnings", ""] + [f"- {_md(w)}" for w in warnings] + [""]
    lines += ["## Balloon audit", "",
              "Printed balloon -> characteristic -> plan row -> printed text -> view. Flags: a row with no balloon "
              "or no printed value, and one printed value carrying several rows with no nX (round 22).", ""]
    for name, s in got.items():
        am = Path(s["dir"]) / "audit.md"
        if am.is_file():
            lines += [
                "<details><summary>" + f"{_md(name)}: {_md(s.get('audit_flagged', '?'))} flagged" + "</summary>",
                "",
                *_fence_block(am.read_text(encoding="utf-8")),
                "</details>",
                "",
            ]
    text = "\n".join(lines) + "\n"
    _atomic_write_text(root / "aggregate.md", text)
    _atomic_write_text(
        root / "aggregate.json",
        json.dumps(
            {"total": total, "errors": errors, "warnings": warnings,
             "sheets": {n: {"part": s.get("part"), "counts": s.get("counts"),
                            "score": score(s["counts"]) if "counts" in s else None,
                            "pass": passes(s["counts"]) if "counts" in s else False, "error": s.get("error"),
                            "audit_flagged": s.get("audit_flagged"), "seconds": s.get("seconds"),
                            "timing": s.get("timing"), "pixdiff": s.get("pixdiff")} for n, s in got.items()}},
            indent=1,
        ),
    )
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
    _atomic_write_text(
        out,
        json.dumps({"note": "Linter results the drawing matrix compares against "
                            "(.github/workflows/drawings.yml). Score = 1000 x critical + 100 x major + "
                            "minor. Rewrite with scripts/scoreboard.py write <artifacts> after a change "
                            "that improves a sheet.",
                    "source": source, "sheets": sheets}, indent=1) + "\n",
    )
    print(f"wrote {out} ({len(sheets)} sheets)")
    return 0


def golden(root: Path, dest: Path) -> int:
    dest.mkdir(parents=True, exist_ok=True)
    dest_res = dest.resolve()
    n = 0
    for name, s in collect(root).items():
        _validate_name(name)
        g = Path(s["dir"]) / "golden.json"
        target = dest / f"{name}.json"
        if not target.resolve().is_relative_to(dest_res):
            raise ValueError(f"golden target escapes {dest_res}: {target}")
        if g.is_file():
            shutil.copyfile(g, target)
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

    if part not in HERO_ORDER:
        print(f"unknown part {part}", file=sys.stderr)
        return 2
    tmp: str | None = None
    try:
        if from_dir is None:
            tmp = tempfile.mkdtemp(prefix=f"publish-{part}-")
            subprocess.run(["gh", "run", "download", str(run_id), "-n", f"drawing-{part}", "-D", tmp], check=True)
            from_dir = Path(tmp)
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
        svgs = sorted(p for p in d.glob("*.svg") if not p.is_symlink())
        if len(svgs) > 1:
            sheet_svgs = [p for p in svgs if re.fullmatch(r".+_[A-Za-z0-9]\.svg", p.name)]
            svgs = sheet_svgs
        if len(svgs) != 1:
            print(f"expected exactly 1 canonical sheet SVG in {d}, found {[p.name for p in svgs]}", file=sys.stderr)
            return 2
        svg = svgs[0]
        png, gold = d / "sheet.png", d / "golden.json"
        missing = [str(p) for p in (svg, png, gold) if not p.is_file()]
        if missing:
            print(f"missing in the artifact: {missing}", file=sys.stderr)
            return 2

        st = _read_required_json(status, "status") or {}
        pn = ((summ or {}).get(part) or {}).get("part") or next(
            (s.get("part_number") for s in st.get("sheets", []) if isinstance(s, dict) and s.get("sheet") == part),
            None,
        )
        if not pn:
            print(f"could not resolve part_number for {part} from summary.json or {status}", file=sys.stderr)
            return 2

        checked = ROOT / "docs" / "samples" / "checked"
        checked.mkdir(parents=True, exist_ok=True)
        svg_rel = f"docs/samples/checked/drawing_hero_{part}.svg"
        shutil.copyfile(svg, ROOT / svg_rel)
        shutil.copyfile(png, checked / f"drawing_hero_{part}.png")
        GOLDEN.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(gold, GOLDEN / f"{part}.json")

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
        _atomic_write_text(status, json.dumps(st, indent=2, ensure_ascii=False) + "\n")
        try:
            status_disp = status.resolve().relative_to(ROOT.resolve())
        except ValueError:
            status_disp = status
        print(f"published {part} ({pn}) from run {run_id}: {svg_rel}, docs/samples/checked/drawing_hero_{part}.png, "
              f"tests/golden/drawing/{part}.json; {status_disp} now lists {n} passed. "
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
    w, h = a.size
    if w == 0 or h == 0:
        raise ValueError(f"empty image {new}: size={a.size}")
    note = None
    if a.size != b.size:
        note = f"sheet size changed {b.size} -> {a.size}"
        b = b.resize(a.size)
    mask = ImageChops.difference(a, b).point(lambda v: 255 if v > 48 else 0)
    changed = sum(1 for v in mask.getdata() if v) / (w * h)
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
