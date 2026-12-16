"""What a release writes for the shop floor: the setup sheet on each operation, its tools, its
steps (with the setup picture), the balloon-numbered inspection plan, and the traveler and
AS9102 forms as item files. On a real drafted part (examples/hero/pump_hub), over the API
mock and, when the test instance is reachable, straight into Carbon's tables, which must
read back the same."""

from __future__ import annotations

import hashlib
import importlib
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
HERO = ROOT / "examples" / "hero"

from mfgr.carbon import floor as fl  # noqa: E402
from mfgr.carbon import mapping as carbon_mapping  # noqa: E402
from mfgr.carbon.mapping import CarbonMapping  # noqa: E402
from mfgr.model import Draft, ShopConfig  # noqa: E402
from testbench.carbon_mock.fixtures import signed  # noqa: E402

BALLOON = re.compile(r'<g class="balloon" data-balloon="([^"]+)" data-characteristic-id="([^"]+)"')


# ---------------------------------------------------------------- a real drafted part


def test_shop() -> ShopConfig:
    """The seeded demo shop under test ids (T-F-*, processes T-P-F-*), so a release into the
    test instance creates its own work centers and never touches the demo shop's."""
    from mfgr.shopconf.store import seed_shop

    s = seed_shop()
    wid = lambda i: f"T-F-{i}"  # noqa: E731
    pid = lambda i: f"T-P-F-{i}"  # noqa: E731
    return s.model_copy(update={
        "name": "Test floor shop",
        "work_centers": [w.model_copy(update={"id": wid(w.id), "name": f"TB floor {w.name}", "process_id": pid(w.process_id),
                                              "process_name": f"TB floor {w.process_name}", "carbon_id": None})
                         for w in s.work_centers],
        "processes": [p.model_copy(update={"id": pid(p.id), "name": f"TB floor {p.name}", "carbon_id": None})
                      for p in s.processes],
        "finishes": [f.model_copy(update={"work_center_id": wid(f.work_center_id), "carbon_supplier_process_id": None})
                     for f in s.finishes],
    })


def renamed(d: Draft, pn: str) -> Draft:
    upd = {"part_number": pn}
    d = d.model_copy(update={
        "id": f"draft-{pn}", "part": d.part.model_copy(update=upd), "routing": d.routing.model_copy(update=upd),
        "inspection": d.inspection.model_copy(update=upd), "drawing": d.drawing.model_copy(update=upd)})
    return signed(d, by="J. Engineer")


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    """(draft, shop): pump_hub through geometry -> routing -> plan -> drawing on the test shop,
    signed. Two checks are moved to the first machining op (one of them a go/no-go gauge), as
    an engineer would, so the op has in-process check steps of both types."""
    pytest.importorskip("build123d")
    from build123d import export_step

    from mfgr.drawing import draft_drawing
    from mfgr.geometry import analyze
    from mfgr.inspection import draft_plan
    from mfgr.model import DraftStatus
    from mfgr.pipeline import part_from_meta
    from mfgr.routing import draft_routing

    tmp = tmp_path_factory.mktemp("hub")
    sys.path.insert(0, str(HERO))
    try:
        shape = importlib.import_module("pump_hub").build()
    finally:
        sys.path.remove(str(HERO))
    step = tmp / "pump_hub.step"
    export_step(shape, str(step))
    meta = json.loads((HERO / "pump_hub.meta.json").read_text(encoding="utf-8"))
    part = part_from_meta(meta, str(step)).model_copy(update={"part_number": "TB-FLOOR-HUB"})
    shop = test_shop()
    geo = analyze(str(step), str(tmp))
    assert geo.glb_path and Path(geo.glb_path).is_file()
    routing = draft_routing(part, geo, shop)
    kinds = {w.id: w.kind for w in shop.work_centers}
    first = next(o for o in routing.operations if kinds[o.work_center_id] in fl.MACHINING_KINDS)
    plan = draft_plan(part, geo, routing)
    chars = list(plan.characteristics)
    meas = [i for i, c in enumerate(chars) if not fl.is_attribute(c)]
    assert len(meas) >= 2
    i, j = meas[0], meas[1]
    chars[i] = chars[i].model_copy(update={"operation_seq": first.seq})
    chars[j] = chars[j].model_copy(update={"operation_seq": first.seq, "gauge": "go/no-go gauge"})
    chars = [chars[i], chars[j]] + [c for k, c in enumerate(chars) if k not in (i, j)]  # first in the plan
    plan = plan.model_copy(update={"characteristics": chars})
    dwg = draft_drawing(part, str(step), geo, plan, str(tmp), notes=meta.get("notes"))
    d = Draft(id="draft-TB-FLOOR-HUB", part=part, geometry=geo, routing=routing, inspection=plan, drawing=dwg,
              status=DraftStatus.approved, approved_by="J. Engineer", approved_at="2026-11-28T12:00:00Z")
    return signed(d, by="J. Engineer"), shop


