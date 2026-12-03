"""A store of N drafts for timing the API, made by replicating drafted parts.

    python scripts/perf_seed.py --from out/perf/data --to out/perf/seed1000 --n 1000

Every draft in the source data dir is copied, round robin, under a new id and part number
(PERF-S0001, ...), with its working directory (sheet, model, stage files) and its paths
rewritten, so each copy is a real drafted part with its own files. The result is an
ordinary data dir any version of the API can serve. Nothing is re-drafted.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

PROJECTS = ["ALPHA", "BETA", "GAMMA", "DELTA", None]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="src", required=True)
    ap.add_argument("--to", dest="dst", required=True)
    ap.add_argument("--n", type=int, default=1000)
    a = ap.parse_args(argv)
    src, dst = Path(a.src).resolve(), Path(a.dst).resolve()
    if dst.exists():
        shutil.rmtree(dst)
    (dst / "drafts").mkdir(parents=True)
    if (src / "shop.json").is_file():
        shutil.copyfile(src / "shop.json", dst / "shop.json")
    rows = sqlite3.connect(src / "mfgr.sqlite3").execute(
        "SELECT id, data FROM drafts ORDER BY created_at").fetchall()
    if not rows:
        raise SystemExit("no drafts in the source")
    from mfgr.api.store import Store, now
    from mfgr.model import Draft

    store = Store(dst / "mfgr.sqlite3")
    t0 = time.time()
    for i in range(a.n):
        old_id, data = rows[i % len(rows)]
        new_id = f"s{i:05d}{old_id[:6]}"
        sd, dd = src / "drafts" / old_id, dst / "drafts" / new_id
        if sd.is_dir():
            shutil.copytree(sd, dd)
        text = data.replace(str(sd), str(dd)).replace(str(sd).replace("\\", "\\\\"), str(dd).replace("\\", "\\\\"))
        d = Draft.model_validate_json(text)
        pn = f"PERF-S{i:04d}"
        part = d.part.model_copy(update={"part_number": pn, "project": PROJECTS[i % len(PROJECTS)]})
        d = d.model_copy(update={"id": new_id, "part": part})
        store.insert_draft(d)
        store.audit(new_id, "seed", "drafted", None, None, {"copied_from": old_id})
        for f in ("draft.json",):
            p = dd / f
            if p.is_file():
                p.write_text(d.model_dump_json(indent=2), encoding="utf-8")
        if (i + 1) % 200 == 0:
            print(f"{i + 1}/{a.n}", flush=True)
    store.close()
    print(json.dumps({"drafts": a.n, "from": len(rows), "seconds": round(time.time() - t0, 1), "at": now()}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
