"""Regression tests for OT-W1-API-APP-PY (REM-OT-0043, REM-OT-0042)."""

from __future__ import annotations

import csv
import io
import zipfile

from fastapi.testclient import TestClient

from mfgr.api import auth
from mfgr.api.app import create_app
from mfgr.api.auth import AuthConfig
from mfgr.api.carbon import CarbonConfig, basic_release
from mfgr.api.service import Service
from mfgr.api.store import Store
from mfgr.model import Characteristic, Confidence, InspectionPlan, SamplingRule

from api_fakes import FakeBackend, fake_stages, make_client, passing_checker, upload


def _parse_csv(data: bytes) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(data.decode("utf-8"))))


def test_inspection_csv_units_in_and_shop_packet_conversion(tmp_path):
    """REM-OT-0043: units=in must convert inspection CSV rows and propagate into shop_packet."""
    tight = Characteristic(
        id="C099",
        description="Ultra-tight hole",
        nominal=25.4012,
        plus=0.0001,
        minus=0.0001,
        gauge="air gauge",
        sampling=SamplingRule(kind="first_last"),
        operation_seq=20,
        confidence=Confidence(score=0.95, ready=True),
    )

    def plan_with_tight(part, geo, routing):
        return InspectionPlan(
            part_number=part.part_number,
            revision=part.revision,
            characteristics=[
                Characteristic(
                    id="C001",
                    feature_id="F001",
                    description="Hole dia 10.00",
                    nominal=10.0,
                    plus=0.1,
                    minus=0.1,
                    gauge="pin gauge",
                    sampling=SamplingRule(kind="first_last"),
                    operation_seq=20,
                    confidence=Confidence(score=0.95, ready=True),
                ),
                Characteristic(
                    id="C002",
                    description="Overall length 100.00",
                    nominal=100.0,
                    plus=0.254,
                    minus=0.254,
                    gauge="caliper",
                    sampling=SamplingRule(kind="first_last"),
                    operation_seq=20,
                    confidence=Confidence(score=0.95, ready=True),
                ),
                tight,
            ],
        )

    client, _svc, _ = make_client(tmp_path, stages=fake_stages(draft_plan=plan_with_tight))
    with client:
        did = upload(client, tmp_path)

        r_mm = client.get(f"/drafts/{did}/exports/inspection?units=mm")
        assert r_mm.status_code == 200, r_mm.text
        rows_mm = {row["id"]: row for row in _parse_csv(r_mm.content)}
        assert rows_mm["C001"]["unit"] == "mm"
        assert rows_mm["C001"]["nominal"] == "10.000"

        for kind in ("inspection", "inspection_csv"):
            r_in = client.get(f"/drafts/{did}/exports/{kind}?units=in")
            assert r_in.status_code == 200, r_in.text
            rows_in = {row["id"]: row for row in _parse_csv(r_in.content)}
            assert rows_in["C001"]["unit"] == "in"
            assert rows_in["C001"]["nominal"] == "0.3937"
            assert rows_in["C002"]["unit"] == "in"
            assert rows_in["C002"]["nominal"] == "3.9370"
            assert rows_in["C002"]["plus"] == "0.0100"
            # Tight tolerance that closes under 4-decimal inch rounding falls back safely to mm.
            assert rows_in["C099"]["unit"] == "mm"
            assert rows_in["C099"]["nominal"] == "25.401"

        r_pkt = client.get(f"/drafts/{did}/exports/packet?units=in")
        assert r_pkt.status_code == 200, r_pkt.text
        with zipfile.ZipFile(io.BytesIO(r_pkt.content)) as zf:
            insp_name = next(n for n in zf.namelist() if n.endswith("_inspection.csv"))
            pkt_rows = {row["id"]: row for row in _parse_csv(zf.read(insp_name))}
            assert pkt_rows["C001"]["unit"] == "in"
            assert pkt_rows["C001"]["nominal"] == "0.3937"

        r_erp = client.get(f"/drafts/{did}/exports/erp?units=in")
        assert r_erp.status_code == 200, r_erp.text
        erp_rows = _parse_csv(r_erp.content)
        assert erp_rows and "setup_min" in erp_rows[0]


