"""Calibration on synthetic shop history and the ready / not-ready flags."""

from __future__ import annotations

import numpy as np
import pytest
from threadpoolctl import threadpool_limits
from test_routing_parts import bracket, shaft, sheet_bracket

from mfgr.routing import Calibrator, draft_routing, operation_features
from mfgr.routing.calibration import Estimate, mape
from mfgr.routing.draft import AGREE_RUN, GAP_MIN, assess
from mfgr.routing.shop import demo_shop
from mfgr.routing.synthetic import TRUE_RUN_BIAS, random_part, synthetic_history, true_effect


@pytest.fixture(scope="module")
def shop():
    return demo_shop()


@pytest.fixture(scope="module")
def history(shop):
    return synthetic_history(shop, n_parts=400, seed=1)


@pytest.fixture(scope="module")
def cal(history):
    return Calibrator(history)


def test_history_rows_shape(history):
    assert len(history) > 1000
    r = history[0]
    assert {"work_center_id", "features", "actual_setup_min", "actual_run_min", "date"} <= set(r)
    assert r["features"]["physics_run_min"] > 0
    assert not any(row["work_center_id"].startswith("OSP") for row in history)


def test_uses_mapie(cal):
    assert cal.conformal_impl == "mapie>=1"


def test_calibration_beats_physics_on_held_out_parts(shop, cal):
    test = synthetic_history(shop, n_parts=40, seed=2, start="2026-06-01")
    phys, model, actual, lo, hi = [], [], [], [], []
    for row in test:
        e = cal.estimate(row["work_center_id"], row["features"])["run"]
        assert e.model is not None
        phys.append(e.physics)
        model.append(e.model)
        actual.append(row["actual_run_min"])
        lo.append(e.p10)
        hi.append(e.p90)
    m_phys, m_model = mape(phys, actual), mape(model, actual)
    assert m_phys > 0.15  # the raw standard data is biased per work center
    assert m_model < 0.5 * m_phys
    assert m_model < 0.12
    a, lo, hi = np.array(actual), np.array(lo), np.array(hi)
    coverage = float(np.mean((a >= lo) & (a <= hi)))
    assert 0.70 <= coverage <= 0.92, coverage  # P10-P90 should cover about 80%


def test_more_history_means_less_error(shop):
    test = synthetic_history(shop, n_parts=30, seed=3, start="2026-06-01")
    errs = []
    for n in (15, 400):
        c = Calibrator(synthetic_history(shop, n_parts=n, seed=4))
        run = c.targets["run"]
        with threadpool_limits(1):  # single-row predicts: OpenMP thread spin-up dominates on a busy host
            runs = [run.estimate(r["work_center_id"], r["features"],
                                 float(r["features"].get("physics_run_min") or 0.0)) for r in test]
        pred = [e.model or e.physics for e in runs]
        errs.append(mape(pred, [r["actual_run_min"] for r in test]))
    assert errs[1] < errs[0]


def test_wc_ratio_recovers_true_bias(cal):
    for wc in ("VMC-01", "LATHE-01", "LASER-01", "DEBURR-01"):
        ratio = cal.targets["run"].wc_ratio[wc]
        # median ratio = bias x median feature effect (effects are all >= 1)
        assert TRUE_RUN_BIAS[wc] * 0.95 < ratio < TRUE_RUN_BIAS[wc] * 1.6


def test_typical_parts_get_ready_lines(shop, cal):
    rng = np.random.default_rng(11)
    ready = total = 0
    for i in range(30):
        part, geo = random_part(rng, 900 + i)
        r = draft_routing(part, geo, shop, history=cal)
        for o in r.operations:
            total += 1
            c = o.confidence
            if c.ready:
                ready += 1
                # ready implies: no reasons, three agreeing estimates, an interval
                assert not c.reasons and c.score >= 0.5
                for k in ("model_run", "nearest_run", "physics_cal_run", "p10_run", "p90_run"):
                    assert k in c.estimates
                vals = [c.estimates["model_run"], c.estimates["nearest_run"], c.estimates["physics_cal_run"]]
                # (or they differ by too little to matter: under a minute per part)
                assert ((max(vals) - min(vals)) / sorted(vals)[1] <= AGREE_RUN + 1e-9
                        or max(vals) - min(vals) <= GAP_MIN["run"] + 1e-9)
                # the drafted time is the calibrated one
                assert max(o.run_min_per_part, o.machine_min_per_part) == pytest.approx(
                    c.estimates["model_run"], rel=0.02, abs=0.002)
            else:
                assert c.reasons
    assert ready / total > 0.4, (ready, total)