def sheet_balloons(svg_path: str) -> list[tuple[str, list[str]]]:
    """[(number printed in the balloon, its characteristic ids)] read from the SVG. One
    callout's characteristics share a range balloon ("12-13": C004 is 12, C005 is 13)."""
    return [(no, ids.split()) for no, ids in BALLOON.findall(Path(svg_path).read_text(encoding="utf-8"))]


def assert_sheet_numbers(on_sheet: list[tuple[str, list[str]]], label: dict[str, str]) -> None:
    """Every balloon on the sheet carries the Carbon labels of its characteristics: balloon N
    is label N; a range balloon a-b is labels a..b, one per characteristic."""
    for no, ids in on_sheet:
        if "-" in no:
            a, b = (int(x) for x in no.split("-"))
            assert sorted(int(label[i]) for i in ids) == list(range(a, b + 1)), (no, ids, [label[i] for i in ids])
        else:
            assert [label[i] for i in ids] == [no], (no, ids, [label[i] for i in ids])


def projection(rb: dict) -> dict:
    """The floor part of a read-back, in the terms both backends share (no Carbon ids)."""
    ops = {}
    for o in rb["operations"]:
        f = o.get("floor") or {}
        rec = f.get("record") or {}
        ops[o["seq"]] = {
            "text": fl.doc_text(f.get("work_instruction")),
            "tools": sorted(rec.get("tools") or {}), "missing": sorted(rec.get("missing_tools") or []),
            "tool_lines": len(f.get("tools") or []),
            "steps": [(s["name"], s["type"], s["min"], s["max"], fl.doc_text(s["description"]),
                       [str(x["image_path"] or "").split("/")[-1] for x in s["slides"]]) for s in f.get("steps") or []],
        }
    chars = sorted((c["id"], c["description"], c.get("type")) for c in rb["characteristics"])  # id: Carbon's label
    return {"ops": ops, "characteristics": chars}


# ---------------------------------------------------------------- pure


def test_balloon_n_on_the_sheet_is_label_n(hub):
    d, _ = hub
    on_sheet = sheet_balloons(d.drawing.svg_path)
    assert on_sheet, "the sheet has balloons"
    assert_sheet_numbers(on_sheet, fl.char_labels(d))
    # and the flag names every characteristic the sheet does not balloon
    drawn = {i for _, ids in on_sheet for i in ids}
    unballooned = [c.id for c in d.inspection.characteristics if c.id not in drawn]
    flags = fl.balloon_flags(d)
    assert (flags == []) == (unballooned == [])
    assert all(cid in flags[0] for cid in unballooned)


def test_view_has_a_setup_sheet_per_machining_op(hub):
    d, shop = hub
    view = fl.floor_view(d, shop, CarbonMapping())
    kinds = {w.id: w.kind for w in shop.work_centers}
    machining = [o for o in d.routing.operations if kinds[o.work_center_id] in fl.MACHINING_KINDS]
    assert machining
    for n, op in enumerate(machining, start=1):
        v = view.ops[op.seq]
        assert v.blocks[0] == ("h", f"Setup sheet, op {op.seq}")
        assert f"Setup {n} of {len(machining)}" in v.text and "Workholding:" in v.text
        assert v.steps[0].type == "Task" and v.steps[0].name.startswith(f"Setup {n}: ")
        assert v.tools, f"op {op.seq} names its tools"
        if v.setup is not None and v.setup.faces:
            assert v.image == fl.setup_image_name(d, op.seq) and v.steps[0].image == v.image
    first = view.ops[machining[0].seq]
    types = {s.type for s in first.steps[1:]}
    assert {"Checkbox", "Measurement"} <= types, [(s.name, s.type) for s in first.steps]
    gauge = next(s for s in first.steps if s.type == "Checkbox")
    assert gauge.min is None and gauge.max is None and "pass/fail" in gauge.description
    meas = next(s for s in first.steps if s.type == "Measurement")
    assert meas.min is not None and meas.max is not None and meas.min <= meas.max
    # no machining op is planned without its stock-removal tools (the planner's own list)
    assert not any("changed after drafting" in f for f in view.flags), view.flags
    # unmapped tools: one flag naming them, nothing invented
    unmapped = [f for f in view.flags if f.startswith(fl.TOOLS_FLAG)]
    assert len(unmapped) == 1 and "not mapped" in unmapped[0]
    assert all(r is None for o in view.ops.values() for r in o.tools.values())


