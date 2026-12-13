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

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from mfgr.model import Draft, ShopConfig

from .shop_csv import _rows

FeatureFn = Callable[[Draft, ShopConfig], dict[int, dict]]
_EDIT = re.compile(r"^routing\.operations\[(\d+)\]\.(setup_min|run_min_per_part|machine_min_per_part)$")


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


def rows_from_actuals(src, drafts: dict[tuple[str, str], Draft], shop: ShopConfig,
                      features: FeatureFn = _features) -> HistoryImport:
    """``drafts``: (part_number, revision) -> Draft, e.g. the released drafts in the store."""
    out = HistoryImport()
    cache: dict[tuple[str, str], dict[int, dict]] = {}
    for i, row in enumerate(_rows(src), start=2):
        pn, rev = row.get("part_number", ""), row.get("revision", "") or "A"
        try:
            seq = int(float(row.get("op_seq", "")))
        except ValueError:
            out.skipped.append(f"line {i}: op_seq {row.get('op_seq')!r} is not a number")
            continue
        wc = row.get("work_center_id", "")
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
        if key not in cache:
            try:
                cache[key] = features(d, shop)
            except Exception as e:  # noqa: BLE001 - reported per line
                cache[key] = {}
                out.skipped.append(f"line {i}: features for {pn} rev {rev} failed: {e}")
                continue
        feats = cache[key].get(seq)
        if feats is None:
            out.skipped.append(f"line {i}: {pn} rev {rev} has no drafted op {seq}")
            continue
        if wc and feats.get("work_center_id") != wc:
            out.skipped.append(f"line {i}: op {seq} was drafted at {feats.get('work_center_id')}, actual is at {wc}; "
                               "not joined (re-number the actual or map the work center)")
            continue
        f = {k: v for k, v in feats.items() if k != "work_center_id"}
        if qty and math.isfinite(qty):
            f["quantity"] = qty
        out.rows.append({"part_number": pn, "revision": rev, "work_center_id": feats["work_center_id"],
                         "date": row.get("date") or None, "features": f, "actual_setup_min": round(setup, 3),
                         "actual_run_min": round(run, 4), "source": "actual"})
    out.rows.sort(key=lambda r: r["date"] or "")
    return out


def rows_from_edits(d: Draft, shop: ShopConfig, features: FeatureFn = _features) -> list[dict]:
    """Review edits of setup/run times as history rows (source = engineer_edit). The last
    edit of each op wins; an op needs both times (edited or as drafted) to make a row."""
    last: dict[int, dict[str, float]] = {}
    for e in d.edits:
        m = _EDIT.match(str(e.get("field", "")))
        if m and isinstance(e.get("new"), (int, float)):
            last.setdefault(int(m.group(1)), {})[m.group(2)] = float(e["new"])
    if not last:
        return []
    feats = features(d, shop)
    ops = {o.seq: o for o in d.routing.operations}
    rows = []
    for seq, ch in sorted(last.items()):
        op, f = ops.get(seq), feats.get(seq)
        if op is None or f is None or f.get("work_center_id") != op.work_center_id:
            continue
        rows.append({"part_number": d.part.part_number, "revision": d.part.revision,
                     "work_center_id": op.work_center_id, "date": None,
                     "features": {k: v for k, v in f.items() if k != "work_center_id"},
                     "actual_setup_min": ch.get("setup_min", op.setup_min),
                     # calibration's run target is the op's duration per part: max(labor, machine)
                     "actual_run_min": max(ch.get("run_min_per_part", op.run_min_per_part),
                                           ch.get("machine_min_per_part", op.machine_min_per_part)),
                     "source": "engineer_edit"})
    return rows


def write_history(rows: list[dict], path: str | Path, append: bool = True) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a" if append else "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")
    return p


def load_history(path: str | Path, include_edits: bool = False) -> list[dict]:
    p = Path(path)
    if not p.is_file():
        return []
    rows = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        r = json.loads(line)
        if r.get("source") == "engineer_edit" and not include_edits:
            continue
        rows.append(r)
    return rows
