"""HTTP backend parity with the DB backend: stock line, outside-processing terms, the approval
record and documents, over the API (against the Carbon mock over real HTTP)."""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from mfgr.carbon import mapping as carbon_mapping  # noqa: E402
from mfgr.carbon.floor import BALLOON_FLAG, FAI_FLAG, TOOLS_FLAG  # noqa: E402
from mfgr.carbon.mapping import DRAWING_FLAG, STOCK_FLAG, CarbonMapping, OutsideProcess, approval_record  # noqa: E402
from mfgr.carbon.queue import ReleaseQueue, release_via_queue  # noqa: E402
from mfgr.carbon.release import release  # noqa: E402
from testbench.carbon_mock.app import MockConfig  # noqa: E402
from testbench.carbon_mock.fixtures import draft, shop, signed  # noqa: E402
from testbench.carbon_mock.harness import fast_backend  # noqa: E402
from testbench.carbon_mock.server import serve  # noqa: E402


@pytest.fixture
def srv():
    with serve(MockConfig(window_s=1.0)) as s:
        yield s


@pytest.fixture
def q(tmp_path):
    return ReleaseQueue(str(tmp_path / "q.sqlite"))


def _process(srv, name: str) -> str:
    return next(p["id"] for p in srv.state.company(srv.company).processes.values() if p["name"] == name)


def _active_mm(srv, pn: str) -> dict:
    co = srv.state.company(srv.company)
    ids = {i["id"] for i in co.items.values() if i["readableId"] == pn}
    return next(m for m in co.methods.values() if m["itemId"] in ids and m["status"] == "Active")


def _ops(srv, mm_id: str) -> list[dict]:
    co = srv.state.company(srv.company)
    return sorted((o for o in co.ops.values() if o["makeMethodId"] == mm_id), key=lambda o: o["order"])


def _lines(srv, mm_id: str) -> list[dict]:
    return [m for m in srv.state.company(srv.company).materials.values() if m["makeMethodId"] == mm_id]


def _mapped(srv, **outside) -> CarbonMapping:
    mat = srv.state.seed_material(srv.company, "TB-AL6061-PLATE", uom="EA")
    assert mat
    sp = srv.state.seed_supplier_process(srv.company, _process(srv, "Anodizing"), lead_time=7, minimum_cost=50)
    terms = {"supplier_process_id": sp, "unit_cost": 4.5, **outside}
    return CarbonMapping(materials={"AL6061": "TB-AL6061-PLATE"}, outside={"wc_anod": OutsideProcess(**terms)})


def test_unmapped_release_flags_stock_and_outside_terms(srv, q):
    d = draft("TP-2001")
    with fast_backend(srv, mapping=CarbonMapping()) as be:
        r = release_via_queue(q, be, d, shop())
    assert r.ok, (r.error, r.readback_diff)
    mm = _active_mm(srv, "TP-2001")
    assert _lines(srv, mm["id"]) == []
    assert any(w.startswith(STOCK_FLAG) and "not mapped" in w for w in r.warnings)
    assert any(w.startswith("op 60 outside processing") and "Carbon shows 0" in w for w in r.warnings)
    osp = _ops(srv, mm["id"])[-1]
    assert osp["operationSupplierProcessId"] is None and osp["operationLeadTime"] == 0
    rec = _ops(srv, mm["id"])[0]["customFields"]["mfgr"]["release"]
    assert rec["approval"] == approval_record(d) and rec["flags"] and rec["mapping"]["material"] is None


