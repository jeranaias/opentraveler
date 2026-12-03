"""Release into the live self-hosted Carbon test instance (testbench/carbon).

Runs on the test machine: ``bash scripts/jtest.sh carbon-db tests/test_carbon_db_release.py -s``.
Skips cleanly when the instance is not reachable.

Connection: ``CARBON_DSN`` (and optional ``CARBON_COMPANY_ID`` / ``CARBON_USER_ID``)
from the environment, else from ``~/.mfgr-carbon/.env`` that ``testbench/carbon/up.sh``
writes (or a gitignored ``testbench/carbon/.env``).
"""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

import pytest

from mfgr.carbon.mapping import OutsideProcess, approval_record
from mfgr.model import (
    approval_hash, BBox, Characteristic, Confidence, Draft, DraftStatus, Drawing, InspectionPlan, Material,
    Operation, PartGeometry, PartInput, Routing, SamplingRule, ShopConfig, StockKind, Vec3, WorkCenter,
)

ROOT = Path(__file__).resolve().parents[1]
RUN = uuid.uuid4().hex[:6].upper()  # unique part numbers per test run


def _env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.startswith("CARBON_")}
    state = Path(os.environ.get("MFGR_CARBON_STATE", Path.home() / ".mfgr-carbon"))
    for f in (state / ".env", ROOT / "testbench" / "carbon" / ".env"):
        if "CARBON_DSN" in env or not f.exists():
            continue
        for line in f.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                env.setdefault(k.strip(), v.strip().strip('"'))
    return env


@pytest.fixture(scope="module")
def backend():
    env = _env()
    dsn = env.get("CARBON_DSN")
    if not dsn:
        pytest.skip("Carbon test instance not configured (no CARBON_DSN / testbench/carbon/.env)")
    from mfgr.carbon.db_backend import connect

    try:
        c = connect(dsn, timeout=5)
        try:
            ok = c.run("SELECT to_regclass('public.\"makeMethod\"') IS NOT NULL")[0][0]
        finally:
            c.close()
    except Exception as e:
        pytest.skip(f"Carbon Postgres not reachable: {e}")
    if not ok:
        pytest.skip("Carbon migrations not applied on this database")
    from mfgr.carbon.db_backend import CarbonReleaseError, DbBackend
    from mfgr.carbon.mapping import CarbonMapping

    state = Path(os.environ.get("MFGR_CARBON_STATE", Path.home() / ".mfgr-carbon"))
    key = env.get("CARBON_SERVICE_KEY")
    if not key and (state / "secrets" / "service_role_key").exists():
        key = (state / "secrets" / "service_role_key").read_text().strip()
    try:
        # The test instance opts in to creating our test work centers and processes.
        b = DbBackend(dsn, env.get("CARBON_COMPANY_ID") or None, env.get("CARBON_USER_ID") or None,
                      mapping=CarbonMapping(create_missing=True),
                      storage_url=env.get("CARBON_STORAGE_URL") or ("http://127.0.0.1:54321/storage/v1" if key else None),
                      service_key=key, test_instance=True)
    except CarbonReleaseError as e:  # no company onboarded yet
        pytest.skip(f"Carbon instance has no usable company/user: {e}")
    wc = b.ensure_shop(SHOP)
    b.mapping = b.mapping.model_copy(update={
        "materials": {"AL6061": _material_item(b)},
        "outside": {"T-OSP": OutsideProcess(supplier_process_id=_supplier_process(b, wc["process:T-P-OSP"]),
                                            unit_cost=4.5)},
    })
    yield b
    try:
        if os.environ.get("MFGR_CARBON_KEEP_TEST_RECORDS", "").strip() not in ("1", "true", "yes"):
            done, notes = _cleanup_module().cleanup(b, f"TB-{RUN}-")  # this run's parts, then the test shop
            print(f"\ncarbon test records removed: {done}" + "".join(f"\n  {n}" for n in notes))
    finally:
        b.close()


def _cleanup_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "cleanup_test_records", ROOT / "testbench" / "carbon" / "cleanup_test_records.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


MATERIAL_ITEM = "TB-AL6061-PLATE"


