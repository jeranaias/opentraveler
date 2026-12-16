"""Regression tests for src/mfgr/carbon/queue.py (REM-OT-0565, REM-OT-0566, REM-OT-0567)."""

from __future__ import annotations

import sqlite3
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.carbon.mapping import CarbonMapping  # noqa: E402
from mfgr.carbon.queue import QueueError, ReleaseQueue, release_via_queue  # noqa: E402
from testbench.carbon_mock.app import MockConfig  # noqa: E402
from testbench.carbon_mock.fixtures import draft, shop, signed  # noqa: E402
from testbench.carbon_mock.harness import fast_backend  # noqa: E402
from testbench.carbon_mock.server import serve  # noqa: E402


def test_enqueue_rejects_mismatched_payload_or_approval_hash(tmp_path):
    """REM-OT-0566: active release with the same draft_id rejects differing payload or approval hash."""
    q = ReleaseQueue(str(tmp_path / "q.sqlite"))
    s = shop()
    d1 = draft("Q-100", draft_id="d-same")
    rid = q.enqueue(d1, s)
    assert q.enqueue(d1, s) == rid  # identical draft reuses active row

    # Mutated operation payload with same draft.id
    ops = list(d1.routing.operations)
    ops[0] = ops[0].model_copy(update={"setup_min": ops[0].setup_min + 5.0})
    d_mod = signed(d1.model_copy(update={"routing": d1.routing.model_copy(update={"operations": ops})}))
    with pytest.raises(QueueError, match="different payload or approval hash"):
        q.enqueue(d_mod, s)

    # Same content but altered approval hash
    d_diff_hash = d1.model_copy(update={"approval_sha256": "f" * 64})
    with pytest.raises(QueueError, match="different payload or approval hash"):
        q.enqueue(d_diff_hash, s)


def test_record_step_and_heartbeat_honor_caller_lease_s(tmp_path):
    """REM-OT-0565: claim(lease_s=...) persists lease_s so record_step/heartbeat do not reset to self.lease_s."""
    db_path = tmp_path / "q.sqlite"
    q = ReleaseQueue(str(db_path), lease_s=900.0)
    d = draft("Q-LEASE")
    rid = q.enqueue(d, shop())
    q.claim(rid, "w-1", lease_s=0.4)
    q.heartbeat(rid, "w-1", current_step="ensure_shop")
    with sqlite3.connect(db_path) as conn:
        exp_hb = conn.execute("SELECT lease_expires FROM releases WHERE id=?", (rid,)).fetchone()[0]
    assert exp_hb - time.time() < 5.0

    q.record_step(rid, "w-1", 0, "ensure_shop", {"wc_saw": "wc_1"})
    with sqlite3.connect(db_path) as conn:
        exp_step = conn.execute("SELECT lease_expires FROM releases WHERE id=?", (rid,)).fetchone()[0]
    assert exp_step - time.time() < 5.0


def test_shared_backend_mapping_not_mutated_across_shops_in_queue(tmp_path):
    """REM-OT-0567: queue execution does not mutate backend.mapping across different shop configs."""
    with serve(MockConfig(window_s=1.0)) as srv:
        q = ReleaseQueue(str(tmp_path / "q.sqlite"))
        base_map = CarbonMapping(create_missing=True)
        d1 = draft("Q-SHP-1")
        d2 = draft("Q-SHP-2")
        s1 = shop()
        s1 = s1.model_copy(update={
            "materials": [s1.materials[0].model_copy(update={"carbon_item": "MAT-SHOP-1"})]
        })
        s2 = shop()  # has NO carbon_item on AL6061

        with fast_backend(srv, mapping=base_map) as be:
            assert be.mapping.materials == {}
            srv.state.seed_material(srv.company, "MAT-SHOP-1", uom="EA")
            r1 = release_via_queue(q, be, d1, s1)
            assert r1.ok, (r1.error, r1.readback_diff)
            assert be.mapping.materials == {}  # shared backend.mapping stayed clean

            r2 = release_via_queue(q, be, d2, s2)
            assert r2.ok, (r2.error, r2.readback_diff)
            assert be.mapping.materials == {}
            rb2 = be.read_back(r2.carbon_item_id)
            assert rb2["materials"] == []  # Shop 1's MAT-SHOP-1 did not leak into Shop 2