def test_planned_tools_cover_the_feature_tools(hub):
    """The planner's tool list per op holds every tool its features call for
    (physics.feature_tools is the planner's own per-feature rule)."""
    from mfgr.routing.physics import feature_tools

    d, shop = hub
    planned = fl._planned(d, shop)
    kinds = {w.id: w.kind for w in shop.work_centers}
    by_id = {f.id: f for f in d.geometry.features}
    checked = 0
    for op in d.routing.operations:
        if kinds[op.work_center_id] not in fl.MACHINING_KINDS:
            continue
        assert op.seq in planned, f"op {op.seq} matches a planned op"
        want = set().union(*[feature_tools(d.geometry, by_id[f], kinds[op.work_center_id] == "lathe")
                             for f in op.feature_ids if f in by_id] or [set()])
        assert want <= set(planned[op.seq][1].tools)
        checked += 1
    assert checked


def test_files_are_byte_stable(hub, tmp_path):
    d, shop = hub
    a = fl.floor_files(d, shop, CarbonMapping(), tmp_path / "a")
    fl._VIEWS.clear()
    b = fl.floor_files(d, shop, CarbonMapping(), tmp_path / "b")
    assert sorted(a) == sorted(b)
    names = sorted(a)
    assert fl.traveler_name(d) in names and any(n.endswith("_setup.png") for n in names)
    assert fl.fai_name(d) in names  # pump_hub passes drawing review, so FAI emits too and must be byte-stable
    for n in names:
        assert Path(a[n]).read_bytes() == Path(b[n]).read_bytes(), n
    png = Path(a[next(n for n in names if n.endswith(".png"))]).read_bytes()
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 2000


def test_traveler_and_fai_gates(hub, monkeypatch):
    d, shop = hub
    monkeypatch.setattr(carbon_mapping, "drawing_review", lambda _d: (False, "drawing review withheld"))
    fl._VIEWS.clear()
    v = fl.floor_view(d, shop)
    assert v.traveler_ok and not v.fai_ok
    assert [f for f in v.flags if f.startswith(fl.FAI_FLAG)] and not [f for f in v.flags if f.startswith(fl.TRAVELER_FLAG)]
    monkeypatch.undo()
    fl._VIEWS.clear()
    v = fl.floor_view(d, shop)
    assert v.traveler_ok and v.fai_ok and fl.fai_name(d) in v.files
    assert not [f for f in v.flags if f.startswith((fl.FAI_FLAG, fl.TRAVELER_FLAG))]
    unsigned = d.model_copy(update={"approved_by": None})
    fl._VIEWS.clear()
    v = fl.floor_view(unsigned, shop)
    assert not v.traveler_ok and not v.fai_ok and fl.traveler_name(d) not in v.files
    assert [f for f in v.flags if f.startswith(fl.TRAVELER_FLAG)]
    fl._VIEWS.clear()


def test_tool_matching_by_shop_row():
    from mfgr.model import ShopTool

    shop = ShopConfig(name="s", work_centers=[], materials=[], tools=[ShopTool(id="T1", kind="drill", diameter_mm=6.8, carbon_item="DR-6.8"),
                                       ShopTool(id="T2", kind="face_mill", diameter_mm=50, carbon_item="FM-50"),
                                       ShopTool(id="T3", kind="tap", diameter_mm=8.0)])
    m = CarbonMapping(tools={"T3": "TAP-M8", "spot": "SPOT-90"})
    assert fl.tool_item("drill_6.80", shop, m) == "DR-6.8"
    assert fl.tool_item("drill_6.60", shop, m) is None  # another size is another tool
    assert fl.tool_item("face_mill", shop, m) == "FM-50"  # unsized keys match on kind
    assert fl.tool_item("tap_8.0", shop, m) == "TAP-M8"  # the mapping file by shop row id
    assert fl.tool_item("spot", shop, m) == "SPOT-90"  # the mapping file by tool key
    assert fl.tool_item("em_6.0", shop, m) is None


