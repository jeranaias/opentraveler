"""Shop setup and history import: spreadsheets in, ShopConfig and calibration rows out.

    load_shop_csv(work_centers_csv, materials_csv) -> ShopConfig
    rows_from_actuals(src, drafts, shop, features=_features) -> HistoryImport (rows + skipped reasons)
    rows_from_edits(draft, shop)                   -> rows marked source=engineer_edit
    load_history(path, include_edits=False)        -> rows for mfgr.routing.calibration

Unit conventions:
    * All times are in minutes. Hours are accepted as ``actual_setup_hr`` / ``actual_run_hr``
      and converted with *60.
    * ``actual_run_total_min`` is a lot total that is divided by ``qty`` to obtain the
      per-unit run time; it requires ``qty > 0``.
    * Dimensions are in mm, rates in $/h, density in g/cm3.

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

import logging

from mfgr.model import ShopConfig
from mfgr.shopconf.store import ShopConfigError, ShopFile, load_shop, normalize, shop_file, shop_path, version
from mfgr.shopconf.validate import problems

from .history_csv import HistoryImport, load_history, rows_from_actuals, rows_from_edits
from .shop_csv import ShopCsvError, parse_materials, parse_work_centers
from .shop_csv import load_shop_csv as _load_shop_csv

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Path containment (REM-OT-1572)
# ---------------------------------------------------------------------------

def _validate_path(path: str | Path, root: str | Path) -> Path:
    """Resolve *path* against *root* and reject any path that escapes the root
    via ``..`` traversal, absolute paths, or symlink resolution.

    Returns the resolved :class:`Path` when it is contained within *root*.
    Raises :class:`ValueError` when the path escapes the root.
    """
    root_resolved = Path(root).resolve()
    resolved = Path(path).resolve()
    if not resolved.is_relative_to(root_resolved):
        raise ValueError(
            f"path {path!r} resolves to {resolved} which is outside the data root {root_resolved}"
        )
    return resolved

# ---------------------------------------------------------------------------
# History rotation (REM-OT-1571)
# ---------------------------------------------------------------------------

MAX_HISTORY_BYTES = 50 * 1024 * 1024  # 50 MiB cap before rotation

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
    """Parse shop CSVs and gate the resulting ShopConfig through ``problems()``.

    This is the sole validated entry point for loading shop configuration from
    CSV files.  It runs the full ``problems()`` validation gate and raises
    :class:`ShopCsvError` on any semantic issue.
    """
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
    """Lock-protected, fsynced JSONL writer for calibration history rows.

    When the file exceeds ``MAX_HISTORY_BYTES`` the oldest lines are trimmed
    (rotated) to make room.  The return value is always the target path; callers
    can inspect ``p.stat().st_size`` or log a warning when truncation occurred.
    """
    p = Path(path)
    payload = "".join(json.dumps(r, allow_nan=False) + "\n" for r in rows)
    data = payload.encode("utf-8")
    truncated = False
    with _exclusive_file_lock(p):
        if append:
            needs_nl = False
            existing_size = 0
            if data and p.is_file() and p.stat().st_size > 0:
                existing_size = p.stat().st_size
                with p.open("rb") as rfh:
                    rfh.seek(-1, os.SEEK_END)
                    needs_nl = rfh.read(1) != b"\n"
            # Rotation: if existing + new would exceed the cap, trim oldest lines
            if existing_size + len(data) > MAX_HISTORY_BYTES and p.is_file():
                truncated = True
                lines = p.read_text(encoding="utf-8").splitlines(keepends=True)
                # Keep only the newest lines that fit within the cap minus new data
                budget = MAX_HISTORY_BYTES - len(data)
                kept: list[str] = []
                kept_size = 0
                for line in reversed(lines):
                    lb = len(line.encode("utf-8"))
                    if kept_size + lb > budget:
                        break
                    kept.append(line)
                    kept_size += lb
                kept.reverse()
                if kept and not kept[-1].endswith("\n"):
                    kept[-1] += "\n"
                data = "".join(kept).encode("utf-8") + data
            elif needs_nl:
                data = b"\n" + data
            with p.open("wb" if truncated else "ab") as fh:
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
    if truncated:
        log.warning("history file %s was rotated (truncated) to stay under %d bytes", p, MAX_HISTORY_BYTES)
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
    "problems",
    "rows_from_actuals",
    "rows_from_edits",
    "save_shop_config",
    "shop_file",
    "version",
    "write_history",
    "write_shop_json",
]

# ---------------------------------------------------------------------------
# Low-level parse helpers (REM-OT-1574): kept importable for advanced use but
# NOT in __all__.  Callers should use load_shop_csv() which gates through
# problems() validation.
# ---------------------------------------------------------------------------

_orig_parse_materials = parse_materials
_orig_parse_work_centers = parse_work_centers

def parse_materials(*args, **kwargs):
    """Low-level, unvalidated parser for a materials CSV.

    .. warning::
        This is a low-level helper that does **not** run validation.
        Use :func:`load_shop_csv` as the validated entry point instead.
    """
    return _orig_parse_materials(*args, **kwargs)

parse_materials.__doc__ = (
    "Low-level, unvalidated parser for a materials CSV. "
    "Use load_shop_csv as the validated entry point instead."
)

def parse_work_centers(*args, **kwargs):
    """Low-level, unvalidated parser for a work-centers CSV.

    .. warning::
        This is a low-level helper that does **not** run validation.
        Use :func:`load_shop_csv` as the validated entry point instead.
    """
    return _orig_parse_work_centers(*args, **kwargs)

parse_work_centers.__doc__ = (
    "Low-level, unvalidated parser for a work-centers CSV. "
    "Use load_shop_csv as the validated entry point instead."
)
