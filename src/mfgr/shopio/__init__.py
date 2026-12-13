"""Shop setup and history import: spreadsheets in, ShopConfig and calibration rows out.

    load_shop_csv(work_centers_csv, materials_csv) -> ShopConfig
    rows_from_actuals(actuals_csv, drafts, shop)   -> HistoryImport (rows + skipped reasons)
    rows_from_edits(draft, shop)                   -> rows marked source=engineer_edit
    load_history(path, include_edits=False)        -> rows for mfgr.routing.calibration

CLI:
    python -m mfgr.shopio shop --work-centers wc.csv --materials mat.csv --out shop.json
    python -m mfgr.shopio history --actuals actuals.csv --data-dir /data --out history.jsonl
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import threading
from pathlib import Path

from mfgr.model import ShopConfig
from mfgr.shopconf.store import ShopConfigError, ShopFile, load_shop, normalize, shop_file, shop_path, version
from mfgr.shopconf.validate import problems

from .history_csv import HistoryImport, load_history, rows_from_actuals, rows_from_edits
from .shop_csv import ShopCsvError, parse_materials, parse_work_centers
from .shop_csv import load_shop_csv as _load_shop_csv

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None  # type: ignore[assignment]

_HISTORY_LOCKS: dict[str, threading.RLock] = {}
_HISTORY_LOCKS_GUARD = threading.Lock()


def _history_lock(path: Path) -> threading.RLock:
    key = str(path.resolve())
    with _HISTORY_LOCKS_GUARD:
        lock = _HISTORY_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _HISTORY_LOCKS[key] = lock
        return lock


@contextlib.contextmanager
def _exclusive_file_lock(path: Path):
    lock_path = path.parent / f".{path.name}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with _history_lock(path):
        with lock_path.open("a+b") as lock_fh:
            if fcntl is not None:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            elif msvcrt is not None:  # pragma: no cover - Windows fallback
                lock_fh.seek(0)
                msvcrt.locking(lock_fh.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
                elif msvcrt is not None:  # pragma: no cover - Windows fallback
                    lock_fh.seek(0)
                    msvcrt.locking(lock_fh.fileno(), msvcrt.LK_UNLCK, 1)


def _fmt_problem(p: dict) -> str:
    row = f"{p['row']}: " if p.get("row") else ""
    return f"{p['section']}: {row}{p['message']}"


def load_shop_csv(work_centers, materials, name: str = "My shop", rules: list[str] | None = None) -> ShopConfig:
    """Parse shop CSVs and gate the resulting ShopConfig through ``problems()``."""
    shop = _load_shop_csv(work_centers, materials, name=name, rules=rules)
    probs = problems(shop)
    if probs:
        raise ShopCsvError([_fmt_problem(p) for p in probs])
    return shop


def write_shop_json(shop: ShopConfig, path: str | Path) -> Path:
    """Validate ``shop`` via ``problems()`` and persist atomically through ``ShopFile``."""
    probs = problems(shop)
    if probs:
        raise ShopCsvError([_fmt_problem(p) for p in probs])
    p = Path(path)
    shop_file(p).write(shop)
    return p


def save_shop_config(shop: ShopConfig, path: str | Path | None = None) -> ShopConfig:
    """Normalize, validate with ``problems()``, and atomically save ``shop`` to the shop store."""
    target = Path(path) if path is not None else shop_path()
    if target is None:
        raise ShopConfigError("no shop config path supplied and MFGR_SHOP_CONFIG/MFGR_DATA_DIR is unset")
    normalized = normalize(shop)
    probs = problems(normalized)
    if probs:
        raise ShopCsvError([_fmt_problem(p) for p in probs])
    shop_file(target).write(normalized)
    return normalized


def _write_all(fh, data: bytes, path: Path) -> None:
    mv = memoryview(data)
    written = 0
    while written < len(mv):
        n = fh.write(mv[written:])
        if n is None or n <= 0:
            raise OSError(f"short write to {path}")
        written += n
    fh.flush()
    os.fsync(fh.fileno())


def write_history(rows: list[dict], path: str | Path, append: bool = True) -> Path:
    """Lock-protected, fsynced JSONL writer for calibration history rows."""
    p = Path(path)
    payload = "".join(json.dumps(r, allow_nan=False) + "\n" for r in rows)
    data = payload.encode("utf-8")
    with _exclusive_file_lock(p):
        if append:
            needs_nl = False
            if data and p.is_file() and p.stat().st_size > 0:
                with p.open("rb") as rfh:
                    rfh.seek(-1, os.SEEK_END)
                    needs_nl = rfh.read(1) != b"\n"
            with p.open("ab") as fh:
                if needs_nl:
                    data = b"\n" + data
                _write_all(fh, data, p)
        else:
            fd, tmp = tempfile.mkstemp(prefix=f".{p.name}.", suffix=".tmp", dir=p.parent)
            try:
                with os.fdopen(fd, "wb") as fh:
                    _write_all(fh, data, p)
                os.replace(tmp, p)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
    return p


__all__ = [
    "HistoryImport",
    "ShopConfigError",
    "ShopCsvError",
    "ShopFile",
    "load_history",
    "load_shop",
    "load_shop_csv",
    "normalize",
    "parse_materials",
    "parse_work_centers",
    "problems",
    "rows_from_actuals",
    "rows_from_edits",
    "save_shop_config",
    "shop_file",
    "version",
    "write_history",
    "write_shop_json",
]