def test_shop_tools_validate_and_round_trip_csv():
    from mfgr.model import ShopTool
    from mfgr.shopconf import csvio
    from mfgr.shopconf.store import demo_tools, seed_shop
    from mfgr.shopconf.validate import problems, with_section

    s = seed_shop()
    assert s.tools == demo_tools() and all(t.carbon_item is None for t in s.tools)
    assert [p for p in problems(s) if p["section"] == "tools"] == []
    bad = s.model_copy(update={"tools": [ShopTool(id="X", kind="drill"), ShopTool(id="X", kind="spot"),
                                         ShopTool(id="Y", kind="em", diameter_mm=-1)]})
    msgs = {(p["row"], p["field"]) for p in problems(bad) if p["section"] == "tools"}
    assert {("X", "diameter_mm"), ("X", "id"), ("Y", "diameter_mm")} <= msgs
    text = csvio.export_csv(s, "tools")
    rows, probs = csvio.import_csv(s, "tools", text, "replace")
    assert probs == [] and with_section(s, "tools", rows).tools == s.tools
    rows, probs = csvio.import_csv(s, "tools", "id,name,kind,diameter_mm,carbon_item\nT-DR6.8,Drill 6.8,drill,6.8,DR68\n")
    assert probs == [] and next(t for t in rows if t.id == "T-DR6.8").carbon_item == "DR68" and len(rows) == len(s.tools)


# ---------------------------------------------------------------- over the API (mock)


@pytest.fixture
def srv():
    from testbench.carbon_mock.app import MockConfig
    from testbench.carbon_mock.server import serve

    with serve(MockConfig(window_s=1.0)) as s:
        yield s


def _tool_mapping(view, readable) -> tuple[dict[str, str], str]:
    """Map every tool the view names but one (the last) to ``readable(i)``."""
    keys = sorted({k for o in view.ops.values() for k in o.tools})
    assert len(keys) >= 2
    return {k: readable(i) for i, k in enumerate(keys[:-1])}, keys[-1]


def _files(srv, item_id: str) -> dict[str, bytes]:
    co = srv.state.company(srv.company)
    return {k.rsplit("/", 1)[1]: co.blobs.get(k) for k in co.files if f"/parts/{item_id}/" in k}


def _writes(srv) -> int:
    return sum(n for op, n in srv.state.applied.items() if not op.split("/")[1].startswith("get"))


@pytest.fixture(scope="module")
def api_release(hub, tmp_path_factory):
    """The hub released over the API mock with all its tools mapped but one, the drawing
    passed review: server, backend, queue, release result, read-back, tool items, view."""
    from mfgr.carbon.queue import ReleaseQueue, release_via_queue
    from testbench.carbon_mock.app import MockConfig
    from testbench.carbon_mock.harness import fast_backend
    from testbench.carbon_mock.server import serve

    d, shop = hub
    with pytest.MonkeyPatch.context() as mp, serve(MockConfig(window_s=1.0)) as srv:
        mp.setattr(carbon_mapping, "drawing_review", lambda d: (True, "drawing checker passed"))
        fl._VIEWS.clear()
        tools, unmapped = _tool_mapping(fl.floor_view(d, shop, CarbonMapping()), lambda i: f"TB-TOOL-{i}")
        item_of = {r: srv.state.seed_tool(srv.company, r) for r in tools.values()}
        srv.state.seed_tool(srv.company, "TB-TOOL-OLD", active=False)
        q = ReleaseQueue(str(tmp_path_factory.mktemp("q") / "q.sqlite"))
        with fast_backend(srv, mapping=CarbonMapping(create_missing=True, tools=tools)) as be:
            r = release_via_queue(q, be, d, shop)
            assert r.ok, (r.error, r.readback_diff)
            yield {"srv": srv, "be": be, "q": q, "r": r, "rb": be.read_back(r.carbon_item_id), "item_of": item_of,
                   "unmapped": unmapped, "view": fl.floor_view(d, shop, be.mapping)}
    fl._VIEWS.clear()


