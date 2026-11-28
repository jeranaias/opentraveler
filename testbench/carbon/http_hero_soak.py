"""HTTP release soak for the hero part: HttpBackend, the durable queue, read-back every time.

The hero part (examples/hero/robot_elbow_bracket -> OT-1001) goes through the real pipeline,
is approved, and is released over the API again and again: a new release, identical
re-releases (must write nothing and upload nothing), routing changes (must make exactly one
new version), with random HTTP faults (429, 5xx before and after the write, dropped
connections). Every release must end with an empty read-back diff, which covers operations,
characteristics, the stock line, outside-processing terms, the approval record and the
attached drawing/STEP files.

Where it runs: against the Carbon API mock (testbench/carbon_mock), because the self-hosted
test instance runs Carbon's community edition, where API keys are an enterprise entitlement
(see docs/carbon.md). To stay honest about the interface, every request body the backend
sends is also validated against the LIVE OpenAPI document of the pinned Carbon (saved by
testbench/carbon/up.sh); one invalid body fails the soak.

Run in WSL on the test machine:
    uv run python testbench/carbon/http_hero_soak.py [--cycles 15] [--spec ~/mfgr-runs/carbon-up/out/openapi.json]
The last line is "HTTP_HERO_SOAK_JSON {...}"; docs/status/carbon_http.json is written from it.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

# The soak runs against the API mock; the hero's flagged lines are accepted as drafted under
# the named test approver with this reason, so the soak exercises the release path.
SOAK_ACCEPT = "HTTP soak on the Carbon API mock: flagged lines accepted as drafted"

FAULTS = {"429": 0.02, "500_before": 0.01, "500_after": 0.01, "503_before": 0.005, "drop_before": 0.005,
          "drop_after": 0.005}


def _deref(spec: dict, node, depth: int = 0):
    if depth > 40:
        return node
    if isinstance(node, dict):
        if "$ref" in node:
            return _deref(spec, spec["components"]["schemas"][node["$ref"].split("/")[-1]], depth + 1)
        return {k: _deref(spec, v, depth + 1) for k, v in node.items()}
    if isinstance(node, list):
        return [_deref(spec, v, depth + 1) for v in node]
    return node


class LiveSpecCheck:
    """httpx request hook: validate each API request body against the live spec's args schema."""

    def __init__(self, spec: dict):
        from testbench.carbon_mock.app import validate

        self.validate = validate
        self.spec = spec
        self.schemas: dict[str, dict] = {}
        self.checked = 0
        self.problems: list[str] = []

    def _schema(self, op: str) -> dict | None:
        if op not in self.schemas:
            item = self.spec["paths"].get(f"/{op}") or self.spec["paths"].get(f"/api/v1/{op}")
            if item is None:
                self.schemas[op] = None
            else:
                body = _deref(self.spec, item["post"]["requestBody"]["content"]["application/json"]["schema"])
                self.schemas[op] = (body.get("properties") or {}).get("args", body)
        return self.schemas[op]

    def __call__(self, request) -> None:
        path = request.url.path
        if "/api/v1/" not in path or request.method != "POST":
            return
        op = path.split("/api/v1/", 1)[1]
        schema = self._schema(op)
        if schema is None:
            self.problems.append(f"{op}: not in the live spec")
            return
        args = json.loads(request.content or b"{}").get("args", {})
        self.checked += 1
        for issue in self.validate(schema, args):
            self.problems.append(f"{op}: {'.'.join(map(str, issue['path']))}: {issue['message']}")


def _seed(srv, shop) -> None:
    ptype = {"inspect": "Inspection", "cmm": "Inspection", "outside": "Outside Processing"}
    procs: dict[str, str] = {}
    for wc in shop.work_centers:
        procs.setdefault(wc.process_name, ptype.get(wc.kind, "Process"))
    srv.state.seed_shop(srv.company, procs, {wc.name: wc.process_name for wc in shop.work_centers})


