"""Tests for Open-Core plugin hooks, ManufacturingHandoffV1 / EvidenceEnvelopeV1,
CLI/API hooks, and the AST proprietary-import firewall.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.metadata
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from api_fakes import STEP_BYTES, make_client, upload
from mfgr import plugins
from mfgr.assembly.model import (
    AsmItem,
    AsmOp,
    AssemblyDraft,
    Bom,
    BomLine,
    Collisions,
    Consume,
    FeasibilityReport,
    Locate,
    MethodStatement,
)
from mfgr.exports import handoff as H
from mfgr.exports import quote
from mfgr.model import (
    BBox,
    Characteristic,
    Confidence,
    Draft,
    DraftStatus,
    Drawing,
    DrawingDimension,
    InspectionPlan,
    Material,
    Operation,
    PartGeometry,
    PartInput,
    PrintSpec,
    Routing,
    SamplingRule,
    ShopConfig,
    StockKind,
    Vec3,
    WorkCenter,
    approval_hash,
)


class _DummyEntryPoint:
    def __init__(self, name: str, value: str, target: Any, *, group: str = plugins.PLUGIN_ENTRY_POINT_GROUP):
        self.name = name
        self.value = value
        self.group = group
        self._target = target

    def load(self) -> Any:
        if isinstance(self._target, BaseException):
            raise self._target
        if callable(self._target) and isinstance(self._target, type) and issubclass(self._target, BaseException):
            raise self._target("load failure")
        return self._target


def _conf(ready: bool = True, *reasons: str, estimates: dict[str, float] | None = None) -> Confidence:
    return Confidence(score=0.95 if ready else 0.4, ready=ready, reasons=list(reasons), estimates=estimates or {})


def _shop() -> ShopConfig:
    return ShopConfig(
        name="Synthetic Handoff Shop",
        work_centers=[
            WorkCenter(
                id="VMC-01",
                name="Mill",
                process_id="P-MILL",
                process_name="3-axis mill",
                kind="mill_3ax",
                max_envelope_mm=(1000.0, 500.0, 500.0),
                labor_rate_per_hr=60.0,
                machine_rate_per_hr=40.0,
                default_setup_min=30.0,
            ),
            WorkCenter(
                id="BENCH-01",
                name="Assembly Bench",
                process_id="P-ASM",
                process_name="Assembly",
                kind="bench",
                max_envelope_mm=(2000.0, 1000.0, 1000.0),
                labor_rate_per_hr=50.0,
                machine_rate_per_hr=10.0,
                default_setup_min=10.0,
            ),
        ],
        materials=[Material(code="AL6061", name="6061-T6", density_g_cm3=2.7, machinability=1.0)],
    )


def _sample_draft(
    tmp_path: Path,
    *,
    family: str = "machined",
    status: DraftStatus = DraftStatus.approved,
    approved_by: str | None = "j.engineer",
    approved_at: str | None = "2026-12-01T10:00:00Z",
    ready: bool = True,
    with_files: bool = True,
) -> Draft:
    art_dir = tmp_path / "artifacts"
    art_dir.mkdir(parents=True, exist_ok=True)
    step_path = art_dir / "part.step"
    pdf_path = art_dir / "drawing.pdf"
    threemf_path = art_dir / "plate_01.3mf"
    if with_files:
        step_path.write_bytes(STEP_BYTES)
        pdf_path.write_bytes(b"%PDF-1.4\n%synthetic\n")
        if family == "printed":
            threemf_path.write_bytes(b"PK\x03\x04synthetic-3mf")

    geo = PartGeometry(
        source_file="part.step",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=100.0, y=50.0, z=20.0)),
        volume_mm3=50000.0,
        surface_area_mm2=16000.0,
        face_count=12,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(105.0, 55.0, 25.0),
        removed_volume_mm3=50000.0,
        features=[],
    )
    ops = [
        Operation(
            seq=10,
            work_center_id="VMC-01",
            process_id="P-MILL",
            description="Mill pocket",
            setup_min=30.0,
            run_min_per_part=4.0,
            machine_min_per_part=8.0,
            confidence=_conf(ready, *(() if ready else ("no shop history",))),
        )
    ]
    chars = [
        Characteristic(
            id="C001",
            feature_id="F001",
            description="Bore dia 20.00",
            nominal=20.0,
            plus=0.05,
            minus=0.05,
            unit="mm",
            gauge="bore gauge",
            sampling=SamplingRule(kind="first_last"),
            operation_seq=10,
            critical=True,
            confidence=_conf(ready, *(() if ready else ("tolerance unconfirmed",))),
        ),
        Characteristic(
            id="C002",
            feature_id="F002",
            description="Slot depth 5.00",
            nominal=5.0,
            plus=0.10,
            minus=0.0,
            unit="mm",
            gauge="depth mic",
            sampling=SamplingRule(kind="first_last"),
            operation_seq=10,
            critical=False,
            confidence=_conf(True),
        ),
    ]
    drw = Drawing(
        part_number="SYN-100",
        revision="A",
        views=["front", "top"],
        dimensions=[DrawingDimension(characteristic_id="C001", view="front", text="20.00 +/-0.05", balloon=1)],
        svg_path="drawing.svg",
        pdf_path="drawing.pdf",
        dxf_path="drawing.dxf",
        checks={"all_characteristics_dimensioned": ready},
        confidence=_conf(ready, *(() if ready else ("missing balloon",))),
    )
    part = PartInput(
        part_number="SYN-100",
        revision="A",
        description="Synthetic Bracket",
        material="AL6061" if family != "printed" else "PETG",
        quantity=10,
        step_path="part.step",
        process_family=family,
        project="PRJ-ALPHA",
        print_spec=PrintSpec(process="FDM", material="PETG", layer_mm=0.2) if family == "printed" else None,
    )
    d = Draft(
        id="draft-syn-100",
        part=part,
        geometry=geo,
        routing=Routing(
            part_number="SYN-100",
            revision="A",
            family=family,
            operations=ops,
            print_spec=part.print_spec,
        ),
        inspection=InspectionPlan(part_number="SYN-100", revision="A", characteristics=chars),
        drawing=drw,
        status=status,
        approved_by=approved_by,
        approved_at=approved_at,
    )
    if status in (DraftStatus.approved, DraftStatus.releasing, DraftStatus.released):
        d = d.model_copy(update={"approval_sha256": approval_hash(d)})
    return d


# ---------------------------------------------------------------- plugin hooks & quote bands


class _GoodQuotePlugin:
    plugin_name = "mock-pricing-plugin"
    plugin_version = "1.2.3"

    def estimate_operation(self, operation: dict[str, Any]) -> dict[str, Any]:
        base = float(operation.get("machine_min_per_part") or operation.get("physics_run_min") or 10.0)
        return {
            "p10": round(base * 0.85, 3),
            "p50": round(base * 1.0, 3),
            "p90": round(base * 1.25, 3),
            "run_p10": round(base * 0.85, 3),
            "run_p50": round(base * 1.0, 3),
            "run_p90": round(base * 1.25, 3),
            "setup_p10": 24.0,
            "setup_p50": 30.0,
            "setup_p90": 42.0,
            "unit": "min",
        }

    def estimate_batch(self, operations: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [self.estimate_operation(op) for op in operations]

    def promotion_status(self) -> dict[str, Any]:
        return {"promoted": True, "stage": "shadow_verified", "coverage": 0.84}


def test_standalone_no_plugins_installed_falls_back_cleanly(monkeypatch, tmp_path):
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda *, group=None: [])
    reg = plugins.discover_plugins()
    assert reg.quote_plugins == {}
    assert reg.api_mounts == []
    assert reg.errors == {}
    assert plugins.get_quote_plugin() is None

    # Standalone predict_quote_band with explicit fallback_estimator and built-in fallback
    d = _sample_draft(tmp_path)
    band = quote.predict_quote_band(d.routing.operations[0])
    assert band["source"] == "opentraveler_standalone"
    assert band["p10"] <= band["p50"] <= band["p90"]

    custom = quote.predict_quote_band(
        {"physics_run_min": 12.0},
        fallback_estimator=lambda op: {"p10": 10.0, "p50": 12.0, "p90": 14.0, "source": "custom_fallback"},
    )
    assert custom == {"p10": 10.0, "p50": 12.0, "p90": 14.0, "source": "custom_fallback"}

    qb = quote.quote_bands(d, _shop(), quantities=(1, 10))
    assert qb["plugin"]["active"] is False
    assert qb["totals_per_part"]["10"]["p10"] <= qb["totals_per_part"]["10"]["p50"] <= qb["totals_per_part"]["10"]["p90"]


def test_valid_quote_plugin_entry_point_discovery_and_quote_bands(monkeypatch, tmp_path):
    monkeypatch.setattr(
        importlib.metadata,
        "entry_points",
        lambda *, group=None: [_DummyEntryPoint("mock_qp", "mock_pkg:GoodQuotePlugin", _GoodQuotePlugin)],
    )
    monkeypatch.setenv("MFGR_PLUGINS", "mock_qp")
    reg = plugins.discover_plugins()
    assert "mock-pricing-plugin" in reg.quote_plugins
    assert reg.errors == {}

    qp = plugins.get_quote_plugin()
    assert qp is not None and qp.plugin_name == "mock-pricing-plugin"

    d = _sample_draft(tmp_path)
    one = quote.predict_quote_band(d.routing.operations[0])
    assert one["source"] == "mock-pricing-plugin"
    assert one["plugin_version"] == "1.2.3"
    assert one["p10"] == pytest.approx(6.8)
    assert one["p50"] == pytest.approx(8.0)
    assert one["p90"] == pytest.approx(10.0)

    qb = quote.quote_bands(d, _shop(), quantities=(1, 10))
    assert qb["plugin"] == {"active": True, "name": "mock-pricing-plugin", "version": "1.2.3"}
    t10 = qb["totals_per_part"]["10"]
    assert t10["p10"] < t10["p50"] < t10["p90"]


def test_broken_plugins_fail_closed_in_discovery_and_strict_mode(monkeypatch):
    class _MissingMethod:
        plugin_name = "incomplete"
        plugin_version = "0.1.0"

        def estimate_operation(self, operation):
            return {"p10": 1.0, "p50": 2.0, "p90": 3.0}

    class _EmptyName:
        plugin_name = "   "
        plugin_version = "0.1.0"

        def estimate_operation(self, operation):
            return {"p10": 1.0, "p50": 2.0, "p90": 3.0}

        def estimate_batch(self, operations):
            return []

        def promotion_status(self):
            return {}

    class _WrongArity:
        plugin_name = "bad-arity"
        plugin_version = "0.1.0"

        def estimate_operation(self):
            return {}

        def estimate_batch(self, operations):
            return []

        def promotion_status(self):
            return {}

    class _BadRouterAttr:
        router = "not-an-api-router"

    eps = [
        _DummyEntryPoint("import_err", "bad:Import", ImportError("missing proprietary wheel")),
        _DummyEntryPoint("missing_method", "bad:Incomplete", _MissingMethod),
        _DummyEntryPoint("empty_name", "bad:EmptyName", _EmptyName),
        _DummyEntryPoint("wrong_arity", "bad:WrongArity", _WrongArity),
        _DummyEntryPoint("bad_router", "bad:BadRouter", _BadRouterAttr),
        _DummyEntryPoint("garbage_obj", "bad:Garbage", 42),
    ]
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda *, group=None: eps)
    monkeypatch.setenv("MFGR_PLUGINS", "import_err, missing_method empty_name,wrong_arity bad_router garbage_obj")

    reg = plugins.discover_plugins()
    assert reg.quote_plugins == {}
    assert reg.api_mounts == []
    assert set(reg.errors) == {"import_err", "missing_method", "empty_name", "wrong_arity", "bad_router", "garbage_obj"}
    assert plugins.get_quote_plugin(registry=reg) is None

    with pytest.raises(plugins.PluginError):
        plugins.get_quote_plugin("missing_method", registry=reg)

    with pytest.raises(plugins.PluginError):
        plugins.discover_plugins(strict=True)

    monkeypatch.setenv("MFGR_PLUGINS_STRICT", "1")
    with pytest.raises(plugins.PluginError):
        plugins.discover_plugins()


def test_broken_quote_plugin_runtime_output_rejected_fail_closed():
    class _NanPlugin:
        plugin_name = "nan-plugin"
        plugin_version = "0.0.1"

        def estimate_operation(self, operation):
            return {"p10": float("nan"), "p50": 2.0, "p90": 3.0}

        def estimate_batch(self, operations):
            return [{"p10": 5.0, "p50": 3.0, "p90": 4.0} for _ in operations]  # inverted!

        def promotion_status(self):
            return {"ok": False}

    bad = _NanPlugin()
    with pytest.raises(plugins.PluginValidationError):
        quote.predict_quote_band({"physics_run_min": 5.0}, plugin=bad, strict=True)

    with pytest.raises(plugins.PluginValidationError):
        quote.predict_quote_band([{"physics_run_min": 5.0}], plugin=bad, strict=True)

    # Non-strict mode never emits NaN or inverted band; falls back cleanly and flags plugin_error
    safe = quote.predict_quote_band({"physics_run_min": 5.0}, plugin=bad, strict=False)
    assert safe["source"] == "opentraveler_standalone"
    assert safe["p10"] == safe["p50"] == safe["p90"] == 5.0
    assert "plugin_error" in safe


def test_fastapi_plugin_router_mounted_before_spastatic_and_status_endpoint(monkeypatch, tmp_path):
    ext_router = APIRouter(prefix="/ext-quote")

    @ext_router.get("/ping")
    def _ping():
        return {"plugin": "router-ok"}

    sub_app = FastAPI()

    @sub_app.get("/health")
    def _sub_health():
        return {"plugin": "subapp-ok"}

    class _PluginWithRouter(_GoodQuotePlugin):
        router = ext_router

    eps = [
        _DummyEntryPoint("quote_ext", "ext:PluginWithRouter", _PluginWithRouter),
        _DummyEntryPoint("subapp_ext", "ext:SubApp", sub_app),
        _DummyEntryPoint("broken_ext", "ext:Broken", RuntimeError("boom")),
    ]
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda *, group=None: eps)
    monkeypatch.setenv("MFGR_PLUGINS", "quote_ext,subapp_ext,broken_ext")

    # Create a real web_dist/index.html so SPAStatic catch-all IS mounted at "/"
    web_dist = tmp_path / "web_dist"
    web_dist.mkdir()
    (web_dist / "index.html").write_text("<html><body>SPA</body></html>", encoding="utf-8")

    from mfgr.api.app import create_app
    from mfgr.api.service import Service
    from mfgr.api.store import Store
    from api_fakes import fake_stages, passing_checker

    svc = Service(
        store=Store(tmp_path / "db.sqlite3"),
        data_dir=tmp_path / "data",
        stages=fake_stages(),
        drawing_checker=passing_checker,
        use_pool=False,
    )
    app = create_app(svc, web_dist=web_dist)
    with TestClient(app) as client:
        # Router mounted before SPAStatic responds at both root and /api
        r1 = client.get("/ext-quote/ping")
        assert r1.status_code == 200 and r1.json() == {"plugin": "router-ok"}
        r2 = client.get("/api/ext-quote/ping")
        assert r2.status_code == 200 and r2.json() == {"plugin": "router-ok"}

        # A FastAPI sub-app would bypass sign-in, so it is refused and never mounted
        for path in ("/plugins/subapp_ext/health", "/api/plugins/subapp_ext/health"):
            r3 = client.get(path)
            assert "subapp-ok" not in r3.text, (path, r3.status_code)

        # SPAStatic still serves index.html for unknown frontend routes
        r_spa = client.get("/parts")
        assert r_spa.status_code == 200 and "SPA" in r_spa.text

        # /api/plugins summarizes active plugins and quarantined errors cleanly
        st = client.get("/api/plugins").json()
        assert [q["plugin_name"] for q in st["quote_plugins"]] == ["mock-pricing-plugin"]
        assert "broken_ext" in st["errors"]
        assert "sub-app" in st["errors"]["subapp_ext"]


def _plugin_app(monkeypatch, tmp_path, eps, allow: str | None):
    from mfgr.api.app import create_app
    from mfgr.api.service import Service
    from mfgr.api.store import Store
    from api_fakes import fake_stages, passing_checker

    monkeypatch.setattr(importlib.metadata, "entry_points", lambda *, group=None: eps)
    if allow is None:
        monkeypatch.delenv("MFGR_PLUGINS", raising=False)
    else:
        monkeypatch.setenv("MFGR_PLUGINS", allow)
    svc = Service(
        store=Store(tmp_path / "db.sqlite3"),
        data_dir=tmp_path / "data",
        stages=fake_stages(),
        drawing_checker=passing_checker,
        use_pool=False,
    )
    return create_app(svc)


def test_unlisted_plugin_is_never_imported_or_mounted(monkeypatch, tmp_path):
    loads: list[str] = []
    router = APIRouter(prefix="/ext-unlisted")

    @router.get("/ping")
    def _ping():
        return {"ok": True}

    class _Recording(_DummyEntryPoint):
        def load(self):
            loads.append(self.name)
            return super().load()

    class _WithRouter:
        api_router = router

    eps = [_Recording("unlisted_ext", "ext:Unlisted", _WithRouter)]
    for allow in (None, "", "some_other_plugin"):
        loads.clear()
        app = _plugin_app(monkeypatch, tmp_path / f"a{len(allow or 'x')}", eps, allow)
        assert loads == [], f"MFGR_PLUGINS={allow!r} imported an unlisted plugin"
        with TestClient(app) as client:
            assert client.get("/api/ext-unlisted/ping").status_code == 404
            st = client.get("/api/plugins").json()
        assert st["api_mounts"] == []
        assert [d["status"] for d in st["diagnostics"]] == ["not_allowed"]

    loads.clear()
    app = _plugin_app(monkeypatch, tmp_path / "listed", eps, "unlisted_ext")
    assert loads == ["unlisted_ext"]
    with TestClient(app) as client:
        assert client.get("/api/ext-unlisted/ping").json() == {"ok": True}


def test_plugin_routes_need_sign_in_in_proxy_mode(monkeypatch, tmp_path):
    from mfgr.api import auth
    from mfgr.api.auth import AuthConfig

    router = APIRouter(prefix="/ext-secure")

    @router.get("/ping")
    def _ping():
        return {"ok": True}

    class _WithRouter:
        router = None

    _WithRouter.router = router
    eps = [_DummyEntryPoint("secure_ext", "ext:Secure", _WithRouter)]
    app = _plugin_app(monkeypatch, tmp_path, eps, "secure_ext")
    auth.configure(AuthConfig(header="X-Forwarded-User", proxy_secret="s3cret"))
    try:
        with TestClient(app) as client:
            for path in ("/ext-secure/ping", "/api/ext-secure/ping"):
                assert client.get(path).status_code == 401
                assert client.get(path, headers={"X-Forwarded-User": "mallory"}).status_code == 401
                ok = client.get(path, headers={"X-Forwarded-User": "alice", "X-Proxy-Secret": "s3cret"})
                assert ok.status_code == 200 and ok.json() == {"ok": True}
    finally:
        auth.configure(None)


# ---------------------------------------------------------------- ManufacturingHandoffV1


def test_manufacturing_handoff_round_trip_and_canonical_sha256(tmp_path):
    d = _sample_draft(tmp_path, family="machined")
    shop = _shop()
    art_dir = tmp_path / "artifacts"

    handoff = H.build_manufacturing_handoff(
        d,
        handoff_id="hoff-syn-100",
        datum_issue_name="issue-alpha",
        shop=shop,
        canonical_unit="mm",
        artifact_dir=art_dir,
        verified_via="proxy_header",
        auth_context="proxy_sso",
    )
    assert handoff.schema_version == "1.0"
    assert handoff.canonical_unit == "mm"
    assert handoff.print_frame is None
    assert handoff.shop_config_sha256 == H.canonical_sha256(shop.model_dump(mode="json", exclude_none=True))

    # Byte-for-byte canonical SHA-256 contract verification matching datum.wire_contracts
    raw_json = handoff.model_dump_json(exclude_none=True)
    parsed = json.loads(raw_json)
    assert "print_frame" not in parsed
    assert "valid_until_utc" not in parsed["signoff"]
    assert "revoked_at_utc" not in parsed["signoff"]

    recomputed_body = json.loads(raw_json)
    recomputed_body["signoff"].pop("payload_sha256")
    recomputed_body["signoff"].pop("revoked_at_utc", None)
    expected_bytes = json.dumps(
        recomputed_body, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    expected_sha = hashlib.sha256(expected_bytes).hexdigest()
    assert handoff.signoff.payload_sha256 == expected_sha
    assert handoff.expected_payload_sha256() == expected_sha
    assert handoff.is_authorized_at(datetime(2026, 12, 2, tzinfo=timezone.utc))

    round_trip = H.verify_wire_document(raw_json)
    assert isinstance(round_trip, H.ManufacturingHandoffV1)
    assert round_trip.model_dump(mode="json", exclude_none=True) == parsed

    # Optional cross-validation if datum.wire_contracts is installed in an integration env
    try:
        from datum import wire_contracts as dwc  # type: ignore[import-not-found]
    except ImportError:
        dwc = None
    if dwc is not None:
        ext = dwc.ManufacturingHandoffV1.model_validate_json(raw_json)
        assert ext.expected_payload_sha256() == expected_sha

    # Imperial handoff applies inward rounding + temporal signoff expiry check
    signed_dt = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
    handoff_in = H.build_manufacturing_handoff(
        d,
        canonical_unit="in",
        artifact_dir=art_dir,
        verified_via="cli_os_user",
        signed_at_utc=signed_dt,
        valid_until_utc=signed_dt + timedelta(days=7),
    )
    assert handoff_in.canonical_unit == "in"
    assert handoff_in.signoff.auth_context == "interactive_tty"
    assert handoff_in.requirements["C001"].unit == "in"
    assert handoff_in.is_authorized_at(signed_dt + timedelta(days=1)) is True
    assert handoff_in.is_authorized_at(signed_dt + timedelta(days=7)) is False
    revoked = handoff_in.model_copy(
        update={"signoff": handoff_in.signoff.model_copy(update={"revoked_at_utc": signed_dt + timedelta(hours=1)})}
    )
    assert revoked.expected_payload_sha256() == handoff_in.signoff.payload_sha256
    assert revoked.is_authorized_at(signed_dt + timedelta(hours=2)) is False


def test_collected_artifacts_are_only_the_parts_own_files(tmp_path):
    d = _sample_draft(tmp_path, family="printed")
    art_dir = tmp_path / "artifacts"
    other = art_dir / "other_part"
    other.mkdir()
    (other / "other.step").write_bytes(STEP_BYTES)
    (other / "other.3mf").write_bytes(b"PKother")
    (art_dir / "stray.stp").write_bytes(STEP_BYTES)
    (art_dir / "notes").mkdir()
    (art_dir / "notes" / "part.step").write_bytes(STEP_BYTES)  # same basename, different folder

    got = {a.rel_path: a.role for a in H.collect_draft_artifacts(d, art_dir)}
    assert got == {"part.step": "step", "plate_01.3mf": "3mf", "drawing.pdf": "drawing"}


def test_manufacturing_handoff_printed_rules_and_rejections(tmp_path):
    d_print = _sample_draft(tmp_path, family="printed")
    art_dir = tmp_path / "artifacts"

    h_print = H.build_manufacturing_handoff(d_print, artifact_dir=art_dir)
    assert h_print.process_family == "printed"
    assert h_print.canonical_unit == "mm"
    assert h_print.print_frame is not None
    assert h_print.print_frame.unit == "millimeter"
    assert h_print.print_frame.axis_frame == "z_up_right_handed"
    assert h_print.print_frame.origin_convention == "xy_centered_min_z_zero"
    assert h_print.print_frame.ot_namespace == "urn:opentraveler:print-settings:1"

    # Printed in inches is forbidden
    with pytest.raises(ValueError, match="canonical_unit='mm'"):
        H.build_manufacturing_handoff(d_print, canonical_unit="in", artifact_dir=art_dir)

    # Printed without 3mf or step artifact (drawing only) is forbidden
    dwg_only = [H.artifact_digest(art_dir / "drawing.pdf", role="drawing")]
    with pytest.raises(ValueError, match="'3mf' or 'step'"):
        H.build_manufacturing_handoff(d_print, artifacts=dwg_only)

    # Non-printed with print_frame is forbidden
    d_mach = _sample_draft(tmp_path, family="machined")
    with pytest.raises(ValueError, match="forbids print_frame"):
        H.build_manufacturing_handoff(d_mach, artifact_dir=art_dir, print_frame=H.PrintFrameSpec())

    # Machined without step or drawing is forbidden
    report_only = [H.ArtifactDigest(rel_path="report.json", sha256="a" * 64, size_bytes=12, role="report", exists_verified=True)]
    with pytest.raises(ValueError, match="'step' or 'drawing'"):
        H.build_manufacturing_handoff(d_mach, artifacts=report_only)


def test_manufacturing_handoff_rejects_nan_invalid_family_unapproved_and_service_tokens(tmp_path):
    art_dir = tmp_path / "artifacts"
    base_draft = _sample_draft(tmp_path, family="machined")

    # 1. Non-finite numbers rejected
    bad_geo = base_draft.geometry.model_copy(update={"volume_mm3": float("nan")})
    d_nan = base_draft.model_copy(update={"geometry": bad_geo})
    with pytest.raises(ValueError, match="non-finite"):
        H.build_manufacturing_handoff(d_nan, artifact_dir=art_dir)

    bad_char = base_draft.inspection.characteristics[0].model_copy(update={"plus": float("inf")})
    d_inf = base_draft.model_copy(
        update={"inspection": base_draft.inspection.model_copy(update={"characteristics": [bad_char]})}
    )
    with pytest.raises(ValueError, match="non-finite"):
        H.build_manufacturing_handoff(d_inf, artifact_dir=art_dir)

    # 2. Invalid process_family rejected (with valid content hash so family check triggers)
    d_bad_fam = base_draft.model_copy(
        update={"routing": base_draft.routing.model_copy(update={"family": "teleporter"})}
    )
    d_bad_fam = d_bad_fam.model_copy(update={"approval_sha256": approval_hash(d_bad_fam)})
    with pytest.raises(ValueError, match="invalid process_family"):
        H.build_manufacturing_handoff(d_bad_fam, artifact_dir=art_dir)

    # 2b. Tampered approval_sha256 rejected
    d_tampered = base_draft.model_copy(update={"approval_sha256": "f" * 64})
    with pytest.raises(ValueError, match="approval_sha256"):
        H.build_manufacturing_handoff(d_tampered, artifact_dir=art_dir)

    # 3. Unapproved draft rejected
    d_unappr = _sample_draft(tmp_path, status=DraftStatus.in_review, approved_by=None, approved_at=None)
    with pytest.raises(ValueError, match="unapproved"):
        H.build_manufacturing_handoff(d_unappr, artifact_dir=art_dir)

    # 4. Placeholder identities, scripts and paths cannot claim a person signoff
    for token in ("release.py", "/tmp/evil", "anonymous", "system", "unknown", "Unnamed (local mode)"):
        d_imp = base_draft.model_copy(update={"approved_by": token})
        d_imp = d_imp.model_copy(update={"approval_sha256": approval_hash(d_imp)})
        with pytest.raises(ValueError, match="cannot claim kind='person'"):
            H.build_manufacturing_handoff(d_imp, artifact_dir=art_dir)
    # ...but a name is never guessed to be a machine from how it starts
    for person in ("System Safety Engineer", "Botha", "Bot Hansen", "Agentha Rowe"):
        d_p = base_draft.model_copy(update={"approved_by": person})
        d_p = d_p.model_copy(update={"approval_sha256": approval_hash(d_p)})
        assert H.build_manufacturing_handoff(d_p, artifact_dir=art_dir).signoff.signer.name == person

    # 5. cli_os_user without interactive_tty rejected
    with pytest.raises(ValueError, match="interactive_tty"):
        H.build_manufacturing_handoff(
            base_draft,
            artifact_dir=art_dir,
            verified_via="cli_os_user",
            auth_context="proxy_sso",
        )


# ---------------------------------------------------------------- EvidenceEnvelopeV1


def test_evidence_envelope_draft_and_assembly_gates_and_sqlite_sidecars(tmp_path):
    d_ok = _sample_draft(tmp_path, ready=True)
    art_dir = tmp_path / "artifacts"

    env_pass = H.build_evidence_envelope(
        draft=d_ok,
        drawing_gate={"attached": False, "checks_failed": [], "checker": {"ok": True, "critical": 0, "major": 0}},
        artifact_dir=art_dir,
    )
    assert env_pass.result == "pass"
    assert env_pass.n_fail == 0
    assert env_pass.failures == []
    assert env_pass.evidence_grade == "verified"
    assert len(env_pass.artifacts) >= 2
    step_dig = next(a for a in env_pass.artifacts if a.rel_path == "part.step")
    assert step_dig.sha256 == hashlib.sha256(STEP_BYTES).hexdigest()

    # Draft with unready operation & failing characteristic & failing drawing linter
    d_fail = _sample_draft(tmp_path, ready=False)
    env_fail = H.build_evidence_envelope(
        draft=d_fail,
        drawing_gate={"attached": False, "checks_failed": ["all_chars"], "checker": {"ok": False, "critical": 1, "major": 0}},
        artifact_dir=art_dir,
    )
    assert env_fail.result == "fail"
    assert env_fail.n_fail == len(env_fail.failures) >= 3
    assert any(f.code.startswith("ROUTING_OP_") for f in env_fail.failures)
    assert any(f.code.startswith("INSPECTION_") for f in env_fail.failures)
    assert any(f.code == "DRAWING_LINT_GATE" for f in env_fail.failures)

    # Assembly gate run -> fail when blocking BOM check fails
    bom = Bom(
        root="ASM-1",
        items={
            "ASM-1": AsmItem(part_number="ASM-1", kind="assembly"),
            "PART-1": AsmItem(part_number="PART-1", kind="part"),
        },
        lines=[BomLine(id="L001", parent="ASM-1", child="PART-1", find=1, qty=1.0)],
    )
    asm = AssemblyDraft(
        id="asm-1",
        root="ASM-1",
        ebom=bom,
        mbom=bom,
        operations=[
            AsmOp(
                seq=10,
                title="Install PART-1",
                kind="install",
                work_center_id="BENCH-01",
                consumes=[],  # Fails ASM-01!
                locate={"L001": Locate(method="mate")},
                method=MethodStatement(hold="clamp"),
            )
        ],
    )
    env_asm = H.build_evidence_envelope(
        assembly=asm,
        shop=_shop(),
        artifacts=[H.artifact_digest(art_dir / "part.step", role="step")],
    )
    assert env_asm.result == "fail"
    assert any(f.code == "ASM-01" for f in env_asm.failures)

    # Assembly gate run -> pass when consumed once and checks succeed
    asm_ok = asm.model_copy(
        update={
            "collisions": Collisions(
                key="ok",
                tol_mm=0.25,
                step_mm=2.0,
                paths={"10": {"L001": [[0.0, 0.0, 10.0], [0.0, 0.0, 0.0]]}},
            ),
            "feasibility": FeasibilityReport(key="ok", tol_mm=0.25, step_mm=2.0),
            "operations": [
                AsmOp(
                    seq=10,
                    title="Install PART-1",
                    kind="install",
                    work_center_id="BENCH-01",
                    consumes=[Consume(line="L001", qty=1.0)],
                    locate={"L001": Locate(method="mate")},
                    method=MethodStatement(hold="clamp"),
                    paths={"L001": [[0.0, 0.0, 10.0], [0.0, 0.0, 0.0]]},
                )
            ]
        }
    )
    env_asm_ok = H.build_evidence_envelope(
        assembly=asm_ok,
        shop=_shop(),
        artifacts=[H.artifact_digest(art_dir / "part.step", role="step")],
    )
    assert env_asm_ok.result == "pass"
    assert env_asm_ok.n_fail == 0

    # SQLite sidecar policy enforcement
    db_file = art_dir / "state.sqlite3"
    db_file.write_bytes(b"SQLite format 3\x00test")
    wal_file = art_dir / "state.sqlite3-wal"
    wal_file.write_bytes(b"wal-bytes")
    env_db = H.build_evidence_envelope(
        draft=d_ok,
        artifacts=[H.artifact_digest(db_file, role="sqlite_db")],
        artifact_dir=art_dir,
    )
    assert env_db.sqlite_sidecar_policy == "hashed_or_absent_verified"
    assert any(a.rel_path == "state.sqlite3-wal" and a.role == "sqlite_wal" for a in env_db.artifacts)
    assert "state.sqlite3-shm" in env_db.verified_absent_sidecars


def test_evidence_envelope_rejects_local_path_leaks_and_invalid_metrics(tmp_path):
    d = _sample_draft(tmp_path, ready=True)
    art_dir = tmp_path / "artifacts"
    step_dig = H.artifact_digest(art_dir / "part.step", role="step")

    for bad_path in (
        r"C:\Users\demo\secret.step",
        "/home/demo/secret.step",
        "/Users/demo/secret.step",
        "/tmp/secret.step",
        "/var/log/secret.log",
        "/etc/passwd",
        "/mnt/c/secret.step",
        "/data/secret.step",
        "../escape.step",
    ):
        with pytest.raises(ValueError):
            H.ArtifactDigest(rel_path=bad_path, sha256="a" * 64, size_bytes=1, role="step", exists_verified=True)

        with pytest.raises(ValueError, match="local path"):
            H.build_evidence_envelope(
                draft=d,
                artifacts=[step_dig],
                metadata={"host_path": bad_path} if ".." not in bad_path else {"host_path": "/tmp/escape.step"},
            )

        with pytest.raises(ValueError, match="local path"):
            H.build_evidence_envelope(
                draft=d,
                artifacts=[step_dig],
                metrics={"source": bad_path} if ".." not in bad_path else {"source": "C:\\Users\\a"},
            )

    # a local prefix inside a relative path or URL is not a host path (MFGR_DATA_DIR=/data)
    for fine in ("exports/data/part.step", "https://shop.example/data/x.pdf", "see docs/var/notes", "metadata/tmp/x"):
        env = H.build_evidence_envelope(draft=d, artifacts=[step_dig], metadata={"note": fine})
        assert env.metadata["note"] == fine
    for leak in ("failed reading /data/drafts/x.step", "path='/data/x'", "(/home/demo/x)"):
        with pytest.raises(ValueError, match="local path"):
            H.build_evidence_envelope(draft=d, artifacts=[step_dig], metadata={"note": leak})

    with pytest.raises(ValueError, match="non-finite"):
        H.build_evidence_envelope(draft=d, artifacts=[step_dig], metrics={"score": float("nan")})

    with pytest.raises(ValueError, match="cannot pass"):
        H.build_evidence_envelope(
            draft=d,
            artifacts=[step_dig],
            measurement_basis="PREDICTION_ONLY",
            evidence_grade="prediction_non_evidentiary",
            result="pass",
        )


# ---------------------------------------------------------------- API & CLI hooks


def test_api_handoff_and_evidence_exports_and_readonly_get(tmp_path):
    client, svc, _ = make_client(tmp_path)
    with client:
        did = upload(client, tmp_path, part_number="SYN-API-1", material="6061-T6", quantity="10")
        audit_before = svc.store._q("SELECT COUNT(*) AS n FROM audit")[0]["n"]

        # Read-only evidence export on draft in review
        r_ev = client.get(f"/api/drafts/{did}/exports/evidence")
        assert r_ev.status_code == 200, r_ev.text
        ev = H.verify_wire_document(r_ev.text)
        assert isinstance(ev, H.EvidenceEnvelopeV1)
        assert ev.result == "fail"
        assert svc.store._q("SELECT COUNT(*) AS n FROM audit")[0]["n"] == audit_before

        # Handoff rejected (409) before approval
        r_unappr = client.get(f"/api/drafts/{did}/exports/handoff")
        assert r_unappr.status_code == 409

        # Approve draft, then export handoff
        r_app = client.post(
            f"/api/drafts/{did}/approve",
            json={
                "user": "j.approver",
                "accept": [
                    {"ref": "op:20", "reason": "verified cycle time", "confirm": True},
                    {"ref": "char:C002", "reason": "default tol accepted", "confirm": True},
                ],
            },
        )
        assert r_app.status_code == 200, r_app.text

        r_hoff = client.get(f"/api/drafts/{did}/exports/handoff")
        assert r_hoff.status_code == 200, r_hoff.text
        hoff = H.verify_wire_document(r_hoff.text)
        assert isinstance(hoff, H.ManufacturingHandoffV1)
        assert hoff.part_number == "SYN-API-1"
        assert hoff.signoff.signer.name == "j.approver"
        assert hoff.signoff.payload_sha256 == hoff.expected_payload_sha256()


def test_handoff_cli_round_trip(tmp_path):
    d = _sample_draft(tmp_path, family="machined")
    art_dir = tmp_path / "artifacts"
    draft_json = art_dir / "draft.json"
    shop_json = tmp_path / "shop.json"
    handoff_json = tmp_path / "out" / "handoff.json"
    evidence_json = tmp_path / "out" / "evidence.json"

    draft_json.write_text(d.model_dump_json(indent=2), encoding="utf-8")
    shop_json.write_text(_shop().model_dump_json(indent=2), encoding="utf-8")

    assert H.main(["handoff", str(draft_json), "--out", str(handoff_json), "--shop", str(shop_json)]) == 0
    assert H.main(["evidence", "--draft", str(draft_json), "--out", str(evidence_json)]) == 0
    assert H.main(["verify", str(handoff_json)]) == 0
    assert H.main(["verify", str(evidence_json)]) == 0

    proc = subprocess.run(
        [sys.executable, "-m", "mfgr.exports.handoff", "verify", str(handoff_json)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "verified ManufacturingHandoffV1" in proc.stdout


# ---------------------------------------------------------------- AST firewall


FORBIDDEN_NAMES = ("thornveil", "quotepro", "datum_cev", "linetwin", "physics_vv", "qa_cell", "alembic", "lanchester")
_ROOT = Path(__file__).resolve().parents[1]


def _forbidden_import(name: str) -> bool:
    # the open core imports none of the listed packages, and not Datum either (it is a peer, not a dependency)
    top = name.split(".")[0].lower()
    return top == "datum" or any(top == f or top.startswith(f) for f in FORBIDDEN_NAMES)


def test_ast_firewall_zero_proprietary_or_external_imports_in_src_mfgr():
    src_root = _ROOT / "src" / "mfgr"
    violations: list[str] = []

    for py_file in sorted(src_root.rglob("*.py")):
        rel = py_file.relative_to(src_root).as_posix()
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if _forbidden_import(alias.name):
                        violations.append(f"{rel}:{node.lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and _forbidden_import(node.module or ""):
                    violations.append(f"{rel}:{node.lineno}: from {node.module} import ...")
            elif isinstance(node, ast.Call):
                fn = node.func
                is_dyn_import = (isinstance(fn, ast.Name) and fn.id == "__import__") or (
                    isinstance(fn, ast.Attribute) and fn.attr == "import_module"
                )
                if is_dyn_import and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    if _forbidden_import(node.args[0].value):
                        violations.append(f"{rel}:{node.lineno}: dynamic import {node.args[0].value!r}")

    assert not violations, "Apache-2.0 AST firewall violation(s):\n" + "\n".join(violations)


def _published_files() -> list[Path]:
    """Everything that ships as source, docs or schema: src/, docs/, any schemas/ folder,
    *.schema.json anywhere, and the top-level Markdown files."""
    skip = {".git", "node_modules", "dist", ".venv", "out", "tests"}
    files: set[Path] = set()
    for top in ("src", "docs", "schemas"):
        d = _ROOT / top
        if d.is_dir():
            files |= {p for p in d.rglob("*") if p.is_file()}
    for p in _ROOT.rglob("*"):
        if skip & set(p.relative_to(_ROOT).parts):
            continue
        if p.is_file() and (p.name.endswith(".schema.json") or "schemas" in p.relative_to(_ROOT).parts[:-1]):
            files.add(p)
    files |= {p for p in _ROOT.glob("*.md") if p.is_file()}
    return sorted(files)


def test_no_proprietary_names_in_src_docs_or_schemas():
    files = _published_files()
    assert any(p.name == "handoff.py" for p in files)  # the scan really covers src
    violations: list[str] = []
    for p in files:
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        low = text.lower()
        for name in FORBIDDEN_NAMES:
            i = low.find(name)
            if i >= 0:
                line = low.count("\n", 0, i) + 1
                violations.append(f"{p.relative_to(_ROOT).as_posix()}:{line}: {name!r}")
    assert not violations, "proprietary name(s) in published files:\n" + "\n".join(violations)


def _envelope_with_producer(tmp_path, producer: str) -> H.EvidenceEnvelopeV1:
    d = _sample_draft(tmp_path, ready=True)
    env = H.build_evidence_envelope(draft=d, artifacts=[H.artifact_digest(tmp_path / "artifacts" / "part.step", role="step")])
    body = env.model_dump(mode="json")
    body["producer_system"] = producer
    return H.EvidenceEnvelopeV1.model_validate(body)


@pytest.mark.parametrize("bad", ["thornveil", "x-", "X-SHOP", "datum-cev", "x-" + "a" * 64, "opentraveler ", "x-_lead"])
def test_producer_system_rejects_names_outside_the_pattern(tmp_path, bad):
    with pytest.raises(ValueError, match="producer_system"):
        _envelope_with_producer(tmp_path, bad)


@pytest.mark.parametrize("good", ["opentraveler", "datum", "x-acme", "x-0shop_2", "x-" + "a" * 63])
def test_producer_system_accepts_the_open_names(tmp_path, good):
    assert _envelope_with_producer(tmp_path, good).producer_system == good