def test_release_over_the_api(hub, api_release):
    d, shop = hub
    a = api_release
    srv, be, r, rb, view = a["srv"], a["be"], a["r"], a["rb"], a["view"]
    assert r.readback_diff == []
    # setup sheet, tools and steps, op by op
    for o in rb["operations"]:
        want = view.ops[o["seq"]]
        f = o["floor"]
        assert fl.doc_text(f["work_instruction"]) == want.text
        have = sorted(t["tool_id"] for t in f["tools"])
        assert have == sorted(a["item_of"][x] for x in want.tools.values() if x)
        assert all(t["quantity"] == 1 for t in f["tools"])
        assert [s["name"] for s in f["steps"]] == [s.name for s in want.steps]
        for s, w in zip(f["steps"], want.steps):
            assert s["type"] == w.type
            if w.image:
                [slide] = s["slides"]
                assert slide["image_path"].endswith("/" + w.image)
    assert any(w.startswith(fl.TOOLS_FLAG) and fl.tool_name(a["unmapped"]) in w for w in r.warnings), r.warnings

    # the plan: balloon N on the sheet is label N; the type and the engineer's wording
    on_sheet = sheet_balloons(d.drawing.svg_path)
    labels = fl.char_labels(d)
    by_label = {c["id"]: c for c in rb["characteristics"]}  # read-back id = Carbon's label
    assert len(by_label) == len(d.inspection.characteristics)
    for c in d.inspection.characteristics:
        row = by_label[labels[c.id]]
        assert row["description"] == fl.feature_description(c) and row["type"] == fl.feature_type(c)
    # ... and the row labelled N in Carbon is the characteristic balloon N points at on the sheet
    assert_sheet_numbers(on_sheet, labels)

    # item files: setup pictures, traveler, AS9102 (the drawing passed review)
    files = _files(srv, r.carbon_item_id)
    for name in view.files:
        assert files.get(name), name
    local = fl.floor_files(d, shop, be.mapping)
    assert files[fl.traveler_name(d)] == Path(local[fl.traveler_name(d)]).read_bytes()
    assert files[fl.fai_name(d)][:2] == b"PK"


def test_re_release_writes_nothing(hub, api_release):
    from mfgr.carbon.queue import release_via_queue

    d, shop = hub
    a = api_release
    srv, be, q = a["srv"], a["be"], a["q"]
    uploads, writes = be.uploads, _writes(srv)
    r2 = release_via_queue(q, be, d, shop)
    assert r2.ok and q.latest_for_draft(d.id).unchanged
    assert be.uploads == uploads and _writes(srv) == writes, srv.state.applied
    assert projection(be.read_back(a["r"].carbon_item_id)) == projection(a["rb"])


def test_a_step_removed_in_carbon_is_a_difference(hub, api_release):
    from mfgr.carbon.release import diff

    d, shop = hub
    a = api_release
    srv, be, q = a["srv"], a["be"], a["q"]
    co = srv.state.company(srv.company)
    op_ids = set(be.read_back(a["r"].carbon_item_id)["operation_ids"])
    sid, row = next((k, v) for k, v in co.op_steps.items() if v["type"] == "Checkbox" and v["operationId"] in op_ids)
    wc_map = q.steps(q.latest_for_draft(d.id).release_id)[0]["output"]
    try:
        del co.op_steps[sid]
        assert any("missing in Carbon" in x for x in diff(d, be.read_back(a["r"].carbon_item_id), wc_map, shop))
    finally:
        co.op_steps[sid] = row


