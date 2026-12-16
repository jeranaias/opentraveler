"""End-to-end harness: synthetic parts -> pipeline -> automated review -> release
to Carbon (mock) -> read back -> compare with ground truth -> gallery.

    python -m testbench.e2e --parts <synth dir> --out <run dir> [--workers 8]
        [--backend mock|none] [--kill-mid-release] [--dup-webhooks] [--limit N]
        [--carbon-url URL] [--no-report]

``--parts`` is a directory written by ``python -m testbench.synth`` (or pass
``--generate N --seed S`` to make one inside the run directory).
Stages that are not merged are reported as "module not merged yet" and the
rest of the chain still runs where it can.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import random
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

from testbench import RESULT_SCHEMA
from testbench import metrics as M
from testbench.stages import NOT_MERGED, probe

ROOT = Path(__file__).resolve().parents[1]
MOCK_WINDOW_S = 0.05
WEBHOOK_SECRET = "whsec_testbench_only"
_CALIBRATOR_LOCK = threading.Lock()


# ---------------------------------------------------------------- per part (runs in a worker process)

def _placeholder_drawing(part, reason: str):
    from mfgr.model import Confidence, Drawing

    return Drawing(part_number=part.part_number, revision=part.revision, views=[], dimensions=[],
                   svg_path="", pdf_path="", dxf_path="",
                   confidence=Confidence(score=0.0, ready=False, reasons=[reason]))


def _timed(name: str, fn, log: dict):
    def wrapper(*a, **kw):
        t0 = time.time()
        try:
            v = fn(*a, **kw)
        except Exception as e:
            log[name] = {"status": "error", "detail": f"{type(e).__name__}: {e}"[:500],
                         "seconds": round(time.time() - t0, 3)}
            raise
        log[name] = {"status": "ok", "seconds": round(time.time() - t0, 3)}
        return v
    return wrapper


_HISTORY: dict = {}


def fit_history(cfg: dict, run_dir: Path) -> str | None:
    """Fit the routing calibrator once (main process) on the routing module's synthetic
    demo-shop history and pickle it for the workers. Fitting takes minutes, so it must
    not happen per part or per worker."""
    if cfg.get("history") != "synthetic":
        return None
    import pickle

    from mfgr.pipeline import load_shop
    from mfgr.routing.calibration import Calibrator
    from mfgr.routing.synthetic import synthetic_history

    path = run_dir / "calibrator.pkl"
    with _CALIBRATOR_LOCK:
        if not path.exists():
            cal = Calibrator(synthetic_history(load_shop(), n_parts=cfg.get("history_parts", 200), seed=0))
            payload = pickle.dumps(cal)
            tmp_p: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    dir=run_dir, delete=False, prefix=".calibrator.", suffix=".pkl.tmp"
                ) as f:
                    tmp_p = Path(f.name)
                    f.write(payload)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_p, path)
                tmp_p = None
            finally:
                if tmp_p is not None:
                    tmp_p.unlink(missing_ok=True)
    return str(path)


def _history(cfg: dict):
    """The fitted calibrator (routing accepts one as ``history``), loaded once per worker."""
    path = cfg.get("calibrator")
    if not path:
        return None
    if "cal" not in _HISTORY:
        import pickle

        _HISTORY["cal"] = pickle.loads(Path(path).read_bytes())
    return _HISTORY["cal"]


def _load_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _backend(cfg: dict, **kw):
    from mfgr.carbon.http_backend import HttpBackend, TokenBucket

    w = cfg["mock_window_s"]
    return HttpBackend(cfg["mock_url"], api_key=cfg["mock_key"], bucket=TokenBucket(18, w, 1.0), timeout_s=10,
                       backoff_base_s=0.002, backoff_cap_s=0.05, max_attempts=12,
                       rng=random.Random(cfg.get("seed", 0)), **kw)


def _release_killed(cfg, q_path, draft, shop, out: Path, k: int) -> tuple[object, bool]:
    """Release in a child process that dies right after its k-th HTTP response, then resume."""
    from mfgr.carbon.queue import ReleaseBusy, ReleaseQueue, release_via_queue

    dp, sp = out / "release_draft.json", out / "release_shop.json"
    dp.write_text(draft.model_dump_json(), encoding="utf-8")
    sp.write_text(shop.model_dump_json(), encoding="utf-8")
    cmd = [sys.executable, "-m", "testbench.carbon_mock.worker", "--url", cfg["mock_url"],
           "--queue", q_path, "--draft", str(dp), "--shop", str(sp), "--window-s", str(cfg["mock_window_s"]),
           "--lease-s", "1.0", "--die-after-response", str(k)]
    env = {**os.environ, "CARBON_API_KEY": cfg["mock_key"]}
    p = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=180)
    killed = p.returncode == 9
    q = ReleaseQueue(q_path, lease_s=1.0)
    try:
        st = q.latest_for_draft(draft.id)
        if st is None:
            with _backend(cfg) as be:
                return release_via_queue(q, be, draft, shop), killed
        if st.state == "done":
            return st.result, killed
        if st.state == "failed":
            q.retry(st.release_id)
        deadline = time.monotonic() + 60
        while True:
            try:
                with _backend(cfg) as be:
                    return release_via_queue(q, be, release_id=st.release_id), killed
            except ReleaseBusy:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)
    finally:
        q.close()


def _dup_webhooks(out: Path, truth: dict) -> dict:
    """Deliver the same signed Carbon 'item' event 4 times (3 at once) and count handler runs."""
    from mfgr.carbon.webhooks import SIGNATURE_HEADER, WebhookInbox, sign

    runs = []
    lock = threading.Lock()

    def handler(ev):
        with lock:
            runs.append(ev.eventId)
        time.sleep(0.05)

    inbox = WebhookInbox(str(out / "webhooks.sqlite"), WEBHOOK_SECRET, handlers={"item": handler})
    body = json.dumps({"type": "INSERT", "table": "item", "companyId": "co_test",
                       "eventId": f"evt-{truth['part_id']}", "record": {"readableId": truth["part_id"]}}).encode()
    hdr = {SIGNATURE_HEADER: sign(WEBHOOK_SECRET, body)}
    statuses: list[str] = []

    def deliver():
        r = inbox.handle(hdr, body)
        with lock:
            statuses.append(r.status)

    ts = [threading.Thread(target=deliver) for _ in range(3)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    deliver()
    seen = inbox.seen("co_test", f"evt-{truth['part_id']}") or {}
    return {"deliveries": len(statuses), "handler_runs": len(runs), "statuses": sorted(statuses),
            "recorded_deliveries": seen.get("deliveries"), "ok": len(runs) == 1}


def run_part(truth: dict, parts_dir: str, run_dir: str, cfg: dict) -> dict:
    t_start = time.time()
    pid = truth["part_id"]
    out = Path(run_dir) / "parts" / pid
    out.mkdir(parents=True, exist_ok=True)
    res: dict = {"schema": RESULT_SCHEMA, "part_id": pid, "family": truth["family"], "stages": {}, "metrics": {},
                 "flags": [], "escapes": [], "release": None, "routing_rows": [], "errors": []}
    st = res["stages"]
    step = str(Path(parts_dir) / "parts" / truth["step_file"])

    run, why = probe("pipeline")
    if run is None:
        for s in ("geometry", "routing", "inspection", "drawing"):
            st[s] = {"status": "missing", "detail": why}
        res["seconds"] = round(time.time() - t_start, 2)
        return res
    from mfgr.model import PartInput
    from mfgr.pipeline import PipelineError, Stages, load_shop

    part = PartInput(**truth["part_input"], step_path=step)
    stages = Stages(history=lambda: _history(cfg))
    for s in ("geometry", "routing", "inspection", "drawing"):
        _fn, why_stage = probe(s)
        st[s] = {"status": "missing", "detail": why_stage} if why_stage else {"status": "pending"}
    shop = load_shop()
    kw = {"analyze": _timed("geometry", stages.analyze, st),
          "draft_routing": _timed("routing", stages.draft_routing, st),
          "draft_plan": _timed("inspection", stages.draft_plan, st)}
    if st["drawing"]["status"] == "missing":
        kw["draft_drawing"] = lambda p, *_a: _placeholder_drawing(p, f"drawing {NOT_MERGED}")
    else:
        kw["draft_drawing"] = _timed("drawing", stages.draft_drawing, st)
    draft = None
    try:
        draft = run(part, str(out), stages=stages.with_(**kw), draft_id=f"tb-{pid}", shop=shop)
    except PipelineError as e:
        res["errors"].append(f"pipeline stopped at {e.stage}: {e.cause}"[:500])
    except Exception as e:  # noqa: BLE001
        res["errors"].append(f"pipeline: {type(e).__name__}: {e}"[:500])
    for s, v in st.items():
        if v["status"] == "pending":
            v.update(status="skipped", detail="an earlier stage failed")

    # ---- score whatever exists
    shop_d = shop.model_dump(mode="json")
    geo = _load_json(out / "geometry.json")
    rout = _load_json(out / "routing.json")
    plan = _load_json(out / "inspection.json")
    drw = _load_json(out / "drawing.json") if st["drawing"]["status"] == "ok" else None
    m = res["metrics"]
    if geo:
        m["features"] = M.score_features(truth, geo)
        res["glb"] = os.path.relpath(out / "model.glb", run_dir) if (out / "model.glb").exists() else None
    if rout:
        rows = M.routing_rows(rout, shop_d)
        res["routing_rows"] = rows
        m["routing"] = M.score_routing(truth, rows, rout.get("questions", []))
        ref = M.reference_minutes(truth)
        got = M.routing_minutes(rows, ref["quantity"])
        ref_min = ref["per_part_min"]
        rel_err = 0.0 if not ref_min else round((got - ref_min) / ref_min, 4)
        m["time"] = {"reference_min": round(ref_min, 2), "routing_min": round(got, 2),
                     "rel_error": rel_err}
        res["questions"] = rout.get("questions", [])
        res["escapes"] += m["routing"]["escapes"]
    if plan:
        m["inspection"] = M.score_inspection(truth, plan, geo)
        res["escapes"] += m["inspection"]["escapes"]
    if drw:
        m["drawing"] = M.score_drawing(truth, drw)
        res["escapes"] += m["drawing"]["escapes"]
        if drw.get("svg_path"):
            res["drawing_svg"] = drw["svg_path"]

    if draft is None:
        res["seconds"] = round(time.time() - t_start, 2)
        return res

    # ---- automated review
    from testbench.review import approve, flags, line_count

    res["flags"] = flags(draft)
    for f in res["flags"]:
        f["expected"] = M.expected_flag(truth, f)  # a question the truth part was built to ask
    res["lines"] = line_count(draft)
    draft = approve(draft, testbench_context=True)

    # ---- release, read back, release again (duplicate check)
    if cfg.get("backend") == "mock":
        from mfgr.carbon.queue import ReleaseQueue, release_via_queue

        rel: dict = {"backend": "mock", "expected_ops": len(draft.routing.operations),
                     "expected_chars": len(draft.inspection.characteristics)}
        q_path = str(Path(run_dir) / "release_queue.sqlite")
        try:
            if cfg.get("kill_mid_release"):
                k = random.Random(f"kill:{pid}").randint(1, 25)
                r1, killed = _release_killed(cfg, q_path, draft, shop, out, k)
                rel["kill"] = {"after_response": k, "killed": killed}
            else:
                q1 = ReleaseQueue(q_path)
                try:
                    with _backend(cfg) as be:
                        r1 = release_via_queue(q1, be, draft, shop)
                finally:
                    q1.close()
            rel.update(ok=r1.ok, error=r1.error, calls=r1.calls, readback_diff=r1.readback_diff,
                       item_id=r1.carbon_item_id, make_method_id=r1.carbon_make_method_id,
                       plan_id=r1.carbon_inspection_plan_id, operation_ids=r1.carbon_operation_ids)
            if r1.ok:
                q2 = ReleaseQueue(q_path)
                try:
                    with _backend(cfg) as be:
                        rb = be.read_back(r1.carbon_item_id)
                        r2 = release_via_queue(q2, be, draft, shop)
                finally:
                    q2.close()
                ops_back = rb.get("operations") if isinstance(rb, dict) else None
                chars_back = None
                if isinstance(rb, dict):
                    if "characteristics" in rb:
                        chars_back = rb["characteristics"]
                    elif "features" in rb:
                        chars_back = rb["features"]
                        rel["readback_chars_source"] = "features"
                    else:
                        rel["readback_chars_missing"] = True
                rel["readback_ops"] = len(ops_back) if ops_back is not None else None
                rel["readback_chars"] = len(chars_back) if chars_back is not None else None
                rel["second"] = {"ok": r2.ok, "same_item": r2.carbon_item_id == r1.carbon_item_id,
                                 "same_method": r2.carbon_make_method_id == r1.carbon_make_method_id,
                                 "readback_diff": r2.readback_diff, "error": r2.error}
        except Exception as e:  # noqa: BLE001
            rel.update(ok=False, error=f"{type(e).__name__}: {e}"[:500], trace=traceback.format_exc()[-1500:])
        res["release"] = rel
    if cfg.get("dup_webhooks"):
        try:
            res["webhooks"] = _dup_webhooks(out, truth)
        except Exception as e:  # noqa: BLE001
            res["webhooks"] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
    res["seconds"] = round(time.time() - t_start, 2)
    return res


def _run_part_safe(truth, parts_dir, run_dir, cfg):
    try:
        return run_part(truth, parts_dir, run_dir, cfg)
    except BaseException as e:  # noqa: BLE001 - one bad part must not stop the run
        return {"schema": RESULT_SCHEMA, "part_id": truth["part_id"], "family": truth["family"], "stages": {},
                "metrics": {}, "flags": [], "escapes": [], "errors": [f"harness: {type(e).__name__}: {e}"[:500]],
                "release": None, "routing_rows": []}


# ---------------------------------------------------------------- verdicts + summary

def verdict(res: dict, mock_counts: dict | None) -> dict:
    """Pass/fail chips for one part. A chip is None when its stage did not run."""
    m = res.get("metrics", {})
    chips: dict[str, bool | None] = {}
    f = m.get("features")
    chips["features"] = None if f is None else (f["recall"] == 1.0 and f["precision"] == 1.0)
    r = m.get("routing")
    chips["routing"] = None if r is None else (r["sequence_match"] and not r["missing_questions"])
    i = m.get("inspection")
    chips["inspection"] = None if i is None else i["coverage"] == 1.0
    d = m.get("drawing")
    chips["drawing"] = None if d is None else (d["coverage"] == 1.0 and d["all_checks_pass"] is not False)
    chips["no_escapes"] = not res.get("escapes")
    rel = res.get("release")
    if rel:
        chips["release"] = bool(rel.get("ok"))
        chips["readback"] = (bool(rel.get("ok")) and not rel.get("readback_diff")
                             and rel.get("readback_ops") == rel.get("expected_ops")
                             and rel.get("readback_chars") == rel.get("expected_chars"))
        sec = rel.get("second") or {}
        dup_ok = bool(sec.get("ok") and sec.get("same_item") and sec.get("same_method") and not sec.get("readback_diff"))
        if mock_counts is not None:
            dup_ok = dup_ok and mock_counts.get("items") == 1 and mock_counts.get("drafts") == 0 \
                and mock_counts.get("make_methods") == 1 and not mock_counts.get("problems")
        chips["no_duplicates"] = dup_ok if rel.get("ok") else False
    else:
        chips["release"] = chips["readback"] = chips["no_duplicates"] = None
    if "webhooks" in res:
        chips["webhooks_once"] = bool(res["webhooks"].get("ok"))
    ran = [v for v in chips.values() if v is not None]
    missing = [s for s, v in res.get("stages", {}).items() if v.get("status") == "missing"]
    failed = (not all(ran)) or bool(res.get("errors"))
    status = "fail" if failed else ("incomplete" if missing or chips["release"] is None else "pass")
    first_pass = (status == "pass" and not res.get("flags"))
    # passed, and every flag is a question the truth part was built to ask; any other flag disqualifies
    first_pass_expected = (status == "pass" and all(f.get("expected") for f in res.get("flags", [])))
    return {"chips": chips, "status": status, "first_pass": first_pass,
            "first_pass_expected": first_pass_expected, "missing_stages": missing}


def _pct(xs, q):
    if not xs:
        return None
    s = sorted(xs)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


def status_json(summ: dict, results: list[dict]) -> dict:
    """Headline figures for docs/status/testbench.json (shown on the site)."""
    per = sorted(r.get("seconds", 0) for r in results)
    return {
        "suite": "testbench_e2e",
        "date": time.strftime("%Y-%m-%d"),
        "parts": summ["n"],
        "passed": summ["pass"],
        "failed": summ["fail"],
        "incomplete": summ["incomplete"],
        "escaped_errors": summ["escaped_errors"],
        "flagged": sum(1 for r in results if any(f["where"] != "question" for f in r.get("flags", []))),
        "flag_rate": None if summ["flag_rate"] is None else round(summ["flag_rate"], 4),
        "first_pass_yield": round(summ["first_pass_yield"], 4),
        "first_pass_yield_expected": round(summ["first_pass_yield_expected"], 4),
        "release": {"attempted": summ["release_attempted"], "ok": summ["release_ok"],
                    "duplicates_clean": summ["duplicates_clean"], "killed_mid_release": summ["kills"],
                    "webhooks_once": summ["webhooks_once"]},
        "accuracy": {k: None if summ[k] is None else round(summ[k], 4)
                     for k in ("feature_recall", "feature_precision", "sequence_match_rate",
                               "characteristic_coverage")},
        "time_rel_error_abs_median": summ["time_rel_error"]["abs_median"],
        "timing": {"seconds_total": summ.get("seconds"), "workers": summ["config"].get("workers"),
                   "per_part_median_s": per[len(per) // 2] if per else None,
                   "per_part_p95_s": per[int(len(per) * 0.95)] if per else None},
        "stages_not_merged": sorted({s for r in results for s in r["verdict"].get("missing_stages", [])}),
    }


def summarize(results: list[dict], cfg: dict) -> dict:
    n = len(results)
    rel = [r for r in results if r.get("release")]
    rel_ok = [r for r in rel if r["release"].get("ok") and not r["release"].get("readback_diff")]
    esc = sum(len(r.get("escapes", [])) for r in results)
    lines = sum(r.get("lines", 0) for r in results)
    nflags = sum(len([f for f in r.get("flags", []) if f["where"] != "question"]) for r in results)
    terr = [r["metrics"]["time"]["rel_error"] for r in results if "time" in r.get("metrics", {})]
    fr = [r["metrics"]["features"] for r in results if "features" in r.get("metrics", {})]
    cov = [r["metrics"]["inspection"]["coverage"] for r in results if "inspection" in r.get("metrics", {})]
    seq = [r["metrics"]["routing"]["sequence_match"] for r in results if "routing" in r.get("metrics", {})]
    stage_status: dict[str, dict[str, int]] = {}
    for r in results:
        for s, v in r.get("stages", {}).items():
            d = stage_status.setdefault(s, {})
            d[v["status"]] = d.get(v["status"], 0) + 1
    tm, tp = sum(f["matched"] for f in fr), sum(f["predicted"] for f in fr)
    tt = sum(f["truth"] for f in fr)
    return {
        "n": n,
        "config": {k: v for k, v in cfg.items() if k not in ("mock_key",)},
        "stages": stage_status,
        "release_attempted": len(rel), "release_ok": len(rel_ok),
        "duplicates_clean": sum(bool(r["verdict"]["chips"].get("no_duplicates")) for r in rel),
        "escaped_errors": esc,
        "first_pass_yield": sum(r["verdict"]["first_pass"] for r in results) / n if n else 0.0,
        "first_pass_yield_expected": (sum(bool(r["verdict"].get("first_pass_expected")) for r in results) / n
                                      if n else 0.0),
        "pass": sum(r["verdict"]["status"] == "pass" for r in results),
        "fail": sum(r["verdict"]["status"] == "fail" for r in results),
        "incomplete": sum(r["verdict"]["status"] == "incomplete" for r in results),
        "flag_rate": nflags / lines if lines else None,
        "feature_recall": tm / tt if tt else None,
        "feature_precision": tm / tp if tp else None,
        "sequence_match_rate": sum(seq) / len(seq) if seq else None,
        "characteristic_coverage": sum(cov) / len(cov) if cov else None,
        "time_rel_error": {"n": len(terr), "p10": _pct(terr, 0.1), "p50": _pct(terr, 0.5), "p90": _pct(terr, 0.9),
                           "abs_median": _pct([abs(x) for x in terr], 0.5), "values": [round(x, 4) for x in terr]},
        "webhooks_once": sum(bool(r.get("webhooks", {}).get("ok")) for r in results) if cfg.get("dup_webhooks") else None,
        "kills": sum(bool((r.get("release") or {}).get("kill", {}).get("killed")) for r in results),
    }


# ---------------------------------------------------------------- main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m testbench.e2e")
    ap.add_argument("--parts", help="synth output dir (contains parts/*.json + *.step)")
    ap.add_argument("--generate", type=int, help="generate N parts into <out>/synth first")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--backend", choices=["mock", "none"], default="mock")
    ap.add_argument("--kill-mid-release", action="store_true")
    ap.add_argument("--dup-webhooks", action="store_true")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--history", choices=["synthetic", "none"], default="synthetic",
                    help="shop history passed to routing (synthetic demo-shop history by default)")
    ap.add_argument("--history-parts", type=int, default=200, help="parts in the synthetic history")
    ap.add_argument("--carbon-url", help="base URL of a Carbon instance, for links in the gallery")
    ap.add_argument("--deadline-s", type=float, help="fail (kill the workers) if the parts are not done in this time")
    ap.add_argument("--golden", help="testbench/golden dir with downloaded NIST data (optional)")
    ap.add_argument("--no-report", action="store_true")
    a = ap.parse_args(argv)

    run_dir = Path(a.out).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    parts_dir = Path(a.parts).resolve() if a.parts else run_dir / "synth"
    if a.generate:
        from testbench.synth.cli import main as synth_main

        synth_main(["--n", str(a.generate), "--seed", str(a.seed), "--out", str(parts_dir), "--validate",
                    "--workers", str(a.workers)])
    from testbench.synth import load_truths

    truths = load_truths(parts_dir)[: a.limit] if a.limit else load_truths(parts_dir)
    cfg = {"backend": a.backend, "kill_mid_release": a.kill_mid_release, "dup_webhooks": a.dup_webhooks,
           "workers": a.workers, "carbon_url": a.carbon_url, "history": a.history, "history_parts": a.history_parts, "parts_dir": str(parts_dir), "seed": a.seed}
    print(f"{len(truths)} parts, {a.workers} workers, backend={a.backend}", flush=True)

    calibrator_path: str | None = None
    if a.history == "synthetic":
        t_fit = time.time()
        calibrator_path = fit_history(cfg, run_dir)
        cfg["calibrator"] = calibrator_path
        print(f"routing calibrator ready ({time.time() - t_fit:.0f} s)", flush=True)
    srv = None
    results = []
    t0 = time.time()
    (run_dir / "results").mkdir(exist_ok=True)
    try:
        with contextlib.ExitStack() as stack:
            if a.backend == "mock":
                serve, why = probe("carbon_mock")
                if serve is None or probe("release")[0] is None:
                    print(f"release skipped: {why or probe('release')[1]}", flush=True)
                    cfg["backend"] = "none"
                else:
                    from testbench.carbon_mock.app import MockConfig

                    srv = stack.enter_context(serve(MockConfig(window_s=MOCK_WINDOW_S), seed_shop=False))
                    cfg.update(mock_url=srv.url, mock_key=srv.key, mock_window_s=MOCK_WINDOW_S)
                    # create the shop once, before workers race to do it
                    from mfgr.pipeline import load_shop

                    with _backend(cfg, allow_create_resources=True) as be:
                        be.ensure_shop(load_shop())

            import testbench.e2e as mod  # submit by importable name (spawn-safe under python -m)

            from testbench.pool import deadline_from_env, run_all

            jobs = [(t, str(parts_dir), str(run_dir), cfg) for t in truths]
            for k, res in enumerate(
                run_all(mod._run_part_safe, jobs, a.workers, a.deadline_s or deadline_from_env()), 1
            ):
                counts = None
                if srv is not None and res.get("release"):
                    counts = dict(srv.state.counts(srv.company, res["part_id"]))
                    counts["problems"] = [p for p in srv.state.problems(srv.company) if res["part_id"] in p]
                    res["release"]["carbon_counts"] = counts
                    if a.carbon_url and res["release"].get("item_id"):
                        res["release"]["carbon_link"] = f"{a.carbon_url.rstrip('/')}/x/part/{res['release']['item_id']}"
                res["verdict"] = verdict(res, counts)
                (run_dir / "results" / f"{res['part_id']}.json").write_text(
                    json.dumps(res, indent=1), encoding="utf-8"
                )
                results.append(res)
                if k % 10 == 0 or k == len(truths):
                    print(f"{k}/{len(truths)} parts, {time.time() - t0:.0f} s", flush=True)
    finally:
        if calibrator_path:
            Path(calibrator_path).unlink(missing_ok=True)
    results.sort(key=lambda r: r["part_id"])
    summ = summarize(results, cfg)
    summ["seconds"] = round(time.time() - t0, 1)
    (run_dir / "e2e_summary.json").write_text(json.dumps(summ, indent=1), encoding="utf-8")
    (run_dir / "testbench_status.json").write_text(json.dumps(status_json(summ, results), indent=1),
                                                   encoding="utf-8")
    print(json.dumps({k: v for k, v in summ.items() if k not in ("time_rel_error", "config")}, indent=1))
    if not a.no_report:
        from testbench.report.build import build

        html = build(parts_dir, run_dir, golden=a.golden, workers=a.workers)
        print(f"gallery: {html}")
    return 0 if summ["escaped_errors"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
