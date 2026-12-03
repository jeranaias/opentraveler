"""Fake drafting stages and a fake Carbon backend for the API and MCP tests."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from mfgr import pipeline
from mfgr.api.app import create_app
from mfgr.api.carbon import CarbonConfig, basic_release
from mfgr.api.service import Service
from mfgr.api.store import Store
from mfgr.carbon.base import CarbonBackend
from mfgr.model import (BBox, Characteristic, Confidence, Drawing, DrawingDimension, Feature,
                        FeatureKind, InspectionPlan, Material, Operation, PartGeometry, PartInput,
                        Routing, SamplingRule, ShopConfig, StockKind, Vec3, WorkCenter)

STEP_BYTES = b"ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n"


def shop() -> ShopConfig:
    def wc(i, kind, proc):
        return WorkCenter(id=i, name=i.upper(), process_id=proc, process_name=proc, kind=kind,
                          max_envelope_mm=(1000, 500, 500), labor_rate_per_hr=60,
                          machine_rate_per_hr=90, default_setup_min=30)

    return ShopConfig(name="Test shop",
                      work_centers=[wc("saw1", "saw", "p_saw"), wc("vmc1", "mill_3ax", "p_mill"),
                                    wc("vmc2", "mill_3ax", "p_mill2"), wc("qc1", "inspect", "p_insp")],
                      materials=[Material(code="6061-T6", name="Al 6061-T6", density_g_cm3=2.7,
                                          machinability=1.0)])


def analyze(step_path: str, out_dir: str) -> PartGeometry:
    glb = Path(out_dir) / "model.glb"
    glb.write_bytes(b"glTF-fake")
    return PartGeometry(
        source_file=step_path, bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=100, y=60, z=20)),
        volume_mm3=100000, surface_area_mm2=20000, face_count=12, is_rotational=False,
        is_sheet_metal=False, stock=StockKind.plate, stock_size_mm=(105, 65, 25),
        removed_volume_mm3=70625,
        features=[Feature(id="F001", kind=FeatureKind.through_hole, params={"diameter": 10.0},
                          axis=Vec3(x=0, y=0, z=1))],
        glb_path=str(glb))


def conf(ready: bool, *reasons: str) -> Confidence:
    return Confidence(score=0.95 if ready else 0.5, ready=ready, reasons=list(reasons))


def draft_routing(part: PartInput, geo: PartGeometry, shop: ShopConfig, history=None) -> Routing:
    qs = []
    if part.material is None:
        qs.append("Material not specified")
    if part.quantity is None:
        qs.append("Typical lot size not specified")
    mill_min = 12.0 if part.material is None else 9.5
    return Routing(part_number=part.part_number, revision=part.revision, questions=qs, operations=[
        Operation(seq=10, work_center_id="saw1", process_id="p_saw", description="Saw stock",
                  setup_min=10, run_min_per_part=2, machine_min_per_part=2, confidence=conf(True)),
        Operation(seq=20, work_center_id="vmc1", process_id="p_mill", description="Mill all features",
                  setup_min=45, run_min_per_part=mill_min, machine_min_per_part=mill_min,
                  feature_ids=["F001"], confidence=conf(False, "time estimates disagree by 40%")),
        Operation(seq=30, work_center_id="qc1", process_id="p_insp", description="Final inspection",
                  setup_min=0, run_min_per_part=5, machine_min_per_part=0, confidence=conf(True)),
    ])


def draft_plan(part: PartInput, geo: PartGeometry, routing: Routing) -> InspectionPlan:
    return InspectionPlan(part_number=part.part_number, revision=part.revision, characteristics=[
        Characteristic(id="C001", feature_id="F001", description="Hole dia 10.00", nominal=10.0,
                       plus=0.1, minus=0.1, gauge="pin gauge", sampling=SamplingRule(kind="first_last"),
                       operation_seq=20, confidence=conf(True)),
        Characteristic(id="C002", description="Overall length 100.00", nominal=100.0, plus=0.2,
                       minus=0.2, gauge="caliper", sampling=SamplingRule(kind="first_last"),
                       operation_seq=20, confidence=conf(False, "default tolerance, no PMI")),
    ])


def draft_drawing(part: PartInput, step_path: str, geo: PartGeometry, plan: InspectionPlan,
                  out_dir: str) -> Drawing:
    out = Path(out_dir)
    for ext in ("svg", "pdf", "dxf"):
        (out / f"drawing.{ext}").write_text(
            f"{ext} {part.part_number} " + " ".join(f"{c.id}={c.nominal}" for c in plan.characteristics))
    return Drawing(part_number=part.part_number, revision=part.revision, views=["front", "top", "iso"],
                   dimensions=[DrawingDimension(characteristic_id=c.id, view="front",
                                                text=f"{c.nominal:.2f}", balloon=i + 1)
                               for i, c in enumerate(plan.characteristics)],
                   svg_path=str(out / "drawing.svg"), pdf_path=str(out / "drawing.pdf"),
                   dxf_path=str(out / "drawing.dxf"), checks={"all_characteristics_dimensioned": True},
                   confidence=conf(True))


def fake_stages(**kw) -> pipeline.Stages:
    return pipeline.Stages(analyze=analyze, draft_routing=draft_routing, draft_plan=draft_plan,
                           draft_drawing=draft_drawing, shop=shop).with_(**kw)


class FakeBackend(CarbonBackend):
    """Idempotent fake Carbon. ``fail`` makes the named step raise."""

    def __init__(self, fail: str | None = None):
        self.fail = fail
        self.calls: list[str] = []
        self.items: dict[tuple, str] = {}
        self.ops: dict[str, list] = {}
        self.chars: dict[str, list] = {}
        self.active: set[str] = set()

    def _c(self, name):
        self.calls.append(name)
        if self.fail == name:
            raise RuntimeError(f"{name} exploded")

    def ensure_shop(self, shop):
        self._c("ensure_shop")
        return {w.id: "C-" + w.id for w in shop.work_centers}

    def upsert_part(self, part):
        self._c("upsert_part")
        return self.items.setdefault((part.part_number, part.revision), f"item-{len(self.items) + 1}")

    def draft_make_method(self, item_id):
        self._c("draft_make_method")
        return "mm-" + item_id

    def replace_operations(self, make_method_id, ops, wc_map):
        self._c("replace_operations")
        self.ops[make_method_id] = [o.model_dump() for o in ops]
        return [f"{make_method_id}-{o.seq}" for o in ops]

    def replace_inspection_plan(self, item_id, chars):
        self._c("replace_inspection_plan")
        self.chars[item_id] = [c.model_dump() for c in chars]
        return "ip-" + item_id

    def activate(self, make_method_id, inspection_plan_id):
        self._c("activate")
        self.active |= {make_method_id, inspection_plan_id}

    def read_back(self, item_id):
        self._c("read_back")
        return {"operations": self.ops.get("mm-" + item_id, []), "characteristics": self.chars.get(item_id, [])}


def passing_checker(d) -> dict:
    """The checker gate, as passed: the fake drawing is not a real sheet to lint."""
    return {"ok": True, "critical": 0, "major": 0, "minor": 0}


def make_client(tmp_path: Path, backend: CarbonBackend | None = None, stages=None, checker=passing_checker):
    backend = backend or FakeBackend()
    svc = Service(store=Store(tmp_path / "db.sqlite3"), data_dir=tmp_path / "data",
                  stages=stages or fake_stages(), carbon=CarbonConfig(backend="mock"),
                  backend_factory=lambda cfg: backend,
                  # the Carbon module may ship its own release(); pin the local sequence so the
                  # fake backend's behaviour is what the tests assert
                  release_impl=basic_release, drawing_checker=checker,
                  # drafting inline, as these tests assert right after the upload; the job
                  # runner (worker processes) has its own tests
                  use_pool=False)
    client = TestClient(create_app(svc, web_dist=False))
    return client, svc, backend


def upload(client: TestClient, tmp_path: Path, name="bracket.step", **form) -> str:
    data = {"part_number": "BRK-100", "revision": "A", "description": "Bracket", **form}
    r = client.post("/parts", data=data, files={"file": (name, STEP_BYTES, "application/step")})
    assert r.status_code == 202, r.text
    return r.json()["draft_id"]