def _material_item(b) -> str:
    """A Material item to cut the test parts from (the ERP admin's record on a real shop)."""
    with b.tx():
        if not b._one('SELECT 1 AS ok FROM "item" WHERE "readableId" = %s AND "companyId" = %s AND "type" = \'Material\'',
                      (MATERIAL_ITEM, b.company_id)):
            b._q('INSERT INTO "item" ("readableId", "name", "type", "replenishmentSystem", "defaultMethodType", '
                 '"itemTrackingType", "unitOfMeasureCode", "active", "companyId", "createdBy") VALUES '
                 "(%s, %s, 'Material', 'Buy', 'Pull from Inventory', 'Inventory', 'EA', true, %s, %s)",
                 (MATERIAL_ITEM, "6061-T6 plate blank (test)", b.company_id, b.user_id))
    return MATERIAL_ITEM


def _supplier_process(b, process_id: str) -> str:
    """An outside anodizer with a 7-day lead time and a 150 minimum (purchasing's record)."""
    with b.tx():
        sup = b._one('SELECT "id" FROM "supplier" WHERE "name" = %s AND "companyId" = %s',
                     ("TB Anodizer", b.company_id))
        if sup is None:
            sup = b._one('INSERT INTO "supplier" ("name", "companyId", "createdBy") VALUES (%s, %s, %s) RETURNING "id"',
                         ("TB Anodizer", b.company_id, b.user_id))
        sp = b._one('SELECT "id" FROM "supplierProcess" WHERE "supplierId" = %s AND "processId" = %s',
                    (sup["id"], process_id))
        if sp is None:
            sp = b._one('INSERT INTO "supplierProcess" ("supplierId", "processId", "leadTime", "minimumCost", '
                        '"companyId", "createdBy") VALUES (%s, %s, 7, 150, %s, %s) RETURNING "id"',
                        (sup["id"], process_id, b.company_id, b.user_id))
    return sp["id"]


# ---------- a small hand-built shop and draft ----------

def _wc(id_, name, pid, pname, kind, labor=55.0, machine=0.0, setup=15.0):
    return WorkCenter(id=id_, name=name, process_id=pid, process_name=pname, kind=kind,
                      max_envelope_mm=(1000.0, 500.0, 500.0), labor_rate_per_hr=labor,
                      machine_rate_per_hr=machine, default_setup_min=setup)


SHOP = ShopConfig(
    name="Test job shop",
    work_centers=[
        _wc("T-SAW", "Test Saw", "T-P-SAW", "Test Sawing", "saw", 45.0, 10.0, 5.0),
        _wc("T-VMC", "Test VMC", "T-P-MILL", "Test Milling", "mill_3ax", 65.0, 85.0, 30.0),
        _wc("T-DEB", "Test Deburr", "T-P-DEB", "Test Deburr", "deburr", 40.0),
        _wc("T-INS", "Test Inspect", "T-P-INS", "Test Inspection", "inspect", 60.0),
        _wc("T-OSP", "Test Anodize (outside)", "T-P-OSP", "Test Anodize", "outside", 0.0, 0.0, 0.0),
    ],
    materials=[Material(code="AL6061", name="6061-T6", density_g_cm3=2.70, machinability=1.0)],
)

CONF = Confidence(score=0.95, ready=True)


def _op(seq, wc, desc, setup, run, mach, chars=()):
    pid = next(w.process_id for w in SHOP.work_centers if w.id == wc)
    return Operation(seq=seq, work_center_id=wc, process_id=pid, description=desc, setup_min=setup,
                     run_min_per_part=run, machine_min_per_part=mach,
                     inspection_characteristic_ids=list(chars), confidence=CONF)


ROUTING_A = [
    _op(10, "T-SAW", "Saw blank 110 x 60 x 25", 5.0, 1.5, 1.5),
    _op(20, "T-VMC", "Mill op 1: face, profile, drill 4x 6.6", 30.0, 4.25, 3.8),
    _op(30, "T-DEB", "Deburr all edges", 0.0, 1.0, 0.0),
    _op(35, "T-OSP", "Outside processing: clear anodize", 0.0, 0.0, 0.0),
    _op(40, "T-INS", "Inspect per plan", 5.0, 2.0, 0.0, ["C001", "C002", "C003"]),
]
ROUTING_B = [
    _op(10, "T-SAW", "Saw blank 110 x 60 x 25", 5.0, 1.5, 1.5),
    _op(20, "T-VMC", "Mill op 1: face, profile", 30.0, 3.0, 2.6),
    _op(25, "T-VMC", "Mill op 2: drill 4x 6.6, chamfer", 20.0, 1.75, 1.5),
    _op(40, "T-INS", "Final inspect per plan", 5.0, 2.5, 0.0, ["C001", "C002"]),
]

