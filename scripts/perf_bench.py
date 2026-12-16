"""Benchmark the API and the drafting pipeline under a synthetic load (scripts/perf_load.py).

    # start a server on a fresh data dir, upload the load, wait for every part, measure
    python scripts/perf_bench.py --src src --data out/perf/data --manifest out/perf/load/manifest.json \
        --workers 4 --port 8891 --report out/perf/branch.json

    # only measure the API of a server on an existing data dir (e.g. 1,000 drafted parts)
    python scripts/perf_bench.py --src src --data out/perf/data --no-upload --report out/perf/api.json

It works against older servers too (no /queue: it polls each upload's /parts/{id}). If the
server dies it is restarted and the restart counted: a part that takes the server down shows
up as "server restarts", and the upload is reported failed.

Reports: time to draft all parts, parts drafted / failed (with the reasons), worker crashes
and timeouts survived, server restarts, latency (p50 / p95 / max ms) of the list, summary,
detail and status endpoints, and memory (API process, and the peak worker when known).
"""

from __future__ import annotations

import argparse
import json
import os
import random
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def rss_mb(pid: int) -> float | None:
    try:
        import psutil

        return psutil.Process(pid).memory_info().rss / 1048576
    except Exception:  # noqa: BLE001 - no psutil: the repo's own reader
        pass
    try:
        from mfgr.jobs.limits import rss_mb as _rss

        return _rss(pid)
    except Exception:  # noqa: BLE001 - an older tree has no mfgr.jobs
        return None


def tree_rss_mb(pid: int) -> float | None:
    """The server and its children (workers, geometry subprocesses), when psutil is around."""
    try:
        import psutil

        p = psutil.Process(pid)
        return sum(x.memory_info().rss for x in [p, *p.children(recursive=True)]) / 1048576
    except Exception:  # noqa: BLE001
        return None


class Server:
    def __init__(self, a):
        self.a = a
        self.proc: subprocess.Popen | None = None
        self.restarts = 0
        self.base = f"http://127.0.0.1:{a.port}"

    def start(self) -> None:
        env = dict(os.environ)
        env.update({"MFGR_DATA_DIR": str(Path(self.a.data).resolve()), "PYTHONPATH": str(Path(self.a.src).resolve()),
                    "MFGR_WORKERS": str(self.a.workers), "MFGR_TEST_HOOKS": "1"})
        if self.a.insecure:
            env["MFGR_AUTH_HEADER"] = ""
        if self.a.job_timeout:
            env["MFGR_JOB_TIMEOUT_S"] = str(self.a.job_timeout)
        log = open(Path(self.a.data) / f"server-{self.restarts}.log", "wb")
        self.proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "mfgr.api.app:app", "--host", "127.0.0.1",
                                      "--port", str(self.a.port), "--log-level", "warning"],
                                     cwd=str(Path(self.a.src).resolve().parent), env=env, stdout=log, stderr=log)
        t0 = time.time()
        while time.time() - t0 < 180:
            if self.proc.poll() is not None:
                self.proc.terminate()
                raise RuntimeError(f"server exited at start (code {self.proc.returncode}); see {log.name}")
            try:
                if httpx.get(self.base + "/health", timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        self.proc.terminate()
        raise RuntimeError("server did not come up")

    def alive(self) -> bool:
        if self.proc is None or self.proc.poll() is not None:
            return False
        try:
            return httpx.get(self.base + "/health", timeout=20).status_code == 200
        except httpx.HTTPError:
            return self.proc.poll() is None  # busy, not dead

    def ensure(self) -> bool:
        """Restart a dead server. True when it had died."""
        if self.proc is not None and self.proc.poll() is None:
            return False
        self.restarts += 1
        self.start()
        return True

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(20)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def pct(xs: list[float], p: float) -> float:
    if not xs:
        return float("nan")
    xs = sorted(xs)
    k = max(0, min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1)))))
    return xs[k]


def timed(c: httpx.Client, url: str, n: int, params=None, timeout: float = 600) -> dict:
    ms, codes = [], {}
    for _ in range(n):
        t = time.perf_counter()
        try:
            r = c.get(url, params=params, timeout=timeout)
            codes[r.status_code] = codes.get(r.status_code, 0) + 1
        except httpx.HTTPError as e:
            codes[type(e).__name__] = codes.get(type(e).__name__, 0) + 1
        ms.append((time.perf_counter() - t) * 1000)
    return {"n": n, "p50": round(statistics.median(ms), 1), "p95": round(pct(ms, 95), 1), "max": round(max(ms), 1),
            "codes": codes}


