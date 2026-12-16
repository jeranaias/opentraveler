"""CLI body for python -m testbench.synth --n 1000 --seed 1 --out <dir> [--validate] [--workers 8]"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
import time
from pathlib import Path

MAX_SYNTH_N = 100_000


def _gen(args):
    index, seed, out, validate = args
    from testbench.synth import generate_one, step_path_for

    t0 = time.time()
    try:
        truth = generate_one(index, seed, out)
    except Exception as e:
        return {"index": index, "ok": False, "error": f"generate: {type(e).__name__}: {e}"}
    step_path = str(step_path_for(out, truth))
    rec = {"index": index, "part_id": truth["part_id"], "family": truth["family"],
           "step_file": truth["step_file"], "ok": True, "gen_s": round(time.time() - t0, 3)}
    if validate:
        from testbench.synth.validate import validate_part

        v = validate_part(step_path, truth)
        rec["ok"] = v["ok"]
        rec["validation"] = v
    return rec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m testbench.synth")
    ap.add_argument("--n", type=int, default=100)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--start", type=int, default=0, help="first part index")
    ap.add_argument("--out", required=True)
    ap.add_argument("--validate", action="store_true", help="re-measure every STEP against its truth")
    ap.add_argument("--workers", type=int, default=8)
    a = ap.parse_args(argv)
    if a.start < 0:
        ap.error("--start must be >= 0")
    if a.n < 1 or a.n > MAX_SYNTH_N:
        ap.error(f"--n must be between 1 and {MAX_SYNTH_N}, got {a.n}")
    max_workers = max(1, (os.cpu_count() or 4) * 2)
    if a.workers < 1 or a.workers > max_workers:
        ap.error(f"--workers must be between 1 and {max_workers}, got {a.workers}")

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    jobs = [(i, a.seed, str(out), a.validate) for i in range(a.start, a.start + a.n)]
    print(f"synth config: n={a.n} start={a.start} seed={a.seed} workers={a.workers} jobs={len(jobs)} validate={a.validate}",
          flush=True)
    recs = []
    t0 = time.time()
    from testbench.pool import deadline_from_env, run_all
    from testbench.synth import _atomic_write_text, synth_code_digest

    for k, r in enumerate(run_all(_gen, [(j,) for j in jobs], a.workers, deadline_from_env()), 1):
        recs.append(r)
        if not r["ok"]:
            bad = [c["name"] for c in r.get("validation", {}).get("checks", []) if not c["ok"]]
            print(f"FAIL {r.get('part_id', r['index'])}: {r.get('error') or r.get('validation', {}).get('error') or bad}",
                  flush=True)
        if k % 50 == 0:
            print(f"{k}/{len(jobs)} parts", flush=True)
    recs.sort(key=lambda r: r["index"])
    nok = sum(r["ok"] for r in recs)
    summary = {
        "n": len(recs),
        "n_requested": a.n,
        "start": a.start,
        "seed": a.seed,
        "ok": nok,
        "validated": a.validate,
        "completed": True,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "tool_revision": synth_code_digest(),
        "seconds": round(time.time() - t0, 1),
        "parts": recs,
    }
    _atomic_write_text(out / "synth_summary.json", json.dumps(summary, indent=1))
    label = "generated+validated" if a.validate else "generated"
    print(f"{label}: {nok}/{len(recs)} ok in {summary['seconds']} s -> {out}")
    return 0 if nok == len(recs) else 1