CHARS_A = [
    Characteristic(id="C001", description="Length 100.00", nominal=100.0, plus=0.1, minus=0.1,
                   gauge="caliper", sampling=SamplingRule(kind="first_last"), confidence=CONF),
    Characteristic(id="C002", description="Hole dia 6.60", nominal=6.6, plus=0.05, minus=0.0,
                   gauge="pin gauge", sampling=SamplingRule(kind="every_n", n=5), confidence=CONF),
    Characteristic(id="C003", description="Chamfer angle 45", nominal=45.0, plus=1.0, minus=1.0, unit="deg",
                   gauge="CMM", sampling=SamplingRule(kind="aql", aql=1.0), confidence=CONF),
]
CHARS_B = [
    CHARS_A[0].model_copy(update={"plus": 0.05, "minus": 0.05, "sampling": SamplingRule(kind="all")}),
    CHARS_A[1],
]


def make_draft(pn: str, ops=ROUTING_A, chars=CHARS_A, rev="A") -> Draft:
    part = PartInput(part_number=pn, revision=rev, description=f"Test bracket {pn}", material="AL6061",
                     quantity=25, step_path="testbench/parts/bracket.step")
    geo = PartGeometry(source_file=part.step_path,
                       bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=100, y=50, z=20)),
                       volume_mm3=80000.0, surface_area_mm2=17000.0, face_count=30, is_rotational=False,
                       is_sheet_metal=False, stock=StockKind.plate, stock_size_mm=(110.0, 60.0, 25.0),
                       removed_volume_mm3=85000.0, features=[])
    drawing = Drawing(part_number=pn, revision=rev, views=["front", "top"], dimensions=[],
                      svg_path="d.svg", pdf_path="d.pdf", dxf_path="d.dxf", confidence=CONF)
    return _signed(Draft(id=f"draft-{pn}", part=part, geometry=geo,
                 routing=Routing(part_number=pn, revision=rev, operations=list(ops)),
                 inspection=InspectionPlan(part_number=pn, revision=rev, characteristics=list(chars)),
                 drawing=drawing, status=DraftStatus.approved, approved_by="Test Engineer",
                 approved_at="2026-11-27T12:00:00Z"))


def _signed(d: Draft) -> Draft:
    """``d`` with its approval hash signed over its current content (a named test approver)."""
    return d.model_copy(update={"approval_sha256": approval_hash(d)})


# ---------- row counting straight from Carbon's tables ----------

def counts(b, item_id: str) -> dict[str, int]:
    q = b._q
    with b.tx():
        return {
            "items": q('SELECT count(*) AS n FROM "item" i JOIN "item" j ON j."readableId" = i."readableId" '
                       'AND j."revision" = i."revision" AND j."companyId" = i."companyId" AND j."type" = i."type" '
                       'WHERE i."id" = %s', (item_id,))[0]["n"],
            "methods": q('SELECT count(*) AS n FROM "makeMethod" WHERE "itemId" = %s', (item_id,))[0]["n"],
            "active_methods": q('SELECT count(*) AS n FROM "makeMethod" WHERE "itemId" = %s '
                                'AND "status" = \'Active\'', (item_id,))[0]["n"],
            "operations": q('SELECT count(*) AS n FROM "methodOperation" o JOIN "makeMethod" m '
                            'ON m."id" = o."makeMethodId" WHERE m."itemId" = %s', (item_id,))[0]["n"],
            "plans": q('SELECT count(*) AS n FROM "inspectionDocument" WHERE "partId" = %s', (item_id,))[0]["n"],
            "active_plans": q('SELECT count(*) AS n FROM "inspectionDocument" WHERE "partId" = %s '
                              'AND "status" = \'Active\'', (item_id,))[0]["n"],
            "features": q('SELECT count(*) AS n FROM "inspectionFeature" f JOIN "inspectionDocument" d '
                          'ON d."id" = f."inspectionDocumentId" WHERE d."partId" = %s', (item_id,))[0]["n"],
            "stock_lines": q('SELECT count(*) AS n FROM "methodMaterial" x JOIN "makeMethod" m '
                             "ON m.\"id\" = x.\"makeMethodId\" WHERE m.\"itemId\" = %s "
                             "AND (x.\"customFields\"->'mfgr'->>'stock') = 'true'", (item_id,))[0]["n"],
            # this module's test shop (other test modules tag their own work centers T-*)
            "work_centers": q('SELECT count(*) AS n FROM "workCenter" WHERE "companyId" = %s '
                              "AND \"customFields\"->'mfgr'->>'id' = ANY(%s)",
                              (b.company_id, [w.id for w in SHOP.work_centers]))[0]["n"],
            "processes": q('SELECT count(*) AS n FROM "process" WHERE "companyId" = %s '
                           "AND \"customFields\"->'mfgr'->>'id' = ANY(%s)",
                           (b.company_id, sorted({w.process_id for w in SHOP.work_centers})))[0]["n"],
        }