def test_stock_line_osp_terms_and_approval_record(srv, q):
    d = draft("TP-2002")
    mapping = _mapped(srv)
    with fast_backend(srv, mapping=mapping) as be:
        r = release_via_queue(q, be, d, shop())
        assert r.ok, (r.error, r.readback_diff)
        mm = _active_mm(srv, "TP-2002")
        lines = _lines(srv, mm["id"])
        assert len(lines) == 1
        line = lines[0]
        assert line["itemType"] == "Material" and line["methodType"] == "Pull from Inventory"
        assert line["quantity"] == 1.0 and line["unitOfMeasureCode"] == "EA"
        assert line["customFields"]["mfgr"] == {"stock": True, "material_code": "AL6061", "kind": "plate",
                                                "size_mm": [125.0, 65.0, 25.0]}
        osp = _ops(srv, mm["id"])[-1]
        assert osp["operationType"] == "Outside Processing"
        assert (osp["operationSupplierProcessId"], osp["operationLeadTime"], osp["operationMinimumCost"],
                osp["operationUnitCost"]) == (mapping.outside["wc_anod"].supplier_process_id, 7, 50, 4.5)
        rec = _ops(srv, mm["id"])[0]["customFields"]["mfgr"]["release"]
        # the fixture's drawing has no sheet on disk to review: held back, and flagged as such
        # the fixture's drawing has no balloons and no sheet (so no AS9102 forms), and its
        # hand-built ops were never planned: those floor flags are covered in test_carbon_floor
        floor = (BALLOON_FLAG, FAI_FLAG, TOOLS_FLAG)
        assert rec["approval"] == approval_record(d)
        assert [f[:len(DRAWING_FLAG)] for f in rec["flags"] if not f.startswith(floor)] == [DRAWING_FLAG]
        assert rec["mapping"]["material"] == "TB-AL6061-PLATE"
        assert not [w for w in r.warnings if w.startswith(STOCK_FLAG) or "outside processing" in w]

        # identical re-release: no writes at all
        before = dict(srv.mock.state.applied)
        r2 = release_via_queue(q, be, d, shop())
        assert r2.ok and q.latest_for_draft(d.id).unchanged
        after = srv.mock.state.applied
        assert {k for k in after if after[k] != before.get(k, 0) and not k.split("/")[1].startswith("get")} == set()

    # purchasing drops the supplier mapping: a new version, the stale terms are not carried over
    with fast_backend(srv, mapping=mapping.model_copy(update={"outside": {}})) as be:
        r3 = release_via_queue(q, be, d, shop())
    assert r3.ok, (r3.error, r3.readback_diff)
    mm3 = _active_mm(srv, "TP-2002")
    assert mm3["id"] != mm["id"]
    osp3 = _ops(srv, mm3["id"])[-1]
    assert osp3["operationSupplierProcessId"] is None and osp3["operationLeadTime"] == 0
    assert len(_lines(srv, mm3["id"])) == 1
    assert srv.state.problems(srv.company) == []


def test_material_unit_and_lookup_problems_are_flagged(srv, q):
    srv.state.seed_material(srv.company, "TB-AL-ODD", uom="BOX")
    srv.state.seed_material(srv.company, "TB-AL-TWO", uom="EA", revision="1")
    srv.state.seed_material(srv.company, "TB-AL-TWO", uom="EA", revision="2")
    for pn, readable, words in (("TP-2003", "TB-AL-ODD", "counted in 'BOX'"),
                                ("TP-2004", "TB-AL-TWO", "map one revision"),
                                ("TP-2005", "TB-NOPE", "is not an active Material item")):
        with fast_backend(srv, mapping=CarbonMapping(materials={"AL6061": readable})) as be:
            r = release_via_queue(q, be, draft(pn), shop())
        assert r.ok, (pn, r.error, r.readback_diff)
        assert any(w.startswith(STOCK_FLAG) and words in w for w in r.warnings), (pn, r.warnings)
        assert _lines(srv, _active_mm(srv, pn)["id"]) == []
    with fast_backend(srv, mapping=CarbonMapping(materials={"AL6061": "TB-AL-TWO.2"})) as be:
        r = release_via_queue(q, be, draft("TP-2006"), shop())
    assert r.ok and len(_lines(srv, _active_mm(srv, "TP-2006")["id"])) == 1


def _with_files(d, tmp_path: Path, pdf: bytes = b"%PDF-1.7 drawing"):
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "d.pdf").write_bytes(pdf)
    (tmp_path / "d.dxf").write_bytes(b"0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n")
    (tmp_path / "p.step").write_bytes(b"ISO-10303-21;\nEND-ISO-10303-21;\n")
    return signed(d.model_copy(update={  # new file paths are new content: signed again
        "drawing": d.drawing.model_copy(update={"pdf_path": str(tmp_path / "d.pdf"),
                                                "dxf_path": str(tmp_path / "d.dxf")}),
        "part": d.part.model_copy(update={"step_path": str(tmp_path / "p.step")})}), by="J. Engineer")


@pytest.fixture
def reviewed(monkeypatch):
    """The drawing passed review (the checker itself is tested in tests/test_drawing_lint*)."""
    monkeypatch.setattr(carbon_mapping, "drawing_review", lambda d: (True, "drawing checker passed"))