def upload_all(srv: Server, parts: list[dict]) -> dict[str, dict]:
    subs = {}
    with httpx.Client(base_url=srv.base, timeout=120, headers={"X-User": "bench"}) as c:
        for m in parts:
            data = {k: str(m[k]) for k in ("part_number", "description", "material", "quantity", "finish", "project")
                    if m.get(k) not in (None, "")}
            data["user"] = "bench"
            for attempt in range(3):
                try:
                    with open(m["file"], "rb") as fh:
                        r = c.post("/parts", data=data, files={"file": (Path(m["file"]).name, fh, "application/step")})
                    r.raise_for_status()
                    subs[r.json()["draft_id"]] = m
                    break
                except httpx.HTTPError:
                    srv.ensure()
                    time.sleep(1)
    return subs


def wait_drafted(srv: Server, subs: dict[str, dict], timeout_s: float, sample) -> dict:
    t0 = time.time()
    state: dict[str, dict] = {}
    has_queue = None
    last_print = 0.0
    with httpx.Client(base_url=srv.base, timeout=60, headers={"X-User": "bench"}) as c:
        while time.time() - t0 < timeout_s:
            if srv.ensure():
                print(f"[{time.time() - t0:6.0f}s] server died: restarted ({srv.restarts})", flush=True)
            sample()
            try:
                q_resp = c.get("/queue")
                if q_resp.status_code == 200:
                    has_queue = True
                    q = q_resp.json()["queue"]
                open_ids = [s for s in subs if state.get(s, {}).get("state") not in ("done", "failed")]
                if has_queue:
                    if q["queued"] == 0 and q["running"] == 0:
                        for s in open_ids:
                            state[s] = c.get(f"/parts/{s}").json()
                        open_ids = [s for s in subs if state.get(s, {}).get("state") not in ("done", "failed")]
                        if not open_ids:
                            break
                else:
                    for s in open_ids:
                        state[s] = c.get(f"/parts/{s}").json()
                    if all(state.get(s, {}).get("state") in ("done", "failed") for s in subs):
                        break
                if time.time() - last_print > 30:
                    done = sum(1 for s in subs if state.get(s, {}).get("state") == "done")
                    extra = ""
                    if has_queue:
                        extra = f" queue={q}"
                    print(f"[{time.time() - t0:6.0f}s] polled{extra} known-done={done}", flush=True)
                    last_print = time.time()
            except httpx.HTTPError as e:
                print(f"[{time.time() - t0:6.0f}s] poll error {type(e).__name__}", flush=True)
            time.sleep(5)
        for s in subs:  # final states
            try:
                state[s] = c.get(f"/parts/{s}").json()
            except httpx.HTTPError:
                state.setdefault(s, {"state": "unknown"})
    return {"seconds": round(time.time() - t0, 1), "state": state}