def _release(draft, b):
    from mfgr.carbon.release import release

    return release(draft, b, shop=SHOP)


# ---------- tests ----------

def test_release_creates_active_records_and_empty_diff(backend):
    r = _release(make_draft(f"TB-{RUN}-001"), backend)
    assert r.ok, (r.error, r.readback_diff)
    assert r.readback_diff == []
    assert len(r.carbon_operation_ids) == len(ROUTING_A)
    rb = backend.read_back(r.carbon_item_id)
    assert rb["make_method_id"] == r.carbon_make_method_id
    assert [o["seq"] for o in rb["operations"]] == [10, 20, 30, 35, 40]
    assert [o["mfgr_work_center_id"] for o in rb["operations"]] == ["T-SAW", "T-VMC", "T-DEB", "T-OSP", "T-INS"]
    assert rb["operations"][-1]["operation_type"] == "Inspection"
    assert rb["operations"][-1]["inspection_document_id"] == r.carbon_inspection_plan_id
    # Outside processing carries purchasing's supplier process, its 7-day lead time and minimum.
    osp = rb["operations"][3]
    assert osp["operation_type"] == "Outside Processing"
    assert osp["supplier_process_id"] == backend.mapping.outside["T-OSP"].supplier_process_id
    assert (osp["lead_time_days"], osp["minimum_cost"], osp["unit_cost"]) == (7.0, 150.0, 4.5)
    # One stock line: the mapped Material item, counted per part in its unit (EA).
    [line] = rb["materials"]
    assert line["readable_id"] == MATERIAL_ITEM and line["quantity"] == 1.0 and line["unit"] == "EA"
    assert line["mfgr"]["size_mm"] == [110.0, 60.0, 25.0]
    # Who approved which content, on the Carbon make-method version.
    assert rb["approval"] == approval_record(make_draft(f"TB-{RUN}-001"))
    assert _not_drawing(rb["flags"]) == [] and not [w for w in r.warnings if "outside" in w or "stock" in w]
    assert [c["id"] for c in rb["characteristics"]] == ["C001", "C002", "C003"]
    # Gauges reuse Carbon's existing gauge types by name, case-insensitively ("Pin Gauge").
    assert [c["gauge"].lower() for c in rb["characteristics"]] == ["caliper", "pin gauge", "cmm"]
    assert rb["characteristics"][0]["sampling"]["samplingPlanType"] == "First"
    assert rb["characteristics"][1]["sampling"]["samplingPercentage"] == pytest.approx(20.0)
    json.dumps(rb)  # the queue stores read-backs as JSON
    c = counts(backend, r.carbon_item_id)
    assert c["items"] == 1 and c["active_methods"] == 1 and c["active_plans"] == 1
    assert c["work_centers"] == 5 and c["processes"] == 5 and c["stock_lines"] == 1


