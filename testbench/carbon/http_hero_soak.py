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
import importlib.util
import json
import random
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if importlib.util.find_spec("testbench") is None and str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))

# The soak runs against the API mock; the hero's flagged lines are accepted as drafted under
# the named test approver with this reason, so the soak exercises the release path.
SOAK_ACCEPT = "HTTP soak on the Carbon API mock: flagged lines accepted as drafted"

FAULTS = {"429": 0.02, "500_before": 0.01, "500_after": 0.01, "503_before": 0.005, "drop_before": 0.005,
          "drop_after": 0.005}


def _resolve_ref(spec: dict, ref: str):
    if not isinstance(ref, str) or not ref.startswith("#/"):
        raise ValueError(f"unsupported OpenAPI $ref: {ref!r}")
    cur = spec
    for raw_part in ref[2:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if not isinstance(cur, dict) or part not in cur:
            raise KeyError(f"unresolved OpenAPI $ref segment {part!r} in {ref!r}")
        cur = cur[part]
    return cur


def _deref(spec: dict, node, depth: int = 0, seen: frozenset[str] = frozenset()):
    if depth > 40:
        raise ValueError("OpenAPI $ref dereference depth exceeded 40")
    if isinstance(node, dict):
        if "$ref" in node:
            ref = node["$ref"]
            if ref in seen:
                raise ValueError(f"cyclic OpenAPI $ref: {ref!r}")
            target = _resolve_ref(spec, ref)
            return _deref(spec, target, depth + 1, seen | {ref})
        return {k: _deref(spec, v, depth + 1, seen) for k, v in node.items()}
    if isinstance(node, list):
        return [_deref(spec, v, depth + 1, seen) for v in node]
    return node


class LiveSpecCheck:
    """httpx request hook: validate each API request body against the live spec's args schema."""

    def __init__(self, spec: dict):
        from testbench.carbon_mock.app import validate

        self.validate = validate
        self.spec = spec
        self.schemas: dict[str, dict | None] = {}
        self.schema_errors: dict[str, str] = {}
        self.checked = 0
        self.operations_seen: set[str] = set()
        self.problems: list[str] = []

    def _schema(self, op: str) -> dict | None:
        if op not in self.schemas:
            paths = self.spec.get("paths") or {}
            item = paths.get(f"/{op}") or paths.get(f"/api/v1/{op}")
            if not isinstance(item, dict):
                self.schemas[op] = None
                return None
            post = item.get("post")
            req_body = post.get("requestBody") if isinstance(post, dict) else None
            content = req_body.get("content") if isinstance(req_body, dict) else None
            app_json = content.get("application/json") if isinstance(content, dict) else None
            raw_schema = app_json.get("schema") if isinstance(app_json, dict) else None
            if not isinstance(raw_schema, dict):
                self.schemas[op] = None
                self.schema_errors[op] = f"{op}: live spec missing POST application/json schema"
                return None
            try:
                body = _deref(self.spec, raw_schema)
            except (KeyError, ValueError) as exc:
                self.schemas[op] = None
                self.schema_errors[op] = f"{op}: spec $ref resolution failed: {exc}"
                return None
            props = body.get("properties") if isinstance(body, dict) else None
            self.schemas[op] = props.get("args", body) if isinstance(props, dict) else body
        return self.schemas[op]

    def __call__(self, request) -> None:
        path = request.url.path
        if "/api/v1/" not in path or request.method != "POST":
            return
        op = path.split("/api/v1/", 1)[1]
        schema = self._schema(op)
        if schema is None:
            self.problems.append(self.schema_errors.get(op) or f"{op}: not in the live spec")
            return
        try:
            payload = json.loads(request.content or b"{}")
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
            self.problems.append(f"{op}: invalid JSON request body: {exc}")
            return
        if not isinstance(payload, dict):
            self.problems.append(f"{op}: JSON request body must be an object, got {type(payload).__name__}")
            return
        args = payload.get("args", {})
        if not isinstance(args, dict):
            self.problems.append(f"{op}: 'args' field must be an object, got {type(args).__name__}")
            return
        self.checked += 1
        self.operations_seen.add(op)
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
        wc = kinds.get(op.work_center_id)
        if wc is None:
            raise SystemExit(f"missing work center {op.work_center_id!r} for operation seq {op.seq}")
        if wc.kind == "outside" and wc.id not in outside:
            pid = next((p["id"] for p in co.processes.values() if p.get("name") == wc.process_name), None)
            if pid is None:
                raise SystemExit(f"missing Carbon process {wc.process_name!r} for work center {wc.id!r}")
            sp = srv.state.seed_supplier_process(srv.company, pid, lead_time=5, minimum_cost=40)
            outside[wc.id] = OutsideProcess(supplier_process_id=sp, unit_cost=3.0)
    return CarbonMapping(materials={spec["material_code"]: readable}, outside=outside)


def _bumped(draft, k: int):
    """The routing change of cycle k: op k's setup + 1 minute (approved again by the caller)."""
    ops = sorted(draft.routing.operations, key=lambda o: o.seq)
    i = k % len(ops)
    ops[i] = ops[i].model_copy(update={"setup_min": round(ops[i].setup_min + 1.0, 2)})
    return draft.model_copy(update={"routing": draft.routing.model_copy(update={"operations": ops})})


def _spec_version(spec: dict) -> str:
    info = spec.get("info") if isinstance(spec, dict) else None
    if isinstance(info, dict):
        for k in ("x-commit", "x-carbon-commit", "version"):
            val = info.get(k)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return "unknown"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hero", default="robot_elbow_bracket")
    ap.add_argument("--cycles", type=int, default=15, help="(change, identical) pairs after the first release")
    ap.add_argument("--spec", default=str(Path.home() / "mfgr-runs" / "carbon-up" / "out" / "openapi.json"))
    ap.add_argument("--seed", type=int, default=20261128)
    ap.add_argument("--accept-flags", metavar="REASON", default=SOAK_ACCEPT,
                    help="reason recorded for flagged lines accepted as drafted (mock soak only)")
    a = ap.parse_args(argv)

    from testbench.carbon.release_hero import approve_via_api, approver_name, hero_draft, provenance

    from mfgr.carbon.http_backend import REQUEST_MODELS
    from mfgr.carbon.queue import ReleaseQueue, release_via_queue
    from mfgr.carbon.release import diff
    from testbench.carbon_mock.app import MockConfig
    from testbench.carbon_mock.harness import fast_backend
    from testbench.carbon_mock.server import serve

    spec_path = Path(a.spec).expanduser()
    if not spec_path.exists():
        raise SystemExit(f"no live OpenAPI document at {spec_path} (run testbench/carbon/up.sh)")
    live = json.loads(spec_path.read_text(encoding="utf-8"))
    spec_version = _spec_version(live)

    gs = importlib.util.spec_from_file_location("gen_carbon_ops", ROOT / "scripts" / "gen_carbon_ops.py")
    if gs is None or gs.loader is None:
        raise RuntimeError(f"cannot load {ROOT / 'scripts' / 'gen_carbon_ops.py'}")
    gen = importlib.util.module_from_spec(gs)
    gs.loader.exec_module(gen)
    drift = list(gen.check(live))
    if spec_version == "unknown":
        drift.append("OpenAPI document missing info.version / x-commit metadata")

    # Approved through the API's approve flow by a named test approver, like every revision below.
    draft, shop = hero_draft(a.hero, approver=approver_name(), accept_reason=a.accept_flags)
    if draft is None:
        return 2
    rng = random.Random(a.seed)
    check = LiveSpecCheck(live)
    out = ROOT / "out" / "http_hero_soak" / f"run-{a.seed}-{uuid.uuid4().hex[:8]}"
    out.mkdir(parents=True, exist_ok=True)
    results = []
    released_items: list[str] = []
    t0 = time.monotonic()
    with serve(MockConfig(window_s=1.0, seed=a.seed, timeout_sleep_s=0.4), seed_shop=False) as srv:
        _seed(srv, shop)
        mapping = _mapping(srv, draft, shop)
        q = ReleaseQueue(str(out / "queue.sqlite"))
        approval_db = out / "approval.sqlite"
        try:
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
            docs: dict = {}
            for i, (kind, d) in enumerate(plan):
                before_v = len(srv.state.company(srv.company).methods)
                ts = time.monotonic()
                with fast_backend(srv, mapping=mapping, timeout_s=2.0, seed=rng.randrange(1 << 30), max_attempts=16,
                                  event_hooks={"request": [check]}) as be:
                    r = release_via_queue(q, be, d, shop)
                    uploaded = be.uploads
                if r.carbon_item_id and r.carbon_item_id not in released_items:
                    released_items.append(r.carbon_item_id)
                srv.faults(rates={})  # read back without faults, from a fresh backend
                with fast_backend(srv, mapping=mapping) as be2:
                    rb = be2.read_back(r.carbon_item_id) if r.carbon_item_id else {}
                    docs = {n: s for n, s in (rb.get("documents") or {}).items()}
                    st = q.latest_for_draft(d.id)
                    steps = q.steps(st.release_id) if st is not None else []
                    first_out = steps[0].get("output") if steps and isinstance(steps[0], dict) else None
                    if not rb:
                        independent = ["no item"]
                    elif st is None or first_out is None:
                        independent = ["missing release queue state or initial step output"]
                    else:
                        independent = diff(d, rb, first_out, shop, docs or None, mapping)
                srv.faults(rates=FAULTS)
                new_versions = len(srv.state.company(srv.company).methods) - before_v
                uploads += uploaded
                unchanged = bool(st.unchanged) if st is not None else False
                row = {"i": i, "kind": kind, "ok": r.ok, "diff": len(r.readback_diff),
                       "independent_diff": independent[:3], "unchanged": unchanged,
                       "new_versions": new_versions, "uploads": uploaded,
                       "calls": r.calls, "seconds": round(time.monotonic() - ts, 2), "error": r.error}
                row["pass"] = bool(
                    st is not None and steps and r.ok and not r.readback_diff and not independent and (
                        (kind == "identical" and unchanged and new_versions == 0 and uploaded == 0)
                        or (kind == "change" and new_versions == 1 and uploaded == 0)
                        or (kind == "new" and uploaded == len(docs) and docs)
                    )
                )
                results.append(row)
                print(json.dumps(row), flush=True)
            problems = srv.state.problems(srv.company)
            co = srv.state.company(srv.company)
            if not released_items and r is not None and r.carbon_item_id:
                released_items.append(r.carbon_item_id)
            active_by_item = {
                iid: [m for m in co.methods.values() if m["itemId"] == iid and m["status"] == "Active"]
                for iid in released_items
            }
            bad_active_items = {iid: len(ms) for iid, ms in active_by_item.items() if len(ms) != 1}
            active = [m for ms in active_by_item.values() for m in ms]
            active_ids = {m["id"] for m in active}
            stock = [m for m in co.materials.values() if m["makeMethodId"] in active_ids]
            injected = {k: v for k, v in srv.mock.faults.injected.items() if v}
            requests = srv.mock.requests
        finally:
            q.close()
    passed = sum(row["pass"] for row in results)
    summary = {
        "suite": "http_hero_soak",
        "label": "HTTP backend, Carbon API mock",
        "backend": "HttpBackend (official API v1) via the durable queue",
        "target": f"Carbon API mock (testbench/carbon_mock); request bodies validated against the live "
                  f"OpenAPI of self-hosted Carbon ({spec_version}). Not a live Carbon instance: API keys are an "
                  f"enterprise entitlement on the community edition (docs/carbon.md)",
        "date": time.strftime("%Y-%m-%d"),
        "part_number": draft.part.part_number, "revision": draft.part.revision,
        "inputs": {**provenance(a.hero, shop), "approved_by": draft.approved_by,
                   "flags_accepted_reason": a.accept_flags, "synthetic_history": False},
        "operations": len(draft.routing.operations), "characteristics": len(draft.inspection.characteristics),
        "releases": len(results), "passed": passed,
        "mix": f"1 new + {a.cycles} x (routing change, identical re-release), random HTTP faults",
        "faults_injected": injected, "http_requests": requests,
        "live_spec": {"operations_checked": len(REQUEST_MODELS),
                      "operations_validated": sorted(check.operations_seen),
                      "spec_version": spec_version, "drift": drift,
                      "request_bodies_validated": check.checked,
                      "invalid_bodies": check.problems[:10]},
        "final": {"released_items": len(released_items), "active_make_methods": len(active),
                  "bad_active_items": bad_active_items, "stock_lines": len(stock),
                  "documents": sorted((rb.get("documents") or {}).keys()), "mock_problems": problems},
        "seconds_total": round(time.monotonic() - t0, 1),
    }
    print("HTTP_HERO_SOAK_JSON " + json.dumps(summary))
    ok = (
        len(results) > 0
        and passed == len(results)
        and check.checked > 0
        and bool(released_items)
        and not bad_active_items
        and not drift
        and not check.problems
        and not problems
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