def test_proxy_auth_roles_and_atomic_bundle_exports(tmp_path):
    """REM-OT-0042: exports, draft files, compare, and TDP ZIP must enforce verified roles."""
    svc = Service(
        store=Store(tmp_path / "db.sqlite3"),
        data_dir=tmp_path / "data",
        stages=fake_stages(),
        carbon=CarbonConfig(backend="mock"),
        backend_factory=lambda cfg: FakeBackend(),
        release_impl=basic_release,
        drawing_checker=passing_checker,
        use_pool=False,
    )
    auth.configure(
        AuthConfig(
            header="X-Remote-User",
            roles_header="X-Roles",
            reviewer_group="reviewer",
            approver_group="approver",
        )
    )
    try:
        client = TestClient(create_app(svc, web_dist=False))
        with client:
            rev_hdr = {"X-Remote-User": "rev1", "X-Roles": "reviewer"}
            appr_hdr = {"X-Remote-User": "appr1", "X-Roles": "approver"}
            norole_hdr = {"X-Remote-User": "guest1", "X-Roles": ""}

            r_up = client.post(
                "/parts",
                data={"part_number": "P-SEC", "revision": "A", "project": "ProjSec"},
                files={"file": ("sec.step", b"ISO-10303-21;\nEND-ISO-10303-21;\n", "application/step")},
                headers=rev_hdr,
            )
            assert r_up.status_code == 202, r_up.text
            did = r_up.json()["draft_id"]

            # Unauthenticated (missing proxy header) gets 401 across all export/file/compare/TDP routes.
            for method, path in (
                ("GET", f"/drafts/{did}/exports/traveler"),
                ("POST", f"/drafts/{did}/exports/traveler"),
                ("POST", f"/drafts/{did}/exports"),
                ("GET", f"/drafts/{did}/files/step"),
                ("GET", f"/files/{did}/drawing.svg"),
                ("GET", f"/compare?base_draft={did}&target_draft={did}"),
                ("GET", "/projects/ProjSec/package.zip"),
                ("POST", "/projects/ProjSec/package.zip"),
            ):
                resp = client.request(method, path)
                assert resp.status_code == 401, (method, path, resp.status_code, resp.text)

            # Authenticated identity with no roles gets 403.
            for method, path in (
                ("GET", f"/drafts/{did}/exports/traveler"),
                ("GET", f"/drafts/{did}/files/step"),
                ("GET", f"/files/{did}/drawing.svg"),
                ("GET", f"/compare?base_draft={did}&target_draft={did}"),
            ):
                resp = client.request(method, path, headers=norole_hdr)
                assert resp.status_code == 403, (method, path, resp.status_code, resp.text)

            # Plain reviewer may access non-commercial engineering views/files,
            # but must receive 403 on shop-sensitive / commercial routes.
            assert client.get(f"/drafts/{did}/exports/traveler", headers=rev_hdr).status_code == 200
            assert client.get(f"/drafts/{did}/files/step", headers=rev_hdr).status_code == 200
            assert client.get(f"/files/{did}/drawing.svg", headers=rev_hdr).status_code == 200
            assert client.get(f"/compare?base_draft={did}&target_draft={did}", headers=rev_hdr).status_code == 200

            for method, path in (
                ("GET", f"/drafts/{did}/exports/quote"),
                ("GET", f"/drafts/{did}/exports/erp"),
                ("GET", f"/drafts/{did}/exports/packet"),
                ("POST", f"/drafts/{did}/exports/quote"),
                ("POST", f"/drafts/{did}/exports"),
                ("GET", "/projects/ProjSec/package.zip"),
                ("POST", "/projects/ProjSec/package.zip"),
            ):
                resp = client.request(method, path, headers=rev_hdr)
                assert resp.status_code == 403, (method, path, resp.status_code, resp.text)

            # Approver succeeds and spoofed ?user=evil never overrides verified proxy actor.
            r_exp = client.post(f"/drafts/{did}/exports/traveler?user=evil", headers=appr_hdr)
            assert r_exp.status_code == 200, r_exp.text
            export_audits = [a for a in svc.store.audit_trail(did) if a["action"] == "export"]
            assert export_audits and export_audits[-1]["actor"] == "appr1"
    finally:
        auth.configure(None)


def test_local_mode_bundle_rejects_unnamed_atomically(tmp_path):
    """POST /drafts/{id}/exports rejects empty local user before touching disk or SQLite."""
    client, svc, _ = make_client(tmp_path)
    with client:
        did = upload(client, tmp_path)
        r = client.post(f"/drafts/{did}/exports", json={"kinds": ["traveler", "quote"]})
        assert r.status_code == 422, r.text
        assert not (svc.draft_dir(did) / "exports").exists()
        assert not any(a["action"] == "export" for a in svc.store.audit_trail(did))