def test_rerelease_is_a_no_op_with_no_duplicates(backend):
    d = make_draft(f"TB-{RUN}-002")
    r1 = _release(d, backend)
    assert r1.ok, (r1.error, r1.readback_diff)
    c1 = counts(backend, r1.carbon_item_id)
    r2 = _release(d, backend)
    assert r2.ok, (r2.error, r2.readback_diff)
    assert counts(backend, r1.carbon_item_id) == c1
    assert (r2.carbon_item_id, r2.carbon_make_method_id, r2.carbon_operation_ids, r2.carbon_inspection_plan_id) == (
        r1.carbon_item_id, r1.carbon_make_method_id, r1.carbon_operation_ids, r1.carbon_inspection_plan_id)
    assert c1["methods"] == 1 and c1["operations"] == len(ROUTING_A) and c1["features"] == len(CHARS_A)
    assert c1["stock_lines"] == 1 and r2.calls == 4  # ensure_shop, upsert_part, attach_documents, check_current
    # A new approval of the same content is a new record: a new version, not an edit.
    r3 = _release(d.model_copy(update={"approved_by": "second approver"}), backend)
    assert r3.ok, (r3.error, r3.readback_diff)
    assert r3.carbon_make_method_id != r1.carbon_make_method_id
    assert backend.read_back(r3.carbon_item_id)["approval"]["approved_by"] == "second approver"


def test_backend_steps_are_idempotent_on_a_draft(backend):
    """Each step twice against the same Draft version leaves the same rows and ids."""
    d = make_draft(f"TB-{RUN}-003")
    wc = backend.ensure_shop(SHOP)
    assert backend.ensure_shop(SHOP) == wc
    item = backend.upsert_part(d.part)
    assert backend.upsert_part(d.part) == item
    mm = backend.draft_make_method(item)
    assert backend.draft_make_method(item) == mm
    ops1 = backend.replace_operations(mm, ROUTING_A, wc)
    assert backend.replace_operations(mm, ROUTING_A, wc) == ops1
    p1 = backend.replace_inspection_plan(item, CHARS_A)
    assert backend.replace_inspection_plan(item, CHARS_A) == p1
    c = counts(backend, item)
    assert c["operations"] == len(ROUTING_A) and c["features"] == len(CHARS_A) and c["plans"] == 1


def test_changed_routing_replaces_the_old_one(backend):
    pn = f"TB-{RUN}-004"
    r1 = _release(make_draft(pn), backend)
    assert r1.ok, (r1.error, r1.readback_diff)
    r2 = _release(make_draft(pn, ROUTING_B, CHARS_B), backend)
    assert r2.ok, (r2.error, r2.readback_diff)
    assert r2.carbon_item_id == r1.carbon_item_id
    assert r2.carbon_make_method_id != r1.carbon_make_method_id  # new version, old one untouched
    rb = backend.read_back(r2.carbon_item_id)
    assert [o["seq"] for o in rb["operations"]] == [10, 20, 25, 40]
    assert [c["id"] for c in rb["characteristics"]] == ["C001", "C002"]
    assert rb["characteristics"][0]["plus"] == pytest.approx(0.05)
    assert rb["characteristics"][0]["sampling"]["samplingPlanType"] == "All"
    c = counts(backend, r2.carbon_item_id)
    assert c["methods"] == 2 and c["active_methods"] == 1
    assert c["plans"] == 2 and c["active_plans"] == 1
    with backend.tx():
        old = backend._q('SELECT "status" FROM "makeMethod" WHERE "id" = %s', (r1.carbon_make_method_id,))
        old_ops = backend._q('SELECT count(*) AS n FROM "methodOperation" WHERE "makeMethodId" = %s',
                             (r1.carbon_make_method_id,))
    assert old[0]["status"] == "Archived"
    assert old_ops[0]["n"] == len(ROUTING_A)  # archived version kept as it was released

    # Releasing B again changes nothing; releasing A again makes a third version.
    r3 = _release(make_draft(pn, ROUTING_B, CHARS_B), backend)
    assert r3.ok and counts(backend, r2.carbon_item_id) == c
    r4 = _release(make_draft(pn), backend)
    assert r4.ok, (r4.error, r4.readback_diff)
    assert counts(backend, r2.carbon_item_id)["methods"] == 3


def test_unapproved_draft_is_refused_and_writes_nothing(backend):
    d = make_draft(f"TB-{RUN}-005").model_copy(update={"status": DraftStatus.in_review})
    r = _release(d, backend)
    assert not r.ok and r.calls == 0 and "approved" in (r.error or "")


