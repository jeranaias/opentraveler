"""Regression tests for src/mfgr/carbon/release.py (REM-OT-0573, REM-OT-0574, REM-OT-0575, REM-OT-0576)."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.carbon.mapping import CarbonMapping  # noqa: E402
from mfgr.carbon.release import diff, release  # noqa: E402
from testbench.carbon_mock.app import MockConfig  # noqa: E402
from testbench.carbon_mock.fixtures import draft, shop, signed  # noqa: E402
from testbench.carbon_mock.harness import fast_backend  # noqa: E402
from testbench.carbon_mock.server import serve  # noqa: E402


def test_three_decimal_times_re_release_cleanly_with_approval_intact():
    """REM-OT-0574: 3-dp operation times match 2-dp read-back while keeping signed approval record intact."""
    d = draft("REL-PREC")
    ops = [o.model_copy(update={"setup_min": 12.345, "run_min_per_part": 1.234, "machine_min_per_part": 9.056})
           for o in d.routing.operations]
    d3 = signed(d.model_copy(update={"routing": d.routing.model_copy(update={"operations": ops})}))

    with serve(MockConfig(window_s=1.0)) as srv:
        with fast_backend(srv) as be:
            r1 = release(d3, be, shop())
            assert r1.ok, (r1.error, r1.readback_diff)
            r2 = release(d3, be, shop())
            assert r2.ok and r2.calls == 4  # ensure_shop, upsert_part, attach_documents, check_current
            rb = be.read_back(r1.carbon_item_id)
            wc_map = be.ensure_shop(shop())
            assert diff(d3, rb, wc_map, shop(), r1.documents, be.mapping) == []


def test_pre_activate_recheck_avoids_duplicate_or_clobber():
    """REM-OT-0576: out-of-band activation before activate() skips activate when matching, aborts on mismatch."""
    d = draft("REL-OOB", n_ops=1, n_chars=0)

    class _OobBackend:
        mapping = None
        warnings = []

        def __init__(self, mode: str):
            self.mode = mode
            self.activated = False
            self.n_rb = 0

        def ensure_shop(self, _shop):
            return {"wc_saw": "wc_saw", "process:p_saw": "p_saw"}

        def upsert_part(self, _part):
            return "item-oob"

        def draft_make_method(self, _item_id):
            return "mm-draft"

        def replace_inspection_plan(self, _item_id, _chars):
            return "plan-1"

        def replace_operations(self, _mm_id, _ops, _wc_map):
            return ["op-1"]

        def activate(self, _mm_id, _plan_id):
            self.activated = True

        def read_back(self, _item_id):
            self.n_rb += 1
            if self.n_rb == 1:
                return {"make_method_id": None, "operations": [], "characteristics": []}
            if self.mode == "same":
                op = d.routing.operations[0]
                return {
                    "make_method_id": "mm-other",
                    "operations": [{
                        "seq": op.seq,
                        "work_center_id": op.work_center_id,
                        "process_id": op.process_id,
                        "description": op.description,
                        "setup_min": op.setup_min,
                        "run_min_per_part": op.run_min_per_part,
                        "machine_min_per_part": op.machine_min_per_part,
                    }],
                    "characteristics": [],
                }
            return {"make_method_id": "mm-conflict", "operations": [], "characteristics": []}

    be_same = _OobBackend("same")
    res_same = release(d, be_same, shop())  # type: ignore[arg-type]
    assert res_same.ok and not be_same.activated and res_same.carbon_make_method_id == "mm-other"

    be_diff = _OobBackend("conflict")
    res_diff = release(d, be_diff, shop())  # type: ignore[arg-type]
    assert not res_diff.ok and not be_diff.activated and "pre_activate_check" in (res_diff.error or "")


def test_release_never_mutates_shared_backend_mapping():
    """REM-OT-0575: release() keeps backend.mapping immutable and prevents cross-shop leakage."""
    base_map = CarbonMapping(create_missing=True)
    s1 = shop()
    s1 = s1.model_copy(update={"materials": [s1.materials[0].model_copy(update={"carbon_item": "MAT-S1"})]})
    s2 = shop()

    with serve(MockConfig(window_s=1.0)) as srv:
        srv.state.seed_material(srv.company, "MAT-S1", uom="EA")
        with fast_backend(srv, mapping=base_map) as be:
            r1 = release(draft("REL-S1"), be, s1)
            assert r1.ok, (r1.error, r1.readback_diff)
            assert be.mapping.materials == {}

            r2 = release(draft("REL-S2"), be, s2)
            assert r2.ok, (r2.error, r2.readback_diff)
            assert be.mapping.materials == {}
            assert be.read_back(r2.carbon_item_id)["materials"] == []


def test_concurrent_releases_for_same_item_serialize_without_duplicate_versions():
    """REM-OT-0576: concurrent releases of the same item serialize and skip duplicate activate."""
    with serve(MockConfig(window_s=1.0)) as srv:
        d = draft("REL-RACE")
        results = []
        with fast_backend(srv) as be1, fast_backend(srv) as be2:
            # Prime item_id so both threads hit the same item_id concurrently
            be1.ensure_shop(shop())
            item_id = be1.upsert_part(d.part)
            orig_draft = be1.draft_make_method

            def slow_draft(iid):
                time.sleep(0.05)
                return orig_draft(iid)

            be1.draft_make_method = slow_draft  # type: ignore[method-assign]
            t1 = threading.Thread(target=lambda: results.append(release(d, be1, shop())))
            t2 = threading.Thread(target=lambda: results.append(release(d, be2, shop())))
            t1.start()
            t2.start()
            t1.join(timeout=30)
            t2.join(timeout=30)
        assert len(results) == 2 and all(r.ok for r in results)
        co = srv.state.company(srv.company)
        mms = [m for m in co.methods.values() if m["itemId"] == item_id]
        assert len(mms) == 1  # second thread saw check_current match and created no second version


def test_post_activate_readback_anomaly_returns_failed_release_result(monkeypatch):
    """REM-OT-0573: anomalies during final diff() are caught inside release(), not raised."""
    class _MalformedReadbackBackend:
        mapping = None
        warnings = []

        def ensure_shop(self, _shop):
            return {"wc_saw": "wc_saw", "process:p_saw": "p_saw"}

        def upsert_part(self, _part):
            return "item-1"

        def draft_make_method(self, _item_id):
            return "mm-1"

        def replace_inspection_plan(self, _item_id, _chars):
            return "plan-1"

        def replace_operations(self, _mm_id, _ops, _wc_map):
            return ["op-1"]

        def activate(self, _mm_id, _plan_id):
            pass

        def __init__(self):
            self._n = 0

        def read_back(self, _item_id):
            self._n += 1
            if self._n < 3:
                return {"make_method_id": None, "operations": [], "characteristics": []}
            # Non-integer seq is now surfaced cleanly in readback_diff without crashing diff_readback
            return {"make_method_id": "mm-1", "operations": [{"seq": "not-an-int"}], "characteristics": []}

    d = draft("REL-ERR", n_ops=1, n_chars=0)
    res = release(d, _MalformedReadbackBackend(), shop())  # type: ignore[arg-type]
    assert not res.ok
    assert any("not-an-int" in item for item in res.readback_diff)

    # An actual ValueError inside verify_readback / diff() must be caught and surfaced, never raised
    def _boom(*args, **kwargs):
        raise ValueError("malformed sequence payload")

    monkeypatch.setattr("mfgr.carbon.release.diff", _boom)
    res_err = release(d, _MalformedReadbackBackend(), shop())  # type: ignore[arg-type]
    assert not res_err.ok
    assert res_err.error and "verify_readback: ValueError:" in res_err.error
