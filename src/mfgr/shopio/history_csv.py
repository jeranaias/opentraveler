"""Job history in, calibration rows out.

actuals.csv: one row per executed operation, exported from your ERP's job /
labor-ticket report (header names are case-insensitive):

    part_number,revision,op_seq,work_center_id,actual_setup_min,actual_run_min,qty,date

  * ``actual_run_min`` is the operation's duration per part (spindle or labor,
    whichever is longer: what the routing's run time stands for). If you only have the total run time for the
    lot, give ``actual_run_total_min`` and ``qty`` instead; it is divided.
  * hours are accepted as ``actual_setup_hr`` / ``actual_run_hr`` (converted).
  * ``date`` (YYYY-MM-DD) is optional; rows are time-ordered when present.

Each actual is joined to the draft of the same part number and revision (the
geometry is already analysed and stored with the draft, so no STEP file is
re-read). The operation's feature vector comes from
``mfgr.routing.draft.operation_features`` at the same op seq, and the join is
refused (with a reason) when the work center differs: a row is never
attached to the wrong operation. The result is the history row format of
``mfgr.routing.calibration`` and goes into a JSONL file that
``MFGR_HISTORY_FILE`` points at.

Engineer edits are NOT actuals. ``rows_from_edits`` turns review edits of
setup/run times into rows marked ``source: engineer_edit``; they are only used
when the shop opts in (``include_edits=True`` in ``load_history``), because an
estimate corrected by an estimate is not evidence of what the floor did.
"""

from __future__ import annotations

import contextlib
import csv
import json
import logging
import math
import os
from pathlib import Path
import re
import tempfile
import threading
from dataclasses import dataclass, field
from typing import Callable

from mfgr.model import Draft, ShopConfig

from .shop_csv import ShopCsvError, _rows, _rows_with_lines

log = logging.getLogger(__name__)
_ORIG_SHOP_ROWS = _rows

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
_UMASK_LOCK = threading.Lock()

FeatureFn = Callable[[Draft, ShopConfig], dict[int, dict]]
_EDIT = re.compile(r"^routing\.operations\[(\d+)\]\.(setup_min|run_min_per_part|machine_min_per_part)$")
_INVALID_EDIT = object()


def _published_mode() -> int:
    with _UMASK_LOCK:
        cur = os.umask(0o022)
        os.umask(cur)
    return 0o644 & ~cur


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


def _features(d: Draft, shop: ShopConfig) -> dict[int, dict]:
    from mfgr.routing.draft import operation_features

    return operation_features(d.part, d.geometry, shop)


@dataclass
class HistoryImport:
    rows: list[dict] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # line -> reason

    def summary(self) -> str:
        wcs: dict[str, int] = {}
        for r in self.rows:
            wcs[r["work_center_id"]] = wcs.get(r["work_center_id"], 0) + 1
        per = ", ".join(f"{k}: {v}" for k, v in sorted(wcs.items()))
        return f"{len(self.rows)} rows imported ({per or 'none'}); {len(self.skipped)} skipped"


def _f(row: dict, key: str) -> float | None:
    v = (row.get(key) or "").replace(",", "")
    if not v:
        return None
    try:
        x = float(v)
    except ValueError:
        return None
    return x if math.isfinite(x) else None


def _iter_actual_rows(src) -> list[tuple[dict[str, str], int]]:
    if _rows is _ORIG_SHOP_ROWS:
        return _rows_with_lines(src)
    return [(row, idx) for idx, row in enumerate(_rows(src), start=2)]


def _parse_seq(raw: str) -> int | None:
    s = (raw or "").strip()
    if not s:
        return None
    try:
        val = float(s)
    except ValueError:
        return None
    if not math.isfinite(val) or not val.is_integer() or val < 0:
        return None
    return int(val)