def test_resumed_release_finds_the_item_for_the_setup_pictures(hub, srv, tmp_path):
    """A release stopped after its documents are attached is resumed from the queue on a fresh
    backend, which skips attach_documents: the setup slides still name the item's files."""
    from mfgr.carbon.queue import ReleaseQueue, release_via_queue
    from testbench.carbon_mock.harness import fast_backend

    d, shop = hub
    d = renamed(d, "TB-FLOOR-HUB3")
    fl._VIEWS.clear()
    q = ReleaseQueue(str(tmp_path / "q.sqlite"))
    with fast_backend(srv, mapping=CarbonMapping(create_missing=True)) as be:
        def stop(*_a, **_k):
            raise RuntimeError("worker stopped")

        be.read_back = stop  # check_current, the step after attach_documents, dies
        try:
            r0 = release_via_queue(q, be, d, shop)
        except Exception:  # noqa: BLE001 - a stopped worker; the queue keeps its steps
            r0 = None
        assert r0 is None or not r0.ok
    st = q.latest_for_draft(d.id)
    assert st is not None and "attach_documents" in {s["name"] for s in q.steps(st.release_id)}
    if st.state == "failed":
        q.retry(st.release_id)
    with fast_backend(srv, mapping=CarbonMapping(create_missing=True)) as be2:
        r = release_via_queue(q, be2, release_id=st.release_id)
        assert r.ok, (r.error, r.readback_diff)
        view = fl.floor_view(d, shop, be2.mapping)
        rb = be2.read_back(r.carbon_item_id)
    images = [s for o in rb["operations"] for s in o["floor"]["steps"] if s["slides"]]
    want = [s for o in view.ops.values() for s in o.steps if s.image]
    assert want and len(images) == len(want)
    assert all(s["slides"][0]["image_path"].startswith(f"{srv.company}/parts/{r.carbon_item_id}/") for s in images)
    fl._VIEWS.clear()


def test_new_version_keeps_and_updates_the_floor(hub, srv, tmp_path):
    """A changed draft makes a new make-method version (Carbon copies the tools and steps):
    the release edits the copy to match and removes only the steps it wrote."""
    from mfgr.carbon.queue import ReleaseQueue, release_via_queue
    from testbench.carbon_mock.harness import fast_backend

    d, shop = hub
    d = renamed(d, "TB-FLOOR-HUB2")
    fl._VIEWS.clear()
    tools, _ = _tool_mapping(fl.floor_view(d, shop, CarbonMapping()), lambda i: f"TB-TOOL-{i}")
    for t in tools.values():
        srv.state.seed_tool(srv.company, t)
    q = ReleaseQueue(str(tmp_path / "q.sqlite"))
    own = "Shop" + chr(39) + "s own check"
    with fast_backend(srv, mapping=CarbonMapping(create_missing=True, tools=tools)) as be:
        r = release_via_queue(q, be, d, shop)
        assert r.ok, (r.error, r.readback_diff)
        co = srv.state.company(srv.company)
        first_seq = d.inspection.characteristics[0].operation_seq
        op_id = next(o["id"] for o in co.ops.values()
                     if o["makeMethodId"] == r.carbon_make_method_id and int(o["order"]) == first_seq)
        with srv.state.lock:  # a step the shop added in Carbon itself
            co.op_steps["mos_own"] = {"id": "mos_own", "operationId": op_id, "name": own, "type": "Task",
                                      "description": {}, "minValue": None, "maxValue": None, "sortOrder": 99,
                                      "required": False, "_seq": 10 ** 9}
        chars = list(d.inspection.characteristics)
        chars[0] = chars[0].model_copy(update={"operation_seq": None})  # one check leaves the op
        d2 = signed(d.model_copy(update={"inspection": d.inspection.model_copy(update={"characteristics": chars})}),
                    by="J. Engineer")
        r2 = release_via_queue(q, be, d2, shop)
        assert r2.ok, (r2.error, r2.readback_diff)
        assert r2.carbon_make_method_id != r.carbon_make_method_id
        rb = be.read_back(r2.carbon_item_id)
        op = next(o for o in rb["operations"] if o["seq"] == first_seq)
        names = [s["name"] for s in op["floor"]["steps"]]
        want = [s.name for s in fl.floor_view(d2, shop, be.mapping).ops[first_seq].steps]
        assert own in names and [n for n in names if n != own] == want
    fl._VIEWS.clear()


# ---------------------------------------------------------------- straight into Carbon (test instance)

from test_carbon_db_release import RUN, backend  # noqa: E402,F401  (the test instance fixture and run tag)


def _remove_own_records(b) -> None:
    """This test's part and tool items, then the test shop's work centers and processes that
    no operation uses any more (T-F-*, T-P-F-*). Nothing else is touched."""
    import test_carbon_db_release as dbt

    cleanup = dbt._cleanup_module()
    for prefix in (f"TB-{RUN}-F", f"TB-{RUN}-T"):
        cleanup.cleanup(b, prefix, shared=False)
    tag = "\"customFields\"->'mfgr'->>'id'"
    with b.tx():
        b._q(f'DELETE FROM "workCenter" w WHERE w."companyId" = %s AND w.{tag} LIKE %s AND NOT EXISTS '
             '(SELECT 1 FROM "methodOperation" o WHERE o."workCenterId" = w."id")', (b.company_id, "T-F-%"))
        b._q(f'DELETE FROM "process" p WHERE p."companyId" = %s AND p.{tag} LIKE %s AND NOT EXISTS '
             '(SELECT 1 FROM "methodOperation" o WHERE o."processId" = p."id")', (b.company_id, "T-P-F-%"))