def test_unreviewed_drawing_is_not_attached_and_is_flagged(srv, q, tmp_path):
    d = _with_files(draft("TP-2009"), tmp_path / "files")  # PDF/DXF on disk, sheet never reviewed
    with fast_backend(srv, mapping=CarbonMapping()) as be:
        r = release_via_queue(q, be, d, shop())
        assert r.ok, (r.error, r.readback_diff)
        co = srv.state.company(srv.company)
        names = sorted(k.rsplit("/", 1)[1] for k in co.files if f"/parts/{r.carbon_item_id}/" in k)
        assert names == ["TP-2009_revA_model.step", "TP-2009_revA_traveler.pdf"] and be.uploads == 2
    held = [w for w in r.warnings if w.startswith(DRAWING_FLAG)]
    assert len(held) == 1 and "not attached" in held[0] and "has not passed review" in held[0]


def test_drawing_flag_must_match_the_review(srv, q, tmp_path, monkeypatch):
    """Read-back consistency: a release flagged 'not attached' is a difference once the drawing passes."""
    from mfgr.carbon.release import diff

    d = _with_files(draft("TP-2010"), tmp_path / "files")
    with fast_backend(srv, mapping=CarbonMapping()) as be:
        r = release_via_queue(q, be, d, shop())
        assert r.ok
        rb = be.read_back(r.carbon_item_id)
        wc_map = q.steps(q.latest_for_draft(d.id).release_id)[0]["output"]
        assert not any("drawing" in x for x in diff(d, rb, wc_map, shop()))
        monkeypatch.setattr(carbon_mapping, "drawing_review", lambda d: (True, "passed"))
        assert any("drawing passed review" in x for x in diff(d, rb, wc_map, shop()))
        r2 = release_via_queue(q, be, d, shop())  # so the next release makes a new version that attaches it
        # drawing PDF and DXF, and the AS9102 forms that number its balloons
        assert r2.ok and not q.latest_for_draft(d.id).unchanged and be.uploads == 5


def test_documents_attach_over_presigned_urls(srv, q, tmp_path, reviewed):
    d = _with_files(draft("TP-2007"), tmp_path / "files")
    with fast_backend(srv, mapping=CarbonMapping()) as be:
        r = release_via_queue(q, be, d, shop())
        assert r.ok, (r.error, r.readback_diff)
        co = srv.state.company(srv.company)
        item = r.carbon_item_id
        names = sorted(k.rsplit("/", 1)[1] for k in co.files if f"/parts/{item}/" in k)
        assert names == ["TP-2007_revA_AS9102.xlsx", "TP-2007_revA_drawing.dxf", "TP-2007_revA_drawing.pdf",
                         "TP-2007_revA_model.step", "TP-2007_revA_traveler.pdf"]
        key = f"{srv.company}/parts/{item}/TP-2007_revA_drawing.pdf"
        assert co.blobs[key] == b"%PDF-1.7 drawing"
        assert co.files[key]["metadata"]["eTag"] == f'"{hashlib.md5(b"%PDF-1.7 drawing").hexdigest()}"'
        assert be.uploads == 5

        # same files: nothing uploaded again, and nothing else written
        r2 = release_via_queue(q, be, d, shop())
        assert r2.ok and be.uploads == 5 and q.latest_for_draft(d.id).unchanged

        # a changed drawing goes up again (Carbon signs with upsert), the read-back sees its size
        d3 = _with_files(d, tmp_path / "files", pdf=b"%PDF-1.7 drawing, rev 2 of the sheet")
        r3 = release(d3, be, shop())
        assert r3.ok, (r3.error, r3.readback_diff)
        # the sheet only: the draft names the same file, so the traveler and forms are unchanged
        assert be.uploads == 6 and co.blobs[key] == b"%PDF-1.7 drawing, rev 2 of the sheet"


def test_upload_never_sends_the_api_key(srv, tmp_path, reviewed):
    seen: list[dict] = []
    d = _with_files(draft("TP-2008"), tmp_path / "f")
    with fast_backend(srv, mapping=CarbonMapping()) as be:
        be._upload_http.event_hooks = {"request": [lambda req: seen.append(dict(req.headers))], "response": []}
        assert release(d, be, shop()).ok
    assert len(seen) == 5  # drawing PDF and DXF, model, traveler, AS9102 forms
    assert all("authorization" not in {k.lower() for k in h} for h in seen)


def test_bad_upload_token_is_refused(srv):
    import httpx

    r = httpx.put(f"{srv.url}/storage/v1/object/upload/sign/x/y?token=nope", content=b"x")
    assert r.status_code == 400