def test_ready_times_track_truth(shop, cal):
    """Lines marked ready must be close to the (synthetic) true time."""
    rng = np.random.default_rng(21)
    errs = []
    for i in range(30):
        part, geo = random_part(rng, 950 + i)
        feats = operation_features(part, geo, shop)
        r = draft_routing(part, geo, shop, history=cal)
        for o in r.operations:
            if not o.confidence.ready:
                continue
            f = feats[o.seq]
            truth = f["physics_run_min"] * TRUE_RUN_BIAS[o.work_center_id] * true_effect(f)
            got = max(o.run_min_per_part, o.machine_min_per_part)
            errs.append(abs(got - truth) / truth)
    assert errs and float(np.median(errs)) < 0.08 and max(errs) < 0.35


def test_no_history_for_work_center(shop, history):
    no_lathe = [r for r in history if r["work_center_id"] != "LATHE-01"]
    part, geo = shaft()
    r = draft_routing(part, geo, shop, history=no_lathe)
    lathe = next(o for o in r.operations if o.work_center_id == "LATHE-01")
    assert not lathe.confidence.ready
    assert any("no history for this work center" in x for x in lathe.confidence.reasons)


def test_thin_history_for_work_center(shop, history):
    lasers = [r for r in history if r["work_center_id"] == "LASER-01"][:5]
    rows = [r for r in history if r["work_center_id"] != "LASER-01"] + lasers
    part, geo = sheet_bracket()
    r = draft_routing(part, geo, shop, history=rows)
    laser = next(o for o in r.operations if o.work_center_id == "LASER-01")
    assert not laser.confidence.ready
    assert any("only 5 history rows" in x for x in laser.confidence.reasons)


def test_noisy_history_gives_wide_interval(shop):
    noisy = synthetic_history(shop, n_parts=200, seed=5, noise_run=0.6)
    part, geo = bracket()
    r = draft_routing(part, geo, shop, history=noisy)
    m = next(o for o in r.operations if o.work_center_id == "VMC-01")
    assert not m.confidence.ready
    assert any("too wide" in x for x in m.confidence.reasons)


def test_disagreement_reason_names_the_gap():
    e_run = Estimate(physics=10.0, n_wc_rows=50, physics_cal=10.0, wc_ratio=1.0, model=13.4, p10=12.5, p90=14.3,
                     nearest=10.2, nearest_dist=0.4)
    e_setup = Estimate(physics=30.0, n_wc_rows=50, physics_cal=30.0, wc_ratio=1.0, model=30.0, p10=28.0, p90=32.0,
                       nearest=30.0, nearest_dist=0.4)
    conf, _, r_mult = assess("mill", {"run": e_run, "setup": e_setup}, [])
    assert not conf.ready
    msg = [x for x in conf.reasons if "disagree" in x]
    assert msg and "history model and physics (shop-calibrated) disagree by 33%" in msg[0]
    assert r_mult == pytest.approx(1.34)
    # the same numbers in agreement are ready
    e_run.model = 10.4
    conf, _, _ = assess("mill", {"run": e_run, "setup": e_setup}, [])
    assert conf.ready and conf.score >= 0.5
    # but any rule blocker keeps it not ready
    conf, _, _ = assess("mill", {"run": e_run, "setup": e_setup}, ["F004 has no access axis"])
    assert not conf.ready and conf.reasons == ["F004 has no access axis"]


def test_biased_standard_data_is_flagged(shop):
    rows = synthetic_history(shop, n_parts=150, seed=6, run_bias={"VMC-01": 3.0})
    part, geo = bracket()
    r = draft_routing(part, geo, shop, history=rows)
    m = next(o for o in r.operations if o.work_center_id == "VMC-01")
    assert any("standard data is off" in x for x in m.confidence.reasons)
