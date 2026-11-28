"""The queue's read-back diff compares operation times at Carbon's stored precision."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mfgr.carbon.queue import CARBON_TIME_DP, ReleaseQueue, diff_readback, release_via_queue  # noqa: E402
from mfgr.carbon.release import diff as release_diff  # noqa: E402
from testbench.carbon_mock.fixtures import draft, shop, signed  # noqa: E402

FIELDS = ("setup_min", "run_min_per_part", "machine_min_per_part")


def _three_dp(d):
    ops = [o.model_copy(update={"setup_min": 12.345, "run_min_per_part": 1.234, "machine_min_per_part": 9.056})
           for o in d.routing.operations]
    return signed(d.model_copy(update={"routing": d.routing.model_copy(update={"operations": ops})}))


def _carbon_readback(d, dp=CARBON_TIME_DP, bump: float = 0.0):
    """What Carbon returns: every time stored at 2 dp."""
    ops = [{"seq": o.seq, "work_center_id": o.work_center_id, "process_id": o.process_id,
            "description": o.description, **{f: round(getattr(o, f) + bump, dp) for f in FIELDS}}
           for o in d.routing.operations]
    from mfgr.carbon.http_backend import sampling_to_carbon

    chars = [{"id": c.id, "description": c.description, "unit": c.unit, "nominal": c.nominal, "plus": c.plus,
              "minus": c.minus, "sampling": sampling_to_carbon(c.sampling)} for c in d.inspection.characteristics]
    return {"make_method_id": "mm", "operations": ops, "inspection_plan_id": "ip", "characteristics": chars}


def _wc_map(d):
    m = {o.work_center_id: o.work_center_id for o in d.routing.operations}
    m.update({f"process:{o.process_id}": o.process_id for o in d.routing.operations})
    return m


def test_queue_diff_rounds_times_like_carbon():
    d = _three_dp(draft("TP-PREC"))
    rb = _carbon_readback(d)
    assert len(str(rb["operations"][0]["setup_min"]).split(".")[1]) <= CARBON_TIME_DP
    assert diff_readback(d, rb, _wc_map(d)) == []
    # the synchronous path agrees with the queue path
    assert [x for x in release_diff(d, rb, _wc_map(d)) if "time" in x or "_min" in x] == []


def test_queue_diff_still_reports_a_real_time_change():
    d = _three_dp(draft("TP-PREC"))
    rb = _carbon_readback(d, bump=0.01)
    out = diff_readback(d, rb, _wc_map(d))
    assert any("setup_min" in x for x in out)
    assert any("machine_min_per_part" in x for x in out)


def test_queue_rerelease_with_three_decimal_times_is_unchanged(tmp_path):
    """Release a 3-dp draft through the queue (HTTP mock); re-releasing it changes nothing."""
    from testbench.carbon_mock.app import MockConfig
    from testbench.carbon_mock.harness import fast_backend
    from testbench.carbon_mock.server import serve

    d = _three_dp(draft("TP-PREC2"))
    with serve(MockConfig(window_s=1.0)) as srv:
        q = ReleaseQueue(str(tmp_path / "q.sqlite"))
        with fast_backend(srv) as be:
            r1 = release_via_queue(q, be, d, shop())
            assert r1.ok, (r1.error, r1.readback_diff)
            r2 = release_via_queue(q, be, d, shop())
        assert r2.ok, (r2.error, r2.readback_diff)
        assert q.latest_for_draft(d.id).unchanged
        assert srv.state.counts(srv.company, "TP-PREC2")["make_methods"] == 1
