"""1,000 releases against the mock with random HTTP faults and random worker crashes.

A release passes when it ends ``ok`` with an empty read-back diff, the mock's
own Active records equal the draft, and nothing is duplicated. Crashed
releases are resumed by id (no retry of failed releases: a failure counts).
"""

from __future__ import annotations

import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from mfgr.carbon.http_backend import PLAN_NAME, fmt_num, round_carbon_time  # noqa: E402
from mfgr.carbon.queue import ReleaseQueue, release_via_queue  # noqa: E402
from testbench.carbon_mock.app import MockConfig  # noqa: E402
from testbench.carbon_mock.fixtures import draft, shop  # noqa: E402
from testbench.carbon_mock.harness import fast_backend  # noqa: E402
from testbench.carbon_mock.server import serve  # noqa: E402

N_RELEASES = 1000
N_PARTS = 200
FAULTS = {"429": 0.02, "500_before": 0.01, "500_after": 0.01, "503_before": 0.005, "drop_before": 0.005,
          "drop_after": 0.005, "timeout_before": 0.002, "timeout_after": 0.003}
CRASH_P = 0.003  # per HTTP response: the worker dies right after the server applied the call


class SimulatedCrash(BaseException):
    """Not an Exception: like a kill, nothing in the release path may swallow it."""


def _mock_matches(srv, d, wc_map) -> list[str]:
    """Compare the mock's Active make method and plan for the draft's item directly with the draft."""
    co = srv.state.company(srv.company)
    with srv.state.lock:
        items = [i for i in co.items.values() if i["readableId"] == d.part.part_number
                 and srv.state._rev(i["revision"]) == srv.state._rev(d.part.revision)]
        if len(items) != 1:
            return [f"{len(items)} items"]
        iid = items[0]["id"]
        mms = [m for m in co.methods.values() if m["itemId"] == iid]
        active = [m for m in mms if m["status"] == "Active"]
        out = []
        if len(active) != 1:
            return [f"{len(active)} active make methods"]
        if any(m["status"] == "Draft" for m in mms):
            out.append("leftover Draft make method")
        ops = sorted((o for o in co.ops.values() if o["makeMethodId"] == active[0]["id"]), key=lambda o: o["order"])
        got = [(int(o["order"]), o["description"], o["workCenterId"], round(o["setupTime"], 6),
                round(o["laborTime"], 6), round(o["machineTime"], 6)) for o in ops]
        want = [(o.seq, o.description, wc_map[o.work_center_id], round_carbon_time(o.setup_min),
                 round_carbon_time(o.run_min_per_part), round_carbon_time(o.machine_min_per_part))
                for o in d.routing.operations]
        if got != want:
            out.append(f"ops {got} != {want}")
        plans = [p for p in co.docs.values() if p["partId"] == iid and p["name"] == PLAN_NAME]
        act = [p for p in plans if p["status"] == "Active"]
        if len(act) != 1:
            return out + [f"{len(act)} active plans"]
        if any(p["status"] == "Draft" for p in plans):
            out.append("leftover Draft plan")
        feats = sorted((f["label"], f["nominalValue"], f["tolerancePlus"], f["toleranceMinus"])
                       for f in co.features.values() if f["inspectionDocumentId"] == act[0]["id"])
        wantf = sorted((c.id, fmt_num(c.nominal), fmt_num(c.plus), fmt_num(c.minus))
                       for c in d.inspection.characteristics)
        if feats != wantf:
            out.append(f"features {feats} != {wantf}")
        for o in ops:
            if o["operationType"] == "Inspection" and o["inspectionDocumentId"] != act[0]["id"]:
                out.append(f"op {o['order']} points at plan {o['inspectionDocumentId']}, not the active one")
        return out


# soak: CI runs it in its own job (main, and PRs touching the Carbon client or API), not in the shards
@pytest.mark.soak
@pytest.mark.timeout(3600)
def test_thousand_releases_with_random_faults(tmp_path):
    rng = random.Random(20261127)
    cfg = MockConfig(window_s=0.05, key_limit=20, company_limit=60, timeout_sleep_s=0.4, seed=11)
    with serve(cfg) as srv:
        q = ReleaseQueue(str(tmp_path / "q.sqlite"), lease_s=60)
        crash_rng = random.Random(5)
        armed = [True]

        def maybe_crash(_resp) -> None:
            if armed[0] and crash_rng.random() < CRASH_P:
                raise SimulatedCrash()

        def backend():
            return fast_backend(srv, timeout_s=0.25, seed=rng.randrange(1 << 30), max_attempts=16,
                                event_hooks={"response": [maybe_crash]})

        schedule = [f"TP-S{p:03d}" for p in range(N_PARTS) for _ in range(N_RELEASES // N_PARTS)]
        rng.shuffle(schedule)
        srv.faults(rates=FAULTS)
        wc_map = None
        passed, crashes, unchanged, failures = 0, 0, 0, []
        t0 = time.monotonic()
        for i, pn in enumerate(schedule):
            d = draft(pn, rng.choice("AAAB"), variant=rng.choice([0, 0, 1, 2, 3]), n_ops=rng.randint(3, 6),
                      n_chars=rng.randint(1, 6), draft_id=f"d-{i:04d}")
            r = None
            rid = None
            for _attempt in range(60):
                be = backend()
                try:
                    r = (release_via_queue(q, be, d, shop()) if rid is None
                         else release_via_queue(q, be, release_id=rid))
                    break
                except SimulatedCrash:
                    crashes += 1
                    rid = q.latest_for_draft(d.id).release_id if q.latest_for_draft(d.id) else None
                finally:
                    be.close()
            if wc_map is None and r is not None and r.ok:
                wc_map = q.steps(q.latest_for_draft(d.id).release_id)[0]["output"]
            problems = []
            if r is None:
                problems.append("never finished")
            elif not r.ok:
                problems.append(f"failed: {r.error} {r.readback_diff}")
            else:
                armed[0] = False
                problems += _mock_matches(srv, d, wc_map)
                armed[0] = True
                if q.latest_for_draft(d.id).unchanged:
                    unchanged += 1
            if problems:
                failures.append((i, pn, problems))
            else:
                passed += 1
            if (i + 1) % 100 == 0:
                print(f"\n  {i + 1} releases: {passed} passed, {crashes} crashes, {time.monotonic() - t0:.0f} s",
                      flush=True)
        elapsed = time.monotonic() - t0
        dup = srv.state.problems(srv.company)
        injected = {k: v for k, v in srv.mock.faults.injected.items() if v}
        print(f"\nsoak: {passed}/{N_RELEASES} releases passed in {elapsed:.0f} s; {crashes} worker crashes"
              f" resumed; {unchanged} no-change re-releases; {srv.mock.requests} HTTP requests;"
              f" faults injected {injected}; real 429s {srv.mock.limits.refused}; global problems {len(dup)}")
        assert not failures, failures[:5]
        assert dup == []
        assert passed == N_RELEASES
        assert crashes > 20 and sum(injected.values()) > 500
