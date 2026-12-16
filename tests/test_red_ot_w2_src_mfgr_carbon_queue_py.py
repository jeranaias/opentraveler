"""Regression tests for src/mfgr/carbon/queue.py (Wave 2: REM-OT-0568..REM-OT-0571)."""

from __future__ import annotations

import sqlite3
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.carbon.queue import CARBON_CHAR_DP, ReleaseQueue, diff_readback  # noqa: E402
from testbench.carbon_mock.fixtures import draft, shop  # noqa: E402


def _wc_map(d):
    m = {o.work_center_id: o.work_center_id for o in d.routing.operations}
    m.update({f"process:{o.process_id}": o.process_id for o in d.routing.operations})
    return m


def test_close_releases_all_worker_thread_connections(tmp_path):
    """REM-OT-0571: Connections opened across multiple worker threads are tracked and closed on close()."""
    q = ReleaseQueue(str(tmp_path / "q.sqlite"))
    s = shop()
    d = draft("Q-THREAD")
    q.enqueue(d, s)

    opened = []

    def worker():
        with q._conn() as c:
            opened.append(c)
            c.execute("SELECT COUNT(*) FROM releases").fetchone()

    threads = [threading.Thread(target=worker) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert len(opened) == 3
    q.close()
    assert q._conns == []
    for conn in opened:
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")


def test_corrupt_result_json_does_not_abort_status_or_list(tmp_path):
    """REM-OT-0569: A corrupt or schema-drifted result_json leaves ReleaseStatus readable in list()."""
    q = ReleaseQueue(str(tmp_path / "q.sqlite"))
    s = shop()
    d1 = draft("Q-BADJSON-1")
    d2 = draft("Q-BADJSON-2")
    r1 = q.enqueue(d1, s)
    r2 = q.enqueue(d2, s)
    with q._tx() as c:
        c.execute("UPDATE releases SET state='done', result_json='{broken json' WHERE id=?", (r1,))
        c.execute("UPDATE releases SET state='done', result_json='{\"draft_id\": 123}' WHERE id=?", (r2,))

    st1 = q.status(r1)
    assert st1.result is None and st1.error and "unreadable" in st1.error
    statuses = q.list()
    assert len(statuses) == 2
    assert all(st.result is None for st in statuses)
    q.close()


def test_diff_readback_handles_malformed_carbon_payloads_without_raising():
    """REM-OT-0568: Malformed seq/times/chars/sampling in ERP readback produce diff entries, not exceptions."""
    d = draft("Q-MALFORMED", n_ops=1, n_chars=1)
    char = d.inspection.characteristics[0]
    from mfgr.carbon.floor import char_labels

    label = char_labels(d).get(char.id, char.id)
    bad_rb = {
        "make_method_id": "mm-1",
        "inspection_plan_id": "ip-1",
        "operations": [
            "not-a-dict",
            {"seq": "bad-seq", "setup_min": "NaN"},
            {"seq": d.routing.operations[0].seq, "setup_min": "not-a-number", "run_min_per_part": True},
        ],
        "characteristics": [
            123,
            {"no_id": True},
            {"id": label, "nominal": "bad", "plus": None, "minus": "nan", "sampling": "not-a-dict"},
        ],
    }
    diffs = diff_readback(d, bad_rb, _wc_map(d))
    assert any("malformed operation" in x for x in diffs)
    assert any("setup_min" in x for x in diffs)
    assert any("malformed characteristic" in x for x in diffs)
    assert any("not a mapping" in x for x in diffs)


def test_diff_readback_rounds_characteristic_tolerances_symmetrically():
    """REM-OT-0570: Both sides of characteristic nominal/plus/minus are rounded to CARBON_CHAR_DP."""
    d = draft("Q-CHAR-DP", n_ops=1, n_chars=1)
    c0 = d.inspection.characteristics[0].model_copy(
        update={"nominal": 10.0000004, "plus": 0.0500004, "minus": 0.0500004}
    )
    d = d.model_copy(update={"inspection": d.inspection.model_copy(update={"characteristics": [c0]})})
    op = d.routing.operations[0]
    from mfgr.carbon.floor import char_labels, feature_description, feature_type
    from mfgr.carbon.http_backend import sampling_to_carbon

    label = char_labels(d).get(c0.id, c0.id)
    rb = {
        "make_method_id": "mm-1",
        "inspection_plan_id": "ip-1",
        "operations": [
            {
                "seq": op.seq,
                "work_center_id": op.work_center_id,
                "process_id": op.process_id,
                "description": op.description,
                "setup_min": op.setup_min,
                "run_min_per_part": op.run_min_per_part,
                "machine_min_per_part": op.machine_min_per_part,
            }
        ],
        "characteristics": [
            {
                "id": label,
                "description": feature_description(c0),
                "type": feature_type(c0),
                "unit": c0.unit,
                "nominal": round(10.0, CARBON_CHAR_DP),
                "plus": round(0.05, CARBON_CHAR_DP),
                "minus": round(0.05, CARBON_CHAR_DP),
                "sampling": sampling_to_carbon(c0.sampling),
            }
        ],
    }
    assert diff_readback(d, rb, _wc_map(d)) == []
