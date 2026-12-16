"""CLI for shop setup and history import. See ``mfgr.shopio``."""

from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path
import sqlite3
import sys

from pydantic import ValidationError

from mfgr.model import Draft, ShopConfig
from mfgr.shopconf.store import ShopConfigError
from mfgr.shopconf.validate import problems

from . import load_shop_csv, rows_from_actuals, rows_from_edits, write_history, write_shop_json
from .shop_csv import ShopCsvError

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None  # type: ignore[assignment]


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


def _is_forbidden_out_path(out_path: Path, data_dir: Path) -> str | None:
    if out_path.is_dir():
        return f"--out points to a directory: {out_path}"
    resolved_out = out_path.resolve()
    forbidden = {
        (data_dir / "mfgr.sqlite3").resolve(): "live drafts/audit SQLite store",
        (data_dir / "shop.json").resolve(): "live shop configuration file",
    }
    for key, label in forbidden.items():
        if resolved_out == key:
            return f"--out cannot alias the {label} ({key})"
    if out_path.suffix.lower() in (".sqlite", ".sqlite3", ".db", ".lock") or out_path.name.endswith(".lock"):
        return f"--out cannot target a database or lock file: {out_path}"
    return None


def _check_history_lock_available(out_path: Path) -> str | None:
    lock_path = out_path.parent / f".{out_path.name}.lock"
    if not lock_path.exists():
        return None
    try:
        with lock_path.open("a+b") as fh:
            if fcntl is not None:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return f"history output {out_path} is currently locked by another writer ({lock_path})"
                finally:
                    try:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                    except OSError as exc:
                        print(f"warning: failed to release probe lock {lock_path}: {exc}", file=sys.stderr)
            elif msvcrt is not None:  # pragma: no cover - Windows fallback
                fh.seek(0)
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    return f"history output {out_path} is currently locked by another writer ({lock_path})"
                else:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError as exc:
        return f"cannot access history lock {lock_path}: {exc}"
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m mfgr.shopio")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("shop", help="work centers + materials CSV -> ShopConfig JSON")
    s.add_argument("--work-centers", required=True)
    s.add_argument("--materials", required=True)
    s.add_argument("--name", default="My shop")
    s.add_argument("--rules", default="", help="comma-separated enabled rule ids")
    s.add_argument("--out", required=True)
    h = sub.add_parser("history", help="actuals CSV (+ review edits) -> history JSONL")
    h.add_argument("--actuals")
    h.add_argument("--data-dir", required=True, help="MFGR_DATA_DIR of the running install")
    h.add_argument("--shop", help="ShopConfig JSON (default: MFGR_SHOP_CONFIG or the demo shop)")
    h.add_argument("--edits", action="store_true", help="also write review edits (source=engineer_edit)")
    h.add_argument("--out", required=True)
    a = ap.parse_args(argv)

    if a.cmd == "shop":
        rules = [r.strip() for r in a.rules.split(",") if r.strip()] if a.rules else None
        try:
            shop = load_shop_csv(a.work_centers, a.materials, a.name, rules=rules)
        except (ShopCsvError, OSError, TypeError, ValueError) as e:
            print(e, file=sys.stderr)
            return 2
        probs = problems(shop)
        if probs:
            for p in probs:
                row = f"{p['row']}: " if p.get("row") else ""
                print(f"{p['section']}: {row}{p['message']}", file=sys.stderr)
            return 2
        try:
            write_shop_json(shop, a.out)
        except (ShopCsvError, OSError) as e:
            print(e, file=sys.stderr)
            return 2
        print(f"{len(shop.work_centers)} work centers, {len(shop.materials)} materials -> {a.out}")
        return 0

    data_dir = Path(a.data_dir)
    db_path = data_dir / "mfgr.sqlite3"
    if not data_dir.is_dir() or not db_path.is_file() or not os.access(db_path, os.R_OK):
        print(f"error: data directory or drafts database not found/readable: {db_path}", file=sys.stderr)
        return 3
    if not a.actuals and not a.edits:
        print("error: specify --actuals and/or --edits", file=sys.stderr)
        return 2
    out_path = Path(a.out)
    alias_err = _is_forbidden_out_path(out_path, data_dir)
    if alias_err:
        print(f"error: {alias_err}", file=sys.stderr)
        return 2

    if a.shop:
        try:
            shop = ShopConfig.model_validate_json(Path(a.shop).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValidationError, ValueError) as e:
            print(f"error: failed to load shop config {a.shop}: {e}", file=sys.stderr)
            return 2
    else:
        from mfgr.pipeline import load_shop

        try:
            shop = load_shop()
        except (OSError, ShopConfigError, ValidationError, ValueError) as e:
            print(f"error: failed to load shop config: {e}", file=sys.stderr)
            return 2
    try:
        drafts = _drafts(data_dir)
    except (OSError, sqlite3.Error, ValidationError, ValueError) as e:
        print(f"error: failed to read drafts from {db_path}: {e}", file=sys.stderr)
        return 3

    rows: list[dict] = []
    actuals_empty = False
    if a.actuals:
        try:
            imp = rows_from_actuals(a.actuals, drafts, shop)
        except (OSError, UnicodeDecodeError, csv.Error, ShopCsvError, ValueError) as e:
            print(f"error: failed to import actuals {a.actuals}: {e}", file=sys.stderr)
            return 2
        print(imp.summary())
        for s_ in imp.skipped:
            print("  skipped " + s_, file=sys.stderr)
        if not imp.rows:
            actuals_empty = True
        rows += imp.rows
    if a.edits:
        for d in drafts.values():
            rows += rows_from_edits(d, shop)
    if actuals_empty:
        print("error: actuals import produced 0 valid rows; nothing written", file=sys.stderr)
        return 2
    lock_err = _check_history_lock_available(out_path)
    if lock_err:
        print(f"error: {lock_err}", file=sys.stderr)
        return 4
    try:
        write_history(rows, out_path)
    except (OSError, ValueError) as e:
        print(f"error: failed to write history to {out_path}: {e}", file=sys.stderr)
        return 2
    print(f"{len(rows)} rows appended to {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