def _mapping(srv, draft, shop):
    from mfgr.carbon.mapping import CarbonMapping, OutsideProcess, stock_spec

    spec, flag = stock_spec(draft, shop)
    if spec is None:
        raise SystemExit(f"hero has no stock spec: {flag}")
    readable = f"TB-{spec['material_code']}-{spec['stock'].upper()}"
    srv.state.seed_material(srv.company, readable, uom="EA")
    co = srv.state.company(srv.company)
    outside = {}
    kinds = {wc.id: wc for wc in shop.work_centers}
    for op in draft.routing.operations:
        wc = kinds[op.work_center_id]
        if wc.kind == "outside" and wc.id not in outside:
            pid = next(p["id"] for p in co.processes.values() if p["name"] == wc.process_name)
            sp = srv.state.seed_supplier_process(srv.company, pid, lead_time=5, minimum_cost=40)
            outside[wc.id] = OutsideProcess(supplier_process_id=sp, unit_cost=3.0)
    return CarbonMapping(materials={spec["material_code"]: readable}, outside=outside)


def _bumped(draft, k: int):
    """The routing change of cycle k: op k's setup + 1 minute (approved again by the caller)."""
    ops = sorted(draft.routing.operations, key=lambda o: o.seq)
    i = k % len(ops)
    ops[i] = ops[i].model_copy(update={"setup_min": round(ops[i].setup_min + 1.0, 2)})
    return draft.model_copy(update={"routing": draft.routing.model_copy(update={"operations": ops})})


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hero", default="robot_elbow_bracket")
    ap.add_argument("--cycles", type=int, default=15, help="(change, identical) pairs after the first release")
    ap.add_argument("--spec", default=str(Path.home() / "mfgr-runs" / "carbon-up" / "out" / "openapi.json"))
    ap.add_argument("--seed", type=int, default=20261128)
    ap.add_argument("--accept-flags", metavar="REASON", default=SOAK_ACCEPT,
                    help="reason recorded for flagged lines accepted as drafted (mock soak only)")
    a = ap.parse_args(argv)

    from release_hero import approve_via_api, approver_name, hero_draft, provenance

    from mfgr.carbon.http_backend import REQUEST_MODELS
    from mfgr.carbon.queue import ReleaseQueue, release_via_queue
    from mfgr.carbon.release import diff
    from testbench.carbon_mock.app import MockConfig
    from testbench.carbon_mock.harness import fast_backend
    from testbench.carbon_mock.server import serve

    spec_path = Path(a.spec).expanduser()
    if not spec_path.exists():
        raise SystemExit(f"no live OpenAPI document at {spec_path} (run testbench/carbon/up.sh)")
    live = json.loads(spec_path.read_text())
    import importlib.util

    gs = importlib.util.spec_from_file_location("gen_carbon_ops", ROOT / "scripts" / "gen_carbon_ops.py")
    gen = importlib.util.module_from_spec(gs)
    gs.loader.exec_module(gen)
    drift = gen.check(live)

    # Approved through the API's approve flow by a named test approver, like every revision below.
    draft, shop = hero_draft(a.hero, approver=approver_name(), accept_reason=a.accept_flags)
    if draft is None:
        return 2
    rng = random.Random(a.seed)
    check = LiveSpecCheck(live)
    out = ROOT / "out" / "http_hero_soak"
    out.mkdir(parents=True, exist_ok=True)
    results = []
    t0 = time.monotonic()
    with serve(MockConfig(window_s=1.0, seed=a.seed, timeout_sleep_s=0.4), seed_shop=False) as srv:
        _seed(srv, shop)
        mapping = _mapping(srv, draft, shop)
        q = ReleaseQueue(str(out / "queue.sqlite"))
        approval_db = out / "approval.sqlite"

        def approve(d, rid):
            ok, left = approve_via_api(d.model_copy(update={"id": rid}), approver_name(), a.accept_flags,
                                       approval_db)
            if ok is None:
                raise SystemExit(f"{rid}: not approved ({len(left or [])} flagged lines open)")
            return ok

        plan = [("new", approve(draft, "hero-000"))]
        cur = draft
        for k in range(1, a.cycles + 1):
            cur = approve(_bumped(cur, k), f"hero-{k:03d}")
            plan += [("change", cur), ("identical", cur)]
        srv.faults(rates=FAULTS)
        uploads = 0
        r = None
        rb: dict = {}
        for i, (kind, d) in enumerate(plan):
            before_v = len(srv.state.company(srv.company).methods)
            ts = time.monotonic()
            with fast_backend(srv, mapping=mapping, timeout_s=2.0, seed=rng.randrange(1 << 30), max_attempts=16,
                              event_hooks={"request": [check]}) as be:
                r = release_via_queue(q, be, d, shop)
                uploaded = be.uploads
            srv.faults(rates={})  # read back without faults, from a fresh backend
            with fast_backend(srv, mapping=mapping) as be2:
                rb = be2.read_back(r.carbon_item_id) if r.carbon_item_id else {}
                docs = {n: s for n, s in (rb.get("documents") or {}).items()}
                independent = diff(d, rb, q.steps(q.latest_for_draft(d.id).release_id)[0]["output"], shop,
                                   docs or None, mapping) if rb else ["no item"]
            srv.faults(rates=FAULTS)
            new_versions = len(srv.state.company(srv.company).methods) - before_v
            uploads += uploaded
            st = q.latest_for_draft(d.id)
            row = {"i": i, "kind": kind, "ok": r.ok, "diff": len(r.readback_diff), "independent_diff": independent[:3],
                   "unchanged": bool(st.unchanged), "new_versions": new_versions, "uploads": uploaded,
                   "calls": r.calls, "seconds": round(time.monotonic() - ts, 2), "error": r.error}
            row["pass"] = bool(r.ok and not r.readback_diff and not independent and (
                (kind == "identical" and st.unchanged and new_versions == 0 and uploaded == 0)
                or (kind == "change" and new_versions == 1 and uploaded == 0)
                or (kind == "new" and uploaded == len(docs) and docs)))
            results.append(row)
            print(json.dumps(row), flush=True)
        problems = srv.state.problems(srv.company)
        co = srv.state.company(srv.company)
        item = r.carbon_item_id if r is not None else None
        active = [m for m in co.methods.values() if m["itemId"] == item and m["status"] == "Active"]
        stock = [m for m in co.materials.values() if active and m["makeMethodId"] == active[0]["id"]]
        injected = {k: v for k, v in srv.mock.faults.injected.items() if v}
        requests = srv.mock.requests
    passed = sum(r["pass"] for r in results)
    summary = {
        "suite": "http_hero_soak",
        "label": "HTTP backend, Carbon API mock",
        "backend": "HttpBackend (official API v1) via the durable queue",
        "target": "Carbon API mock (testbench/carbon_mock); request bodies validated against the live "
                  "OpenAPI of self-hosted Carbon 78c72afe1. Not a live Carbon instance: API keys are an "
                  "enterprise entitlement on the community edition (docs/carbon.md)",
        "date": time.strftime("%Y-%m-%d"),
        "part_number": draft.part.part_number, "revision": draft.part.revision,
        "inputs": {**provenance(a.hero, shop), "approved_by": draft.approved_by,
                   "flags_accepted_reason": a.accept_flags, "synthetic_history": False},
        "operations": len(draft.routing.operations), "characteristics": len(draft.inspection.characteristics),
        "releases": len(results), "passed": passed,
        "mix": f"1 new + {a.cycles} x (routing change, identical re-release), random HTTP faults",
        "faults_injected": injected, "http_requests": requests,
        "live_spec": {"operations_checked": len(REQUEST_MODELS), "drift": drift,
                      "request_bodies_validated": check.checked,
                      "invalid_bodies": check.problems[:10]},
        "final": {"active_make_methods": len(active), "stock_lines": len(stock),
                  "documents": sorted((rb.get("documents") or {}).keys()), "mock_problems": problems},
        "seconds_total": round(time.monotonic() - t0, 1),
    }
    print("HTTP_HERO_SOAK_JSON " + json.dumps(summary))
    ok = passed == len(results) and not drift and not check.problems and not problems
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