def test_script_stamped_approval_is_refused_and_writes_nothing(backend):
    """The P4 record: a script name as approver and no approval time. Refused before any write."""
    d = make_draft(f"TB-{RUN}-006").model_copy(update={"approved_by": "testbench/release_hero.py",
                                                         "approved_at": None})
    r = _release(d, backend)
    assert not r.ok and r.calls == 0
    assert "not a person" in (r.error or "") and "no approval time" in (r.error or "")


def test_100_releases(backend):
    """100 releases: new parts, identical re-releases and routing flips. Every one must read back exactly."""
    passed, failures = 0, []
    plan = []
    for i in range(100):
        pn = f"TB-{RUN}-L{i // 4:02d}"
        variant = (ROUTING_A, CHARS_A) if i % 4 in (0, 1) else (ROUTING_B, CHARS_B)
        plan.append((pn, *variant))
    items: dict[str, str] = {}
    times: list[float] = []
    t_all = time.perf_counter()
    for pn, ops, chars in plan:
        t0 = time.perf_counter()
        r = _release(make_draft(pn, ops, chars), backend)
        times.append(time.perf_counter() - t0)
        if r.ok and not r.readback_diff:
            passed += 1
            items[pn] = r.carbon_item_id
        else:
            failures.append((pn, r.error, r.readback_diff[:5]))
    total_s = time.perf_counter() - t_all
    times.sort()
    print(f"\nCARBON_DB_100: {passed}/100 releases passed")
    # One machine-readable line; docs/status/carbon_db.json is written from it.
    print("CARBON_DB_100_JSON " + json.dumps({
        "label": "DB test backend",
        "backend": "DbBackend (pg8000) against Carbon, self-hosted test instance",  # never a host name
        "passed": passed, "total": len(plan), "seconds_total": round(total_s, 2),
        "ms_median": round(1000 * times[len(times) // 2], 1),
        "ms_p95": round(1000 * times[int(len(times) * 0.95) - 1], 1),
        "ms_max": round(1000 * times[-1], 1),
        "mix": "25 parts x (new, identical re-release, routing change, identical re-release)",
    }))
    assert passed == 100, failures[:5]
    # Each part: A, A (no-op), B, B (no-op) -> exactly 2 versions, one Active, no duplicate rows.
    for pn, item in items.items():
        c = counts(backend, item)
        assert c["items"] == 1 and c["methods"] == 2 and c["active_methods"] == 1, (pn, c)
        assert c["operations"] == len(ROUTING_A) + len(ROUTING_B), (pn, c)
        assert c["plans"] == 2 and c["active_plans"] == 1, (pn, c)
        assert c["stock_lines"] == 2, (pn, c)  # one per make-method version


def test_queue_release_with_db_backend(backend, tmp_path):
    """The durable queue drives DbBackend the same way it drives HttpBackend."""
    from mfgr.carbon.queue import ReleaseQueue, release_via_queue

    q = ReleaseQueue(str(tmp_path / "q.sqlite"))
    d = make_draft(f"TB-{RUN}-006")
    r1 = release_via_queue(q, backend, d, SHOP)
    assert r1.ok, (r1.error, r1.readback_diff)
    c1 = counts(backend, r1.carbon_item_id)
    r2 = _release(d, backend)  # synchronous path sees it as already released
    assert r2.ok and counts(backend, r1.carbon_item_id) == c1
    assert r2.carbon_make_method_id == r1.carbon_make_method_id
    assert c1["stock_lines"] == 1  # the queue passes the draft, so the stock line and approval land too


# ---------- master data stays Carbon's (panel gaps G005, G016-G019) ----------

def _with_mapping(b, **update):
    """Swap the backend's mapping for one test; returns the old one to restore."""
    old = b.mapping
    b.mapping = old.model_copy(update=update)
    return old


def test_release_never_rewrites_work_center_rates(backend):
    """The ERP admin changed a rate in Carbon. A release keeps Carbon's value and reports it."""
    wc = backend.ensure_shop(SHOP)
    with backend.tx():
        backend._q('UPDATE "workCenter" SET "laborRate" = 99, "name" = %s WHERE "id" = %s',
                   ("Haas VF-2 (renamed by admin)", wc["T-VMC"]))
    old = _with_mapping(backend, work_centers={"T-VMC": wc["T-VMC"]})  # mapped by id, as an admin would
    try:
        r = _release(make_draft(f"TB-{RUN}-007"), backend)
        assert r.ok, (r.error, r.readback_diff)
        with backend.tx():
            row = backend._one('SELECT "name", "laborRate" FROM "workCenter" WHERE "id" = %s', (wc["T-VMC"],))
        assert row["name"] == "Haas VF-2 (renamed by admin)" and float(row["laborRate"]) == 99.0
        assert any("work center T-VMC" in w and "laborRate" in w and "Carbon kept" in w for w in r.warnings)
        assert any("work center T-VMC" in w and "name" in w for w in r.warnings)
    finally:
        backend.mapping = old
        with backend.tx():
            backend._q('UPDATE "workCenter" SET "laborRate" = 65, "name" = %s WHERE "id" = %s',
                       ("Test VMC", wc["T-VMC"]))


def test_missing_master_data_needs_opt_in(backend):
    from mfgr.carbon.db_backend import CarbonReleaseError

    extra = _wc(f"T-NEW-{RUN}", f"Test new cell {RUN}", f"T-P-NEW-{RUN}", f"Test new process {RUN}", "mill_3ax")
    shop = SHOP.model_copy(update={"work_centers": [*SHOP.work_centers, extra]})
    old = _with_mapping(backend, create_missing=False)
    try:
        with pytest.raises(CarbonReleaseError) as e:
            backend.ensure_shop(shop)
        assert f"T-NEW-{RUN}" in str(e.value) and f"T-P-NEW-{RUN}" in str(e.value)
        with backend.tx():
            n = backend._q("SELECT count(*) AS n FROM \"workCenter\" WHERE \"customFields\"->'mfgr'->>'id' = %s",
                           (extra.id,))[0]["n"]
        assert n == 0
        backend.mapping = backend.mapping.model_copy(update={"work_centers": {"T-SAW": "wc_not_there"}})
        with pytest.raises(CarbonReleaseError, match="does not exist"):
            backend.ensure_shop(SHOP)
    finally:
        backend.mapping = old


class _Rollback(Exception):
    pass


def test_location_must_be_explicit_when_ambiguous(backend):
    """With two locations a release refuses to pick one; the mapped one is used."""
    from mfgr.carbon.db_backend import CarbonReleaseError

    old = _with_mapping(backend, location_id=None)
    try:
        with pytest.raises(_Rollback):
            with backend.tx():
                second = backend._one(
                    'INSERT INTO "location" ("name", "addressLine1", "city", "postalCode", "timezone", '
                    '"companyId", "createdBy") VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING "id"',
                    ("Second site", "n/a", "n/a", "00000", "UTC", backend.company_id, backend.user_id))["id"]
                backend._location_id = None
                with pytest.raises(CarbonReleaseError, match="set location_id"):
                    backend._location()
                backend.mapping = backend.mapping.model_copy(update={"location_id": second})
                backend._location_id = None
                assert backend._location() == second
                raise _Rollback()  # the second site never exists outside this test
    finally:
        backend.mapping = old
        backend._location_id = None


def test_unmapped_stock_and_outside_processing_are_flagged_not_invented(backend):
    pn = f"TB-{RUN}-008"
    old = _with_mapping(backend, materials={}, outside={})
    try:
        r = _release(make_draft(pn), backend)
        assert r.ok, (r.error, r.readback_diff)
        rb = backend.read_back(r.carbon_item_id)
        assert rb["materials"] == []  # no item invented
        osp = next(o for o in rb["operations"] if o["seq"] == 35)
        assert osp["supplier_process_id"] is None and osp["lead_time_days"] is None  # never a silent 0
        assert any(f.startswith("stock line:") and "AL6061" in f for f in rb["flags"])
        assert any(f.startswith("op 35 outside processing") for f in rb["flags"])
        assert set(rb["flags"]) <= set(r.warnings)
        r2 = _release(make_draft(pn), backend)  # still idempotent, flags still reported
        assert r2.ok and r2.carbon_make_method_id == r.carbon_make_method_id
        assert set(rb["flags"]) <= set(r2.warnings)
    finally:
        backend.mapping = old
    # Once purchasing maps the supplier and the admin maps the material, the next release fills them in.
    r3 = _release(make_draft(pn), backend)
    assert r3.ok, (r3.error, r3.readback_diff)
    rb = backend.read_back(r3.carbon_item_id)
    assert len(rb["materials"]) == 1 and _not_drawing(rb["flags"]) == []


def _not_drawing(flags: list[str]) -> list[str]:
    """The flags other than the drawing one and the shop-floor ones these fixtures raise: their
    drawings have no sheet to review (so no AS9102 forms) and no balloons, and their hand-built
    routings were never planned (tools from the features only). tests/test_carbon_floor.py
    covers those flags on a drafted part."""
    from mfgr.carbon.floor import BALLOON_FLAG, FAI_FLAG, TOOLS_FLAG

    return [f for f in flags if not f.startswith(("drawing:", BALLOON_FLAG, FAI_FLAG, TOOLS_FLAG))]


def test_documents_attach_to_the_item(backend, tmp_path, monkeypatch):
    from mfgr.carbon import mapping as carbon_mapping

    monkeypatch.setattr(carbon_mapping, "drawing_review", lambda d: (True, "drawing checker passed"))
    if not (backend.storage_url and backend.service_key):
        pytest.skip("no Carbon storage URL/key on this machine")
    pdf, step = tmp_path / "d.pdf", tmp_path / "p.step"
    pdf.write_bytes(b"%PDF-1.4\n% test drawing\n")
    step.write_bytes(b"ISO-10303-21;\nHEADER;\nENDSEC;\nEND-ISO-10303-21;\n")
    d = make_draft(f"TB-{RUN}-009")
    d = _signed(d.model_copy(update={"drawing": d.drawing.model_copy(update={"pdf_path": str(pdf)}),
                                     "part": d.part.model_copy(update={"step_path": str(step)})}))
    r = _release(d, backend)
    assert r.ok, (r.error, r.readback_diff)
    docs = backend.read_back(r.carbon_item_id)["documents"]
    pn = d.part.part_number
    assert {k: v for k, v in docs.items() if k.endswith((".pdf", ".step")) and "_traveler" not in k} ==         {f"{pn}_revA_drawing.pdf": pdf.stat().st_size, f"{pn}_revA_model.step": step.stat().st_size}
    # the traveler goes on approval, the AS9102 forms with the reviewed drawing they number
    assert docs[f"{pn}_revA_traveler.pdf"] > 0 and docs[f"{pn}_revA_AS9102.xlsx"] > 0
    assert len(docs) == 4
    r2 = _release(d, backend)
    assert r2.ok and r2.carbon_make_method_id == r.carbon_make_method_id


def test_assembly_release_writes_bom_lines_and_fixtures_with_a_clean_read_back(backend):
    """The synthetic cart, renamed to this run's part numbers: one make method per built
    assembly, BOM lines tied to the op that consumes them, fixtures on their ops; a second
    release rolls the versions and still reads back clean."""
    from mfgr.assembly import bom_io, draft as D, example, release as R
    from mfgr.assembly.model import approval_hash as asm_hash

    pre = f"TB-{RUN}-A"
    ebom = bom_io.load_bom(example.bom_csv().replace("EX-", pre).encode(), "bom.csv")
    seq = json.loads(json.dumps(example.sequence()).replace("EX-", pre))
    shop = example.shop()
    d, seeds = D.draft_assembly("asm_tb", ebom, shop, {}, steps=bom_io.load_sequence(seq))
    D.refresh(d, shop, {}, seeds)
    for q in d.questions:
        q.status = "answered"
    d.status, d.approved_by, d.approved_at = "approved", "tb-approver", "2026-01-01T00:00:00+00:00"
    d.approval_sha256 = asm_hash(d)
    for _ in range(2):
        r = R.release(d, backend, shop)
        assert r.ok, r.error
        assert r.readback_diff == []
    root = d.mbom.root
    bb = backend.read_back_bom(r.items[root])
    assert len(bb["materials"]) == len(d.mbom.direct_lines(root))
    assert all(m["operation_seq"] is not None for m in bb["materials"])
    fixtures = {s: fs for a in r.methods for s, fs in backend.read_back_bom(r.items[a])["tools"].items()}
    assert fixtures, "the example's bonding fixture is on its op"
    with backend.tx():
        n = backend._one('SELECT count(*) AS n FROM "makeMethod" WHERE "itemId" = %s AND "status" = \'Active\'',
                         (r.items[root],))["n"]
    assert n == 1
