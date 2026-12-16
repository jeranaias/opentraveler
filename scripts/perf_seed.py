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
from contextlib import closing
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
    if a.n < 1 or a.n > 1_000_000:
        ap.error("--n must be in [1, 1000000]")
    src, dst = Path(a.src).resolve(), Path(a.dst).resolve()
    # Guard: refuse to rmtree root, home, or non-empty dirs without marker
    if dst.exists():
        if dst == dst.parent or dst == Path.home():
            ap.error("refusing to delete root or home directory")
        marker = dst / ".perf-seed"
        if not marker.exists() and any(dst.iterdir()):
            ap.error("destination is non-empty and lacks .perf-seed marker")
        shutil.rmtree(dst)
    (dst / "drafts").mkdir(parents=True)
    if (src / "shop.json").is_file():
        shutil.copyfile(src / "shop.json", dst / "shop.json")
    src_db = src / "mfgr.sqlite3"
    if not src_db.is_file():
        raise SystemExit("source database not found")
    with closing(sqlite3.connect(f"file:{src_db}?mode=ro", uri=True)) as conn:
        rows = conn.execute(
            "SELECT id, data FROM drafts ORDER BY created_at").fetchall()
    if not rows:
        raise SystemExit("no drafts in the source")
    from mfgr.api.store import Store, now
    from mfgr.model import Draft

    store = Store(dst / "mfgr.sqlite3")
    t0 = time.time()
    try:
        for i in range(a.n):
            old_id, data = rows[i % len(rows)]
            new_id = f"s{i + 1:05d}{old_id[:6]}"
            sd, dd = src / "drafts" / old_id, dst / "drafts" / new_id
            if sd.is_dir():
                shutil.copytree(sd, dd, symlinks=True)
            # Rewrite all text files in the copied tree
            src_str = str(sd)
            dd_str = str(dd)
            for fpath in dd.rglob("*"):
                if not fpath.is_file():
                    continue
                try:
                    content = fpath.read_text(encoding="utf-8")
                except (UnicodeDecodeError, OSError):
                    continue
                if src_str in content:
                    fpath.write_text(content.replace(src_str, dd_str), encoding="utf-8")
            text = data.replace(src_str, dd_str)
            d = Draft.model_validate_json(text)
            pn = f"PERF-S{i + 1:04d}"
            part = d.part.model_copy(update={"part_number": pn, "project": PROJECTS[i % len(PROJECTS)]})
            d = d.model_copy(update={"id": new_id, "part": part})
            conn = store._conn if hasattr(store, '_conn') else None
            if conn is not None:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    store.insert_draft(d)
                    store.audit(new_id, "seed", "drafted", None, None, {"copied_from": old_id})
                    conn.execute("COMMIT")
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
            else:
                store.insert_draft(d)
                store.audit(new_id, "seed", "drafted", None, None, {"copied_from": old_id})
            p = dd / "draft.json"
            if p.is_file():
                p.write_text(d.model_dump_json(indent=2), encoding="utf-8")
            if (i + 1) % 200 == 0:
                print(f"{i + 1}/{a.n}", flush=True)
    except Exception:
        shutil.rmtree(dst, ignore_errors=True)
        raise
    finally:
        store.close()
    print(json.dumps({"drafts": a.n, "from": len(rows), "seconds": round(time.time() - t0, 1), "at": now()}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