def measure_api(srv: Server, reps: int) -> dict:
    out: dict = {}
    with httpx.Client(base_url=srv.base, headers={"X-User": "bench"}) as c:
        first = c.get("/drafts", params={"limit": 1}, timeout=900)
        paged = first.status_code == 200 and "next_cursor" in first.json()
        t = time.perf_counter()
        full = c.get("/drafts", timeout=1800)
        out["list_full_cold_ms"] = round((time.perf_counter() - t) * 1000, 1)
        rows = full.json().get("drafts", [])
        out["drafts"] = len(rows)
        out["list_full"] = timed(c, "/drafts", max(3, reps // 10), timeout=1800)
        ids = [r["id"] for r in rows]
        if paged:
            out["list_page"] = timed(c, "/drafts", reps, params={"limit": 60})
            body = c.get("/drafts", params={"limit": 60}).json()
            if body.get("next_cursor"):
                out["list_page2"] = timed(c, "/drafts", reps, params={"limit": 60, "cursor": body["next_cursor"]})
            out["list_search"] = timed(c, "/drafts", reps, params={"limit": 60, "q": "plate"})
            out["list_filter_sort"] = timed(c, "/drafts", reps, params={"limit": 60, "status": "review", "sort": "flags"})
            out["summary"] = timed(c, "/drafts/summary", reps)
            out["queue"] = timed(c, "/queue", reps)
        if ids:
            rnd = random.Random(1)
            ms = []
            for _ in range(reps):
                t = time.perf_counter()
                c.get(f"/drafts/{rnd.choice(ids)}", timeout=600)
                ms.append((time.perf_counter() - t) * 1000)
            out["detail"] = {"n": reps, "p50": round(statistics.median(ms), 1), "p95": round(pct(ms, 95), 1),
                             "max": round(max(ms), 1)}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, help="the src/ directory of the tree to run")
    ap.add_argument("--data", required=True)
    ap.add_argument("--manifest")
    ap.add_argument("--limit", type=int, default=0, help="upload only the first N parts of the manifest")
    ap.add_argument("--include", default="", help="comma list of part numbers always included (e.g. meshes, hooks)")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--port", type=int, default=8891)
    ap.add_argument("--reps", type=int, default=60)
    ap.add_argument("--timeout", type=float, default=6 * 3600, help="give up waiting for drafts after this long")
    ap.add_argument("--job-timeout", type=float, default=0)
    ap.add_argument("--no-upload", action="store_true")
    ap.add_argument("--fresh", action="store_true", help="empty the data dir first")
    ap.add_argument("--insecure", action="store_true", help="allow running without auth (disables MFGR_AUTH_HEADER)")
    ap.add_argument("--report", required=True)
    a = ap.parse_args(argv)
    if not a.insecure and not os.environ.get("MFGR_AUTH_TOKEN"):
        print("ERROR: set --insecure or MFGR_AUTH_TOKEN to run the benchmark", file=sys.stderr)
        return 1
    data = Path(a.data)
    if a.fresh and data.exists():
        import shutil

        shutil.rmtree(data)
    data.mkdir(parents=True, exist_ok=True)
    srv = Server(a)
    report: dict = {"src": str(Path(a.src).resolve()), "workers": a.workers}
    peak = {"api_mb": 0.0, "tree_mb": 0.0}

    def sample():
        if srv.proc and srv.proc.poll() is None:
            m = rss_mb(srv.proc.pid)
            if m:
                peak["api_mb"] = max(peak["api_mb"], m)
            t = tree_rss_mb(srv.proc.pid)
            if t:
                peak["tree_mb"] = max(peak["tree_mb"], t)

    try:
        srv.start()
        if not a.no_upload:
            parts = json.loads(Path(a.manifest).read_text())
            parts = [m for m in parts if m.get("part_number")]
            if a.limit:
                want = {p for p in a.include.split(",") if p}
                pick = [m for m in parts if m["part_number"] in want]
                rest = [m for m in parts if m["part_number"] not in want]
                parts = pick + rest[:max(0, a.limit - len(pick))]
                if len(parts) < a.limit:
                    print(f"WARNING: --limit {a.limit} but only {len(parts)} parts available", flush=True)
            t0 = time.time()
            subs = upload_all(srv, parts)
            report["upload_s"] = round(time.time() - t0, 1)
            print(f"uploaded {len(subs)} parts in {report['upload_s']} s", flush=True)
            # the API while the parts draft
            live = {}

            def probe():
                with httpx.Client(base_url=srv.base, headers={"X-User": "bench"}) as c:
                    ms = []
                    while not live.get("stop"):
                        t = time.perf_counter()
                        try:
                            c.get("/drafts", params={"limit": 60}, timeout=60)
                        except httpx.HTTPError:
                            pass
                        ms.append((time.perf_counter() - t) * 1000)
                        if live.get("stop"):
                            break
                        time.sleep(1.0)
                        if live.get("stop"):
                            break
                    live["ms"] = ms

            th = threading.Thread(target=probe, daemon=True)
            th.start()
            w = wait_drafted(srv, subs, a.timeout, sample)
            live["stop"] = True
            th.join(1000)
            if th.is_alive():
                report["probe_corrupted"] = True
            st = w["state"]
            failed = {s: (subs[s]["part_number"], (st.get(s, {}).get("error") or "")[:160]) for s in subs
                      if st.get(s, {}).get("state") != "done"}
            report["draft_all_s"] = w["seconds"]
            report["parts"] = len(subs)
            report["drafted"] = len(subs) - len(failed)
            report["failed"] = sorted(failed.values())
            ms = live.get("ms", [])
            report["list_while_drafting"] = {"n": len(ms), "p50": round(statistics.median(ms), 1) if ms else None,
                                             "p95": round(pct(ms, 95), 1) if ms else None,
                                             "max": round(max(ms), 1) if ms else None}
        try:
            q = httpx.get(srv.base + "/queue", timeout=30)
            if q.status_code == 200 and q.json().get("workers"):
                wk = q.json()["workers"]
                report["worker_crashes"] = wk.get("crashes")
                report["worker_timeouts"] = wk.get("timeouts")
                report["worker_peak_mb"] = wk.get("peak_worker_mb")
                report["workers_started"] = wk.get("started")
        except httpx.HTTPError:
            pass
        report["server_restarts"] = srv.restarts
        # let background checks / thumbnails settle before timing the API
        if not a.no_upload:
            time.sleep(5)
        sample()
        report["api"] = measure_api(srv, a.reps)
        sample()
        report["api_peak_mb"] = round(peak["api_mb"], 1)
        report["server_tree_peak_mb"] = round(peak["tree_mb"], 1) or None
    finally:
        srv.stop()
    Path(a.report).parent.mkdir(parents=True, exist_ok=True)
    Path(a.report).write_text(json.dumps(report, indent=1))
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