def test_db_release_reads_back_like_the_api(hub, api_release, backend):  # noqa: F811
    """Parity: the same draft released into the test instance's tables reads back the same
    setup sheets, tool keys, steps, files and plan as over the API, and a second release
    changes nothing."""
    from mfgr.carbon.release import release

    b = backend
    d, shop = hub
    pn = f"TB-{RUN}-F01"
    d = renamed(d, pn)
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(carbon_mapping, "drawing_review", lambda d: (True, "drawing checker passed"))
            fl._VIEWS.clear()
            tools, _ = _tool_mapping(fl.floor_view(d, shop, CarbonMapping()), lambda i: f"TB-{RUN}-T{i}")
            with b.tx():  # the shop's tool crib (an admin's records): items of type Tool, with their tool rows
                for t in tools.values():
                    b._q('INSERT INTO "item" ("readableId", "name", "type", "replenishmentSystem", '
                         '"defaultMethodType", "itemTrackingType", "unitOfMeasureCode", "active", "companyId", '
                         '"createdBy") VALUES '
                         "(%s, %s, 'Tool', 'Buy', 'Pull from Inventory', 'Inventory', 'EA', true, %s, %s)",
                         (t, f"test tool {t}", b.company_id, b.user_id))
                    b._q('INSERT INTO "tool" ("id", "companyId", "createdBy") VALUES (%s, %s, %s)',
                         (t, b.company_id, b.user_id))
            saved = b.mapping
            b.mapping = CarbonMapping(create_missing=True, tools=tools)
            try:
                r = release(d, b, shop=shop)
                assert r.ok, (r.error, r.readback_diff)
                assert r.readback_diff == []
                rb = b.read_back(r.carbon_item_id)
                got = projection(rb)
                r2 = release(d, b, shop=shop)
                assert r2.ok and r2.carbon_make_method_id == r.carbon_make_method_id and r2.readback_diff == []
                assert projection(b.read_back(r.carbon_item_id)) == got
            finally:
                b.mapping = saved
                fl._VIEWS.clear()
        want = projection(api_release["rb"])

        def swap(x: str) -> str:  # the API run's part number and tool items -> this run's
            return re.sub(r"TB-TOOL-(\d+)", rf"TB-{RUN}-T\1", x.replace("TB-FLOOR-HUB", pn))

        assert got["characteristics"] == want["characteristics"]
        assert sorted(got["ops"]) == sorted(want["ops"])
        for seq, w in want["ops"].items():
            g = got["ops"][seq]
            assert g["text"] == swap(w["text"]), seq
            assert (g["tools"], g["missing"], g["tool_lines"]) == (w["tools"], w["missing"], w["tool_lines"]), seq
            assert [s[:5] for s in g["steps"]] == [s[:5] for s in w["steps"]], seq
            assert [s[5] for s in g["steps"]] == [[swap(x) for x in s[5]] for s in w["steps"]], seq
        docs = rb["documents"]
        base = fl.file_base(d)
        assert f"{base}_traveler.pdf" in docs and f"{base}_AS9102.xlsx" in docs
        assert any(n.endswith("_setup.png") for n in docs)
    finally:
        _remove_own_records(b)


def test_hashes_are_independent_of_paths(hub, tmp_path):
    """A setup picture is the same bytes wherever it is written (so the ETag check skips it)."""
    d, shop = hub
    fl._VIEWS.clear()
    a = fl.floor_files(d, shop, None, tmp_path / "x")
    png = next(n for n in a if n.endswith(".png"))
    h1 = hashlib.md5(Path(a[png]).read_bytes()).hexdigest()
    fl._VIEWS.clear()
    b = fl.floor_files(d, shop, None, tmp_path / "y" / "z")
    assert hashlib.md5(Path(b[png]).read_bytes()).hexdigest() == h1
