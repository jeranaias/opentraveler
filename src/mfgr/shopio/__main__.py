"""CLI for shop setup and history import. See ``mfgr.shopio``."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from mfgr.model import Draft, ShopConfig

from . import load_shop_csv, rows_from_actuals, rows_from_edits, write_history, write_shop_json
from .shop_csv import ShopCsvError


def _drafts(data_dir: Path) -> dict:
    """Latest draft per (part number, revision) from the API's store (read-only)."""
    db_path = Path(data_dir) / "mfgr.sqlite3"
    if not db_path.is_file():
        return {}
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=ON")
        rows = conn.execute(
            "SELECT id, root_id, revision, part_number, data, created_at, updated_at, rowid FROM drafts"
        ).fetchall()
    finally:
        conn.close()
    ordered = sorted(
        rows,
        key=lambda r: (
            str(r["created_at"] or ""),
            str(r["updated_at"] or ""),
            int(r["revision"]),
            int(r["rowid"]),
            str(r["id"] or ""),
        ),
    )
    out: dict[tuple[str, str], Draft] = {}
    for row in ordered:
        raw_obj = json.loads(row["data"])
        d = Draft.model_validate(raw_obj)
        if d.part.part_number != row["part_number"]:
            raise ValueError(
                f"draft {row['id']!r} part_number {d.part.part_number!r} != row part_number {row['part_number']!r}"
            )
        raw_part_rev = (raw_obj.get("part") or {}).get("revision")
        if raw_part_rev is not None and d.part.revision != raw_part_rev:
            raise ValueError(
                f"draft {row['id']!r} revision {d.part.revision!r} != row revision {raw_part_rev!r}"
            )
        out[(d.part.part_number, d.part.revision)] = d  # sorted ascending: later rows win
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m mfgr.shopio")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("shop", help="work centers + materials CSV -> ShopConfig JSON")
    s.add_argument("--work-centers", required=True)
    s.add_argument("--materials", required=True)
    s.add_argument("--name", default="My shop")
    s.add_argument("--out", required=True)
    h = sub.add_parser("history", help="actuals CSV (+ review edits) -> history JSONL")
    h.add_argument("--actuals")
    h.add_argument("--data-dir", required=True, help="MFGR_DATA_DIR of the running install")
    h.add_argument("--shop", help="ShopConfig JSON (default: MFGR_SHOP_CONFIG or the demo shop)")
    h.add_argument("--edits", action="store_true", help="also write review edits (source=engineer_edit)")
    h.add_argument("--out", required=True)
    a = ap.parse_args(argv)

    if a.cmd == "shop":
        try:
            shop = load_shop_csv(a.work_centers, a.materials, a.name)
        except ShopCsvError as e:
            print(e, file=sys.stderr)
            return 2
        write_shop_json(shop, a.out)
        print(f"{len(shop.work_centers)} work centers, {len(shop.materials)} materials -> {a.out}")
        return 0

    if a.shop:
        shop = ShopConfig.model_validate_json(Path(a.shop).read_text(encoding="utf-8"))
    else:
        from mfgr.pipeline import load_shop

        shop = load_shop()
    drafts = _drafts(Path(a.data_dir))
    rows: list[dict] = []
    if a.actuals:
        imp = rows_from_actuals(a.actuals, drafts, shop)
        print(imp.summary())
        for s_ in imp.skipped:
            print("  skipped " + s_)
        rows += imp.rows
    if a.edits:
        for d in drafts.values():
            rows += rows_from_edits(d, shop)
    write_history(rows, a.out)
    print(f"{len(rows)} rows appended to {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