def _is_finite_num(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def rows_from_actuals(src, drafts: dict[tuple[str, str], Draft], shop: ShopConfig,
                      features: FeatureFn = _features) -> HistoryImport:
    """``drafts``: (part_number, revision) -> Draft, e.g. the released drafts in the store."""
    out = HistoryImport()
    cache: dict[tuple[str, str], dict[int, dict]] = {}
    failed_reasons: dict[tuple[str, str], str] = {}
    try:
        row_items = _iter_actual_rows(src)
    except (ShopCsvError, csv.Error) as exc:
        probs = exc.problems if isinstance(exc, ShopCsvError) else [f"line 1: {exc}"]
        out.skipped.extend(probs)
        return out
    for row, i in row_items:
        pn, rev = row.get("part_number", ""), row.get("revision", "") or "A"
        seq = _parse_seq(row.get("op_seq", ""))
        if seq is None:
            out.skipped.append(f"line {i}: op_seq {row.get('op_seq')!r} is not a valid operation number")
            continue
        wc = (row.get("work_center_id") or "").strip()
        if not wc:
            out.skipped.append(f"line {i}: work_center_id is required")
            continue
        setup = _f(row, "actual_setup_min")
        if setup is None and _f(row, "actual_setup_hr") is not None:
            setup = _f(row, "actual_setup_hr") * 60.0  # type: ignore[operator]
        run = _f(row, "actual_run_min")
        if run is None and _f(row, "actual_run_hr") is not None:
            run = _f(row, "actual_run_hr") * 60.0  # type: ignore[operator]
        qty = _f(row, "qty")
        if run is None and _f(row, "actual_run_total_min") is not None:
            if not qty or qty <= 0:
                out.skipped.append(f"line {i}: actual_run_total_min needs qty > 0")
                continue
            run = _f(row, "actual_run_total_min") / qty  # type: ignore[operator]
        if setup is None or run is None:
            out.skipped.append(f"line {i}: needs actual setup and run times")
            continue
        if not math.isfinite(setup) or not math.isfinite(run):
            out.skipped.append(f"line {i}: setup {setup} / run {run} is not finite")
            continue
        if setup < 0 or run <= 0:
            out.skipped.append(f"line {i}: setup {setup} / run {run} not plausible")
            continue
        d = drafts.get((pn, rev))
        if d is None:
            out.skipped.append(f"line {i}: no draft for {pn} rev {rev}; upload its STEP file first")
            continue
        key = (pn, rev)
        if key in failed_reasons:
            out.skipped.append(f"line {i}: features for {pn} rev {rev} failed: {failed_reasons[key]}")
            continue
        if key not in cache:
            try:
                cache[key] = features(d, shop)
            except Exception as e:  # noqa: BLE001 - reported per line
                failed_reasons[key] = str(e)
                out.skipped.append(f"line {i}: features for {pn} rev {rev} failed: {e}")
                continue
        feats = cache[key].get(seq)
        if feats is None:
            out.skipped.append(f"line {i}: {pn} rev {rev} has no drafted op {seq}")
            continue
        drafted_wc = (feats.get("work_center_id") or "").strip()
        if not drafted_wc:
            out.skipped.append(f"line {i}: drafted op {seq} for {pn} rev {rev} has no work_center_id")
            continue
        if drafted_wc.casefold() != wc.casefold():
            out.skipped.append(f"line {i}: op {seq} was drafted at {drafted_wc}, actual is at {wc}; "
                               "not joined (re-number the actual or map the work center)")
            continue
        f = {k: v for k, v in feats.items() if k != "work_center_id"}
        if qty and math.isfinite(qty):
            f["quantity"] = qty
        out.rows.append({"part_number": pn, "revision": rev, "work_center_id": drafted_wc,
                         "date": row.get("date") or None, "features": f, "actual_setup_min": round(setup, 3),
                         "actual_run_min": round(run, 4), "source": "actual"})
    out.rows.sort(key=lambda r: r["date"] or "")
    return out


def rows_from_edits(d: Draft, shop: ShopConfig, features: FeatureFn = _features) -> list[dict]:
    """Review edits of setup/run times as history rows (source = engineer_edit). The last
    edit of each op wins; an op needs plausible finite times (setup >= 0, run > 0) to make a row."""
    last: dict[int, dict[str, object]] = {}
    for e in d.edits:
        m = _EDIT.match(str(e.get("field", "")))
        if not m:
            continue
        seq = int(m.group(1))
        fld = m.group(2)
        val = e.get("new")
        if _is_finite_num(val):
            last.setdefault(seq, {})[fld] = float(val)
        else:
            log.warning("ignoring non-finite or non-numeric engineer edit on %s rev %s op %d %s: %r",
                        d.part.part_number, d.part.revision, seq, fld, val)
            last.setdefault(seq, {})[fld] = _INVALID_EDIT
    if not last:
        return []
    feats = features(d, shop)
    ops = {o.seq: o for o in d.routing.operations}
    rows = []
    for seq, ch in sorted(last.items()):
        if any(v is _INVALID_EDIT for v in ch.values()):
            continue
        op, f = ops.get(seq), feats.get(seq)
        if op is None or f is None or f.get("work_center_id") != op.work_center_id:
            continue
        setup_val = ch.get("setup_min", op.setup_min)
        labor_run = ch.get("run_min_per_part", op.run_min_per_part)
        mach_run = ch.get("machine_min_per_part", op.machine_min_per_part)
        if not (_is_finite_num(setup_val) and _is_finite_num(labor_run) and _is_finite_num(mach_run)):
            log.warning("skipping non-finite engineer edit row for %s rev %s op %d",
                        d.part.part_number, d.part.revision, seq)
            continue
        setup_f = float(setup_val)  # type: ignore[arg-type]
        labor_f = float(labor_run)  # type: ignore[arg-type]
        mach_f = float(mach_run)  # type: ignore[arg-type]
        run_f = max(labor_f, mach_f)
        if setup_f < 0 or labor_f < 0 or mach_f < 0 or run_f <= 0:
            log.warning("skipping implausible engineer edit row for %s rev %s op %d (setup=%r, run=%r)",
                        d.part.part_number, d.part.revision, seq, setup_f, run_f)
            continue
        rows.append({"part_number": d.part.part_number, "revision": d.part.revision,
                     "work_center_id": op.work_center_id, "date": None,
                     "features": {k: v for k, v in f.items() if k != "work_center_id"},
                     "actual_setup_min": setup_f,
                     # calibration's run target is the op's duration per part: max(labor, machine)
                     "actual_run_min": run_f,
                     "source": "engineer_edit"})
    return rows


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


def _fsync_parent(path: Path) -> None:
    try:
        dir_fd = os.open(path.parent, os.O_RDONLY)
    except OSError as exc:
        log.debug("parent directory open for fsync skipped for %s: %s", path.parent, exc)
        return
    try:
        os.fsync(dir_fd)
    except OSError as exc:
        log.debug("parent directory fsync skipped for %s: %s", path.parent, exc)
    finally:
        os.close(dir_fd)


def write_history(rows: list[dict], path: str | Path, append: bool = True) -> Path:
    p = Path(path)
    payload = "".join(json.dumps(r, allow_nan=False) + "\n" for r in rows)
    data = payload.encode("utf-8")
    p.parent.mkdir(parents=True, exist_ok=True)
    with _exclusive_file_lock(p):
        if append:
            existed = p.is_file()
            existing_size = p.stat().st_size if existed else 0
            if data and existed and existing_size > 0:
                with p.open("rb") as rfh:
                    rfh.seek(-1, os.SEEK_END)
                    if rfh.read(1) != b"\n":
                        data = b"\n" + data
            if not data and existed:
                return p
            with p.open("ab") as fh:
                try:
                    _write_all(fh, data, p)
                except BaseException:
                    try:
                        fh.flush()
                        os.ftruncate(fh.fileno(), existing_size)
                        os.fsync(fh.fileno())
                    except OSError as exc:
                        log.warning("failed to roll back partial append to %s: %s", p, exc)
                    raise
            if not existed:
                try:
                    os.chmod(p, _published_mode())
                except OSError as exc:
                    log.debug("chmod skipped for %s: %s", p, exc)
                _fsync_parent(p)
        else:
            mode = _published_mode()
            fd, tmp = tempfile.mkstemp(prefix=f".{p.name}.", suffix=".tmp", dir=p.parent)
            try:
                with os.fdopen(fd, "wb") as fh:
                    _write_all(fh, data, p)
                os.chmod(tmp, mode)
                os.replace(tmp, p)
                _fsync_parent(p)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
    return p


def load_history(path: str | Path, include_edits: bool = False) -> list[dict]:
    p = Path(path)
    if not p.is_file():
        return []
    allowed = ("actual", "engineer_edit") if include_edits else ("actual",)
    rows: list[dict] = []
    with p.open("r", encoding="utf-8", errors="replace") as fh:
        for lineno, raw_line in enumerate(fh, start=1):
            line = raw_line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError as exc:
                log.warning("skipping corrupt history line %d in %s: %s", lineno, p, exc)
                continue
            if not isinstance(r, dict):
                log.warning("skipping non-object history line %d in %s", lineno, p)
                continue
            src = r.get("source")
            if src not in allowed:
                if src != "engineer_edit":
                    log.warning("skipping history line %d in %s with unsupported source %r", lineno, p, src)
                continue
            rows.append(r)
    return rows
