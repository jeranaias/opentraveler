"""Synthetic tests for Part Traveler PDF layout, Code-128 barcode fitting, page size,
process-appropriate stock blocks, Gauge/Sampling wrapping, balloon ordering, batch cure
lot hours, header metadata, and metric units precision.

All fixtures use 100% synthetic round-number parts (Apache-2.0 clean-room).
"""

from __future__ import annotations

import base64
import math
import re
import zlib
from dataclasses import dataclass
from pathlib import Path

import pytest
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics

from mfgr.exports import traveler
from mfgr.exports import units as U
from mfgr.model import (
    BBox,
    Characteristic,
    Confidence,
    Draft,
    DraftStatus,
    Drawing,
    DrawingDimension,
    DraftingProfile,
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
    TitleBlockOptions,
    Vec3,
    WorkCenter,
)

# ------------------------------------------------------------------ PDF inspection helpers

_FONT_MAP = {
    "F1": "Helvetica",
    "F2": "Helvetica-Bold",
    "F3": "Helvetica-Oblique",
    "F4": "Helvetica-BoldOblique",
}


@dataclass(frozen=True)
class PdfRect:
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0


@dataclass(frozen=True)
class PdfTextSpan:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    font_size: float


def _matmul(m1: tuple[float, ...], m2: tuple[float, ...]) -> tuple[float, ...]:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def _apply(m: tuple[float, ...], x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return a * x + c * y + e, b * x + d * y + f


def _unescape_pdf_str(raw: str) -> str:
    out: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "\\" and i + 1 < n:
            nxt = raw[i + 1]
            if nxt in ("n", "r", "t", "b", "f", "(", ")", "\\"):
                out.append({"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f"}.get(nxt, nxt))
                i += 2
                continue
            if nxt in "01234567":
                oct_digits = raw[i + 1 : i + 4]
                m = re.match(r"[0-7]{1,3}", oct_digits)
                if m:
                    out.append(chr(int(m.group(0), 8)))
                    i += 1 + len(m.group(0))
                    continue
        out.append(ch)
        i += 1
    return "".join(out)


def _extract_streams(raw: bytes) -> list[str]:
    streams: list[str] = []
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", raw, re.S):
        data = m.group(1).strip()
        if data.endswith(b"~>"):
            data = base64.a85decode(b"".join(data[:-2].split()))
        try:
            streams.append(zlib.decompress(data).decode("latin-1"))
        except zlib.error:
            streams.append(data.decode("latin-1"))
    return streams


def _parse_pdf(path: Path) -> tuple[tuple[float, float], list[PdfRect], list[PdfTextSpan], str]:
    """Parse MediaBox, filled bar rectangles, and positioned text spans from a ReportLab PDF."""
    raw = path.read_bytes()
    mb = re.search(rb"/MediaBox\s*\[\s*([0-9.+-]+)\s+([0-9.+-]+)\s+([0-9.+-]+)\s+([0-9.+-]+)\s*\]", raw)
    assert mb is not None, "PDF missing /MediaBox"
    x0, y0, x1, y1 = (float(mb.group(i)) for i in range(1, 5))
    page_size = (x1 - x0, y1 - y0)

    streams = _extract_streams(raw)
    rects: list[PdfRect] = []
    spans: list[PdfTextSpan] = []

    num = r"[+-]?(?:\d+\.?\d*|\.\d+)"
    token_re = re.compile(
        rf"(?P<cm>{num}\s+{num}\s+{num}\s+{num}\s+{num}\s+{num}\s+cm\b)"
        rf"|(?P<re>{num}\s+{num}\s+{num}\s+{num}\s+re\b)"
        rf"|(?P<tf>/[A-Za-z0-9]+\s+{num}\s+Tf\b)"
        rf"|(?P<tl>{num}\s+TL\b)"
        rf"|(?P<tm>{num}\s+{num}\s+{num}\s+{num}\s+{num}\s+{num}\s+Tm\b)"
        rf"|(?P<td>{num}\s+{num}\s+T[dD]\b)"
        rf"|(?P<tj>\((?:\\.|[^\\()])*\)\s*Tj\b)"
        rf"|(?P<tstar>\bT\*)"
        rf"|(?P<bt>\bBT\b)"
        rf"|(?P<q>\bq\b)"
        rf"|(?P<Q>\bQ\b)"
    )

    for stream in streams:
        ctm: tuple[float, ...] = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        stack: list[tuple[float, ...]] = []
        tm: tuple[float, ...] = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        tlm: tuple[float, ...] = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        font_name = "Helvetica"
        font_size = 8.0
        leading = 10.0

        for m in token_re.finditer(stream):
            kind = m.lastgroup
            tok = m.group(0)
            if kind == "q":
                stack.append(ctm)
            elif kind == "Q":
                if stack:
                    ctm = stack.pop()
            elif kind == "cm":
                vals = tuple(float(x) for x in tok.split()[:6])
                ctm = _matmul(ctm, vals)
            elif kind == "re":
                rx, ry, rw, rh = (float(x) for x in tok.split()[:4])
                p0 = _apply(ctm, rx, ry)
                p1 = _apply(ctm, rx + rw, ry + rh)
                rects.append(PdfRect(min(p0[0], p1[0]), min(p0[1], p1[1]), max(p0[0], p1[0]), max(p0[1], p1[1])))
            elif kind == "bt":
                tm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
                tlm = tm
            elif kind == "tf":
                parts = tok.split()
                font_name = _FONT_MAP.get(parts[0].lstrip("/"), "Helvetica")
                font_size = float(parts[1])
            elif kind == "tl":
                leading = float(tok.split()[0])
            elif kind == "tm":
                tm = tuple(float(x) for x in tok.split()[:6])
                tlm = tm
            elif kind == "td":
                parts = tok.split()
                tx, ty = float(parts[0]), float(parts[1])
                tlm = _matmul(tlm, (1.0, 0.0, 0.0, 1.0, tx, ty))
                tm = tlm
            elif kind == "tstar":
                tlm = _matmul(tlm, (1.0, 0.0, 0.0, 1.0, 0.0, -leading))
                tm = tlm
            elif kind == "tj":
                inner = tok[1 : tok.rfind(")")]
                txt = _unescape_pdf_str(inner)
                if not txt:
                    continue
                gx, gy = _apply(_matmul(ctm, tm), 0.0, 0.0)
                w = pdfmetrics.stringWidth(txt, font_name, font_size)
                spans.append(PdfTextSpan(txt, gx, gy, gx + w, gy + font_size, font_size))
                tm = _matmul(tm, (1.0, 0.0, 0.0, 1.0, w, 0.0))

    full_text = " ".join(s.text for s in spans)
    return page_size, rects, spans, full_text


# ------------------------------------------------------------------ Synthetic shop & drafts

def _conf(ready: bool = True) -> Confidence:
    return Confidence(score=0.95 if ready else 0.4, ready=ready, reasons=[] if ready else ["review"])


def _wc(wid: str, kind: str, proc: str, lab: float = 50.0, mach: float = 40.0) -> WorkCenter:
    return WorkCenter(
        id=wid,
        name=f"{wid} Station",
        process_id=proc,
        process_name=proc,
        kind=kind,
        max_envelope_mm=(2500.0, 1250.0, 500.0),
        labor_rate_per_hr=lab,
        machine_rate_per_hr=mach,
        default_setup_min=15.0,
    )


def _shop(units: str = "mm", currency: str = "AUD") -> ShopConfig:
    s = ShopConfig(
        name="Synthetic Aero Fab",
        work_centers=[
            _wc("RTR-01", "router", "P-RTR", 60.0, 25.0),
            _wc("MILL-01", "mill_3ax", "P-MILL", 70.0, 50.0),
            _wc("FDM-01", "print_fdm", "P-PRT", 45.0, 10.0),
            _wc("LAY-01", "layup", "P-LAY", 65.0, 10.0),
            _wc("OVEN-01", "cure", "P-CURE", 65.0, 12.0),
            _wc("RECV-01", "receiving", "P-RECV", 45.0, 0.0),
            _wc("QC-01", "inspect", "P-QC", 55.0, 5.0),
        ],
        materials=[
            Material(code="G10-635", name="G10 glass-epoxy sheet 6.35 mm", density_g_cm3=1.85, machinability=0.7),
            Material(code="AL6061-T6", name="Aluminium 6061-T6 plate", density_g_cm3=2.70, machinability=1.0),
            Material(code="COMP-SHELL", name="E-glass / foam-core laminate", density_g_cm3=0.45, machinability=1.2),
            Material(code="ASA-STD", name="ASA filament", density_g_cm3=1.07, machinability=1.3),
        ],
        drafting=DraftingProfile(units=units),  # type: ignore[arg-type]
        title_block=TitleBlockOptions(
            owner="Synthetic Systems Corp",
            show_mass=True,
            show_project=True,
            pdf_author="Synthetic Systems Corp",
            pdf_creator="OpenTraveler",
        ),
    )
    object.__setattr__(s, "currency", currency)
    return s


def _char(
    cid: str,
    desc: str,
    nom: float,
    plus: float = 0.1,
    minus: float = 0.1,
    *,
    gauge: str = "caliper",
    seq: int | None = 10,
    critical: bool = False,
    unit: str = "mm",
    sampling: str = "first_last",
) -> Characteristic:
    return Characteristic(
        id=cid,
        feature_id="F001",
        description=desc,
        nominal=nom,
        plus=plus,
        minus=minus,
        unit=unit,  # type: ignore[arg-type]
        gauge=gauge,
        sampling=SamplingRule(kind=sampling),  # type: ignore[arg-type]
        operation_seq=seq,
        critical=critical,
        confidence=_conf(),
    )


def _draft_routed_panel() -> Draft:
    geo = PartGeometry(
        source_file="SYN-PANEL-101.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=300, y=150, z=6.35)),
        volume_mm3=300.0 * 150.0 * 6.35,
        surface_area_mm2=2.0 * (300 * 150 + 300 * 6.35 + 150 * 6.35),
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        sheet_thickness_mm=6.35,
        stock=StockKind.sheet,
        stock_size_mm=(300.0, 150.0, 6.35),
        removed_volume_mm3=0.0,
        features=[],
    )
    part = PartInput(
        part_number="SYN-PANEL-101",
        revision="B",
        description="Synthetic flat structural panel",
        material="G10-635",
        quantity=20,
        finish="Deburr edges",
        step_path="SYN-PANEL-101.step",
        process_family="routed_panel",
        project="SYN-DEMO-01",
        customer="Synthetic Systems Corp",
        notes=["Process spec: SYN-PS-03 CNC routing", "Break sharp edges 0.2 mm"],
    )
    ops = [
        Operation(seq=10, work_center_id="RTR-01", process_id="P-RTR", description="Route profile from 6.35 mm sheet",
                  setup_min=15.0, run_min_per_part=2.0, machine_min_per_part=4.0,
                  inspection_characteristic_ids=["C001", "C002", "C003"], confidence=_conf()),
        Operation(seq=20, work_center_id="QC-01", process_id="P-QC", description="Final inspection",
                  setup_min=5.0, run_min_per_part=1.5, machine_min_per_part=0.0, confidence=_conf()),
    ]
    # Deliberately out of balloon order in the inspection list to verify ascending sort (1, 2, 3, unballooned)
    chars = [
        _char("C001", "Overall length 300.00", 300.0, 0.2, 0.2, gauge="calibrated height gauge", seq=10),
        _char("C002", "Panel thickness 6.35", 6.35, 0.15, 0.15, gauge="digital micrometer", seq=10, critical=True),
        _char("C003", "Overall width 150.00", 150.0, 0.2, 0.2, gauge="caliper", seq=10),
        _char("C004", "Surface cleanliness visual check", 1.0, 0.0, 0.0, gauge="visual", seq=20, unit="ea"),
    ]
    dims = [
        DrawingDimension(characteristic_id="C001", view="top", text="300", balloon=3),
        DrawingDimension(characteristic_id="C002", view="front", text="6.35", balloon=1),
        DrawingDimension(characteristic_id="C003", view="top", text="150", balloon=2),
    ]
    drw = Drawing(part_number="SYN-PANEL-101", revision="B", views=["front", "top"], dimensions=dims,
                  svg_path="d.svg", pdf_path="d.pdf", dxf_path="d.dxf", confidence=_conf())
    return Draft(
        id="syn-panel-1",
        part=part,
        geometry=geo,
        routing=Routing(part_number="SYN-PANEL-101", revision="B", family="routed_panel", operations=ops),
        inspection=InspectionPlan(part_number="SYN-PANEL-101", revision="B", characteristics=chars),
        drawing=drw,
        status=DraftStatus.approved,
        approved_by="a.reviewer",
        approved_at="2026-12-01T08:00:00Z",
    )


def _draft_machined_long_pn() -> Draft:
    geo = PartGeometry(
        source_file="SYN-BRACKET-0102-B.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=120, y=40, z=12)),
        volume_mm3=40000.0,
        surface_area_mm2=14000.0,
        face_count=12,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(125.0, 45.0, 15.0),
        removed_volume_mm3=17000.0,
        features=[],
    )
    part = PartInput(
        part_number="SYN-BRACKET-0102-B",
        revision="C",
        description="Machined mounting bracket",
        material="AL6061-T6",
        quantity=10,
        finish="Clear anodize",
        step_path="SYN-BRACKET-0102-B.step",
        project="SYN-DEMO-01",
        customer="Synthetic Systems Corp",
    )
    ops = [
        Operation(seq=10, work_center_id="MILL-01", process_id="P-MILL", description="CNC mill profile and bores",
                  setup_min=45.0, run_min_per_part=3.0, machine_min_per_part=9.0,
                  inspection_characteristic_ids=["C001", "C002"], confidence=_conf()),
    ]
    chars = [
        _char("C001", "Bore dia 10.00 H7", 10.0, 0.015, 0.0, gauge="Calibrated digital caliper / pin gauge", seq=10,
              critical=True),
        _char("C002", "Overall length 120.00", 120.0, 0.1, 0.1, gauge="caliper", seq=10),
    ]
    dims = [
        DrawingDimension(characteristic_id="C002", view="front", text="120", balloon=1),
        DrawingDimension(characteristic_id="C001", view="front", text="Ø10 H7", balloon=2),
    ]
    drw = Drawing(part_number="SYN-BRACKET-0102-B", revision="C", views=["front"], dimensions=dims,
                  svg_path="d.svg", pdf_path="d.pdf", dxf_path="d.dxf", confidence=_conf())
    return Draft(
        id="syn-mach-1",
        part=part,
        geometry=geo,
        routing=Routing(part_number="SYN-BRACKET-0102-B", revision="C", family="machined", operations=ops),
        inspection=InspectionPlan(part_number="SYN-BRACKET-0102-B", revision="C", characteristics=chars),
        drawing=drw,
        status=DraftStatus.approved,
        approved_by="a.reviewer",
        approved_at="2026-12-01T08:00:00Z",
    )


def _draft_printed_cover() -> Draft:
    sp = PrintSpec(
        printer="FDM-01",
        process="FDM",
        material="ASA",
        layer_mm=0.20,
        walls=3,
        top_layers=4,
        bottom_layers=4,
        infill_pct=25.0,
        infill_pattern="gyroid",
        orientation="+z",
        supports="none",
        sources={"printer": "shop printer", "process": "part", "material": "part", "layer_mm": "part"},
    )
    geo = PartGeometry(
        source_file="SYN-PRINT-301.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=100, y=60, z=20)),
        volume_mm3=22000.0,
        surface_area_mm2=14000.0,
        face_count=18,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.bar_round,
        stock_size_mm=(105.0, 65.0, 25.0),
        removed_volume_mm3=0.0,
        features=[],
    )
    part = PartInput(
        part_number="SYN-PRINT-301",
        revision="A",
        description="Synthetic printed sensor cover",
        material="ASA-STD",
        quantity=15,
        mass_kg=0.024,
        step_path="SYN-PRINT-301.step",
        process_family="printed",
        print_spec=sp,
    )
    ops = [
        Operation(seq=10, work_center_id="FDM-01", process_id="P-PRT", description="Print cover in ASA",
                  setup_min=10.0, run_min_per_part=2.0, machine_min_per_part=40.0, confidence=_conf()),
    ]
    chars = [_char("C001", "Overall length 100.00", 100.0, 0.3, 0.3, gauge="caliper", seq=10)]
    dims = [DrawingDimension(characteristic_id="C001", view="front", text="100", balloon=1)]
    drw = Drawing(part_number="SYN-PRINT-301", revision="A", views=["front"], dimensions=dims,
                  svg_path="d.svg", pdf_path="d.pdf", dxf_path="d.dxf", confidence=_conf())
    return Draft(
        id="syn-prt-1",
        part=part,
        geometry=geo,
        routing=Routing(part_number="SYN-PRINT-301", revision="A", family="printed", operations=ops, print_spec=sp),
        inspection=InspectionPlan(part_number="SYN-PRINT-301", revision="A", characteristics=chars),
        drawing=drw,
        status=DraftStatus.approved,
        approved_by="a.reviewer",
        approved_at="2026-12-01T08:00:00Z",
    )


def _draft_moulded_shell() -> Draft:
    geo = PartGeometry(
        source_file="SYN-SHELL-105.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=400, y=240, z=90)),
        volume_mm3=180000.0,
        surface_area_mm2=240000.0,
        face_count=20,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(410.0, 250.0, 95.0),
        removed_volume_mm3=0.0,
        features=[],
    )
    part = PartInput(
        part_number="SYN-SHELL-105",
        revision="A",
        description="Synthetic moulded fairing shell",
        material="COMP-SHELL",
        quantity=20,
        shell_thickness_mm=1.25,
        step_path="SYN-SHELL-105.step",
        process_family="moulded_shell",
        project="SYN-DEMO-01",
        customer="Synthetic Systems Corp",
    )
    object.__setattr__(part, "ply_schedule", "[0/90, +/-45, 0/90] E-glass 200 gsm")
    object.__setattr__(part, "cure_cycle", "60 C 4 h ramp 2 C/min vacuum bag")
    object.__setattr__(part, "mold_ref", "TOOL-MOLD-105")
    ops = [
        Operation(seq=10, work_center_id="LAY-01", process_id="P-LAY", description="Lay up shell in mould",
                  setup_min=20.0, run_min_per_part=25.0, machine_min_per_part=25.0, confidence=_conf()),
        Operation(seq=20, work_center_id="OVEN-01", process_id="P-CURE", description="Batch oven cure",
                  setup_min=10.0, run_min_per_part=0.0, machine_min_per_part=240.0, confidence=_conf()),
    ]
    chars = [
        _char("C001", "Wall thickness at 6 points", 1.25, 0.15, 0.15, gauge="ultrasonic thickness gauge", seq=20),
        _char("C002", "Tap test: no voids", 1.0, 0.0, 0.0, gauge="tap hammer", seq=20, unit="ea"),
    ]
    dims = [
        DrawingDimension(characteristic_id="C002", view="notes", text="TAP TEST", balloon=2),
        DrawingDimension(characteristic_id="C001", view="notes", text="WALL 1.25", balloon=1),
    ]
    drw = Drawing(part_number="SYN-SHELL-105", revision="A", views=["front"], dimensions=dims,
                  svg_path="d.svg", pdf_path="d.pdf", dxf_path="d.dxf", confidence=_conf())
    return Draft(
        id="syn-shell-1",
        part=part,
        geometry=geo,
        routing=Routing(part_number="SYN-SHELL-105", revision="A", family="moulded_shell", operations=ops),
        inspection=InspectionPlan(part_number="SYN-SHELL-105", revision="A", characteristics=chars),
        drawing=drw,
        status=DraftStatus.approved,
        approved_by="a.reviewer",
        approved_at="2026-12-01T08:00:00Z",
    )


def _draft_buy_actuator() -> Draft:
    geo = PartGeometry(
        source_file="SYN-SERVO-501.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=40, y=20, z=38)),
        volume_mm3=30400.0,
        surface_area_mm2=6160.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.bar_rect,
        stock_size_mm=(45.0, 25.0, 42.0),
        removed_volume_mm3=0.0,
        features=[],
    )
    part = PartInput(
        part_number="SYN-SERVO-501",
        revision="A",
        description="Synthetic COTS rotary actuator",
        material=None,
        quantity=10,
        make_buy="buy",
        supplier="Acme Motion Systems",
        mpn="AMS-ROT-501",
        mass_kg=0.065,
        step_path="SYN-SERVO-501.step",
        project="SYN-DEMO-01",
        customer="Synthetic Systems Corp",
    )
    object.__setattr__(part, "unit_cost", 42.50)
    ops = [
        Operation(seq=10, work_center_id="RECV-01", process_id="P-RECV", description="Incoming receiving inspection",
                  setup_min=5.0, run_min_per_part=2.0, machine_min_per_part=0.0, confidence=_conf()),
    ]
    chars = [
        _char("C001", "Verify mounting hole spacing", 48.0, 0.2, 0.2,
              gauge="Calibrated digital caliper / pin gauge", seq=10, sampling="first_last"),
        _char("C002", "Verify shaft spline concentricity", 6.0, 0.05, 0.05,
              gauge="Ultrasonic / calibrated optical comparator gauge", seq=10, critical=True, sampling="all"),
        _char("C003", "Check part mass on calibrated balance", 0.065, 0.003, 0.003,
              gauge="Calibrated analytical balance 0.1 g resolution", seq=10, unit="kg", sampling="first_last"),
    ]
    dims = [
        DrawingDimension(characteristic_id="C003", view="notes", text="MASS", balloon=3),
        DrawingDimension(characteristic_id="C001", view="front", text="48", balloon=1),
        DrawingDimension(characteristic_id="C002", view="front", text="6", balloon=2),
    ]
    drw = Drawing(part_number="SYN-SERVO-501", revision="A", views=[], dimensions=dims,
                  svg_path="", pdf_path="", dxf_path="", confidence=_conf(), required=False)
    return Draft(
        id="syn-buy-1",
        part=part,
        geometry=geo,
        routing=Routing(part_number="SYN-SERVO-501", revision="A", family="buy", operations=ops),
        inspection=InspectionPlan(part_number="SYN-SERVO-501", revision="A", kind="receiving", characteristics=chars),
        drawing=drw,
        status=DraftStatus.approved,
        approved_by="a.reviewer",
        approved_at="2026-12-01T08:00:00Z",
    )


# ------------------------------------------------------------------ Tests

def test_units_length_preserves_two_decimal_metric_thicknesses():
    assert U.length(6.35, "mm") == "6.35"
    assert U.length(3.175, "mm") == "3.18"
    assert U.length(0.68, "mm") == "0.68"
    assert U.length(3.35, "mm") == "3.35"
    assert U.length(6.0, "mm") == "6.0"
    assert U.length(6.00, "mm") == "6.0"
    assert U.length(105.0, "mm") == "105.0"
    assert U.length(6.35, "in") == "0.250"
    assert U.length(6.35, "mm", decimals=1) == "6.3"


def test_metric_a4_and_imperial_letter_page_sizes(tmp_path):
    metric_shop = _shop(units="mm")
    imperial_shop = _shop(units="in")
    d = _draft_routed_panel()

    p_a4 = traveler.write_traveler(d, tmp_path / "metric.pdf", metric_shop, invariant=True)
    (w_a4, h_a4), _, _, _ = _parse_pdf(p_a4)
    assert sorted((w_a4, h_a4)) == pytest.approx((595.28, 841.89), abs=1.0)
    assert w_a4 > h_a4  # landscape A4

    p_let = traveler.write_traveler(d, tmp_path / "imperial.pdf", imperial_shop, units="in", invariant=True)
    (w_let, h_let), _, _, _ = _parse_pdf(p_let)
    assert sorted((w_let, h_let)) == pytest.approx((612.0, 792.0), abs=1.0)
    assert w_let > h_let  # landscape Letter

    # Explicit override on a metric shop still honors page='letter'
    p_ovr = traveler.write_traveler(d, tmp_path / "override.pdf", metric_shop, page="letter", invariant=True)
    (w_ovr, h_ovr), _, _, _ = _parse_pdf(p_ovr)
    assert sorted((w_ovr, h_ovr)) == pytest.approx((612.0, 792.0), abs=1.0)


def test_code128_barcode_fits_inside_50mm_cell_across_all_archetypes(tmp_path):
    shop = _shop(units="mm")
    drafts = [
        _draft_routed_panel(),
        _draft_machined_long_pn(),
        _draft_printed_cover(),
        _draft_moulded_shell(),
        _draft_buy_actuator(),
    ]
    cell_w_pt = 50.0 * mm
    right_margin_pt = 12.0 * mm

    for d in drafts:
        # Programmatic barcode width check
        bc = traveler.fit_barcode(f"{d.part.part_number}|{d.part.revision}", cell_w_pt, 10.0 * mm)
        assert bc.width <= cell_w_pt - 8.0 + 1e-6
        assert 0.45 <= bc.barWidth <= 0.90

        pdf_path = traveler.write_traveler(d, tmp_path / f"{d.part.part_number}.pdf", shop, invariant=True)
        (pw, _ph), rects, _spans, _text = _parse_pdf(pdf_path)

        # Barcode bars have height ~= 10 mm (28.35 pt) and narrow widths
        bars = [r for r in rects if abs(r.height - 10.0 * mm) < 1.0 and 0.2 <= r.width <= 12.0]
        assert len(bars) >= 20, f"No barcode bars detected for {d.part.part_number}"
        max_x1 = max(b.x1 for b in bars)
        min_x0 = min(b.x0 for b in bars)
        cell_right = pw - right_margin_pt
        cell_left = cell_right - cell_w_pt
        assert max_x1 <= cell_right - 3.5, f"Barcode clips right border for {d.part.part_number}: {max_x1} > {cell_right}"
        assert min_x0 >= cell_left + 3.5, f"Barcode clips left border for {d.part.part_number}: {min_x0} < {cell_left}"


def test_five_archetypes_stock_blocks_materials_and_metadata(tmp_path):
    shop = _shop(units="mm")

    # 1. Routed panel: exact 6.35 mm preserved (NOT 6.3 mm), Owner/Project/Process Spec/Notes shown
    p_panel = traveler.write_traveler(_draft_routed_panel(), tmp_path / "panel.pdf", shop, invariant=True)
    _, _, _, txt_panel = _parse_pdf(p_panel)
    assert "6.35 mm" in txt_panel
    assert "6.3 mm" not in txt_panel
    assert "Stock Blank" in txt_panel
    assert "Synthetic Systems Corp" in txt_panel
    assert "SYN-DEMO-01" in txt_panel
    assert "SYN-PS-03 CNC routing" in txt_panel
    assert "Break sharp edges 0.2 mm" in txt_panel
    assert "NOT SET" not in txt_panel

    # 2. Buy COTS actuator: NO 'Material: NOT SET', NO raw billet stock; displays Supplier, MPN, Unit cost
    p_buy = traveler.write_traveler(_draft_buy_actuator(), tmp_path / "buy.pdf", shop, invariant=True)
    _, _, _, txt_buy = _parse_pdf(p_buy)
    assert "NOT SET" not in txt_buy
    assert "Per MPN / Spec" in txt_buy
    assert "Acme Motion Systems" in txt_buy
    assert "AMS-ROT-501" in txt_buy
    assert "42.50" in txt_buy
    assert "bar rect" not in txt_buy
    assert "45.0 x 25.0 x 42.0" not in txt_buy

    # 3. Printed cover: Print Spec block (no bar round / plate stock)
    p_prt = traveler.write_traveler(_draft_printed_cover(), tmp_path / "print.pdf", shop, invariant=True)
    _, _, _, txt_prt = _parse_pdf(p_prt)
    assert "Print Spec" in txt_prt
    assert "Layer 0.20 mm" in txt_prt
    assert "Infill 25% gyroid" in txt_prt
    assert "Orient +Z up" in txt_prt
    assert "bar round" not in txt_prt
    assert "105.0 x 65.0 x 25.0" not in txt_prt

    # 4. Moulded shell: Laminate / Tooling with Ply Schedule, Cure Cycle, Core, Mold Ref (no plate stock)
    p_sh = traveler.write_traveler(_draft_moulded_shell(), tmp_path / "shell.pdf", shop, invariant=True)
    _, _, _, txt_sh = _parse_pdf(p_sh)
    assert "Laminate / Tooling" in txt_sh
    assert "[0/90, +/-45, 0/90]" in txt_sh
    assert "60 C 4 h" in txt_sh
    assert "TOOL-MOLD-105" in txt_sh
    assert "410.0 x 250.0 x 95.0" not in txt_sh

    # 5. Make part missing material shows 'TBD (Hold)', never 'NOT SET'
    d_missing = _draft_machined_long_pn()
    d_missing.part.material = None
    assert traveler.material_text(d_missing, shop) == "TBD (Hold)"


def test_inspection_table_ascending_balloon_order_and_zero_gauge_sampling_overlap(tmp_path):
    shop = _shop(units="mm")

    # Verify strict ascending balloon order (1, 2, 3, then unballooned C004 last)
    d_panel = _draft_routed_panel()
    irows = traveler.inspection_rows(d_panel, "mm")
    assert [r["no"] for r in irows] == ["1", "2", "3", "C004"]

    # Verify PDF visual Y ordering of balloons in inspection table
    p_panel = traveler.write_traveler(d_panel, tmp_path / "order.pdf", shop, invariant=True)
    _, _, spans_panel, _ = _parse_pdf(p_panel)
    # Locate the "No." column x-band from header
    no_hdr = next(s for s in spans_panel if s.text == "No.")
    balloon_cells = [
        s for s in spans_panel
        if abs(s.x0 - no_hdr.x0) < 8.0 and s.y0 < no_hdr.y0 and s.text in ("1", "2", "3", "C004")
    ]
    # Top-to-bottom on page means strictly descending Y
    balloon_cells.sort(key=lambda s: -s.y0)
    assert [s.text for s in balloon_cells] == ["1", "2", "3", "C004"]

    # Verify long Gauge text NEVER overlaps Sampling column bounding boxes
    p_buy = traveler.write_traveler(_draft_buy_actuator(), tmp_path / "gauge_wrap.pdf", shop, invariant=True)
    _, _, spans_buy, _ = _parse_pdf(p_buy)
    gauge_hdr = next(s for s in spans_buy if s.text == "Gauge")
    samp_hdr = next(s for s in spans_buy if s.text == "Sampling")
    res_hdr = next(s for s in spans_buy if s.text == "Result")

    # Column boundaries (header left edges align with table columns with 4 pt padding)
    gauge_x_min = gauge_hdr.x0 - 4.0
    samp_x_min = samp_hdr.x0 - 4.0
    res_x_min = res_hdr.x0 - 4.0

    gauge_spans = [
        s for s in spans_buy
        if s.y0 < gauge_hdr.y0 - 2.0 and gauge_x_min <= s.x0 < samp_x_min
    ]
    samp_spans = [
        s for s in spans_buy
        if s.y0 < samp_hdr.y0 - 2.0 and samp_x_min <= s.x0 < res_x_min
    ]
    assert len(gauge_spans) >= 4  # wrapped multi-line gauge descriptions
    assert len(samp_spans) >= 3

    for gs in gauge_spans:
        assert gs.x1 < samp_x_min + 0.5, f"Gauge text {gs.text!r} crosses into Sampling column ({gs.x1} >= {samp_x_min})"
        for ss in samp_spans:
            y_overlap = min(gs.y1, ss.y1) - max(gs.y0, ss.y0) > 0.5
            x_overlap = min(gs.x1, ss.x1) - max(gs.x0, ss.x0) > 0.5
            assert not (x_overlap and y_overlap), f"Gauge {gs.text!r} overlaps Sampling {ss.text!r}"


def test_batch_cure_lot_hours_not_multiplied_by_quantity():
    shop = _shop(units="mm")
    d_shell = _draft_moulded_shell()
    rows = traveler.traveler_rows(d_shell, shop)
    cure_row = next(r for r in rows if r[0] == "20")
    # Unattended oven cure (10 min setup + 1 batch * 240 min) / 60 = 4.17 h (NOT 80.17 h!)
    assert cure_row[5] == "4.17"

    # Explicit batch_mode and cure_batch_capacity on lot_hours()
    assert math.isclose(traveler.lot_hours(10.0, 0.0, 240.0, 20, batch_mode=True) or 0.0, 250.0 / 60.0)
    assert math.isclose(
        traveler.lot_hours(10.0, 0.0, 240.0, 20, batch_mode=True, batch_capacity=10) or 0.0,
        490.0 / 60.0,
    )

    class _BatchStep:
        batch_mode = True
        cure_batch_capacity = 8
        run_min_per_part = 0.0
        machine_min_per_part = 180.0

    # ceil(20 / 8) = 3 batches -> (15 + 3 * 180) / 60 = 9.25 h
    assert math.isclose(traveler.lot_hours(15.0, 0.0, 180.0, 20, step=_BatchStep()) or 0.0, 9.25)


def test_wound_tube_consumable_xml_escape_and_ultralong_barcode(tmp_path):
    shop = _shop(units="mm")

    # Wound tube: no bar_round stock, shows laminate wall & mandrel
    d_tube = _draft_moulded_shell()
    d_tube.part.part_number = "SYN-VERY-LONG-WOUND-TUBE-01"
    d_tube.part.description = "Filament wound tube (< 1.5 mm wall & sealed)"
    d_tube.part.process_family = "wound_tube"
    d_tube.routing.family = "wound_tube"
    d_tube.geometry.stock = StockKind.bar_round
    d_tube.geometry.stock_size_mm = (1500.0, 200.0, 200.0)
    object.__setattr__(d_tube.part, "ply_schedule", "")
    object.__setattr__(d_tube.part, "mold_ref", "")
    object.__setattr__(d_tube.part, "mandrel_ref", "MANDREL-200")
    p_tube = traveler.write_traveler(d_tube, tmp_path / "tube.pdf", shop, invariant=True)
    (pw, _ph), rects, _, txt_tube = _parse_pdf(p_tube)
    assert "MANDREL-200" in txt_tube
    assert "bar round" not in txt_tube
    assert "1500.0 x 200.0 x 200.0" not in txt_tube
    bars = [r for r in rects if abs(r.height - 10.0 * mm) < 1.0 and 0.15 <= r.width <= 12.0]
    assert len(bars) >= 20
    assert max(b.x1 for b in bars) <= pw - 12.0 * mm - 3.5

    # Consumable via defensive make_buy='consumable'
    d_cons = _draft_buy_actuator()
    d_cons.part.part_number = "SYN-CONS-401"
    object.__setattr__(d_cons.part, "make_buy", "consumable")
    object.__setattr__(d_cons.part, "unit", "mL")
    object.__setattr__(d_cons.part, "shelf_life_days", 365)
    object.__setattr__(d_cons.part, "storage_temp", "15-25 C")
    lbl, val = traveler.stock_block(d_cons, shop)
    assert lbl == "Consumable"
    assert "365 d" in val and "15-25 C" in val and "bar rect" not in val
    assert traveler.material_text(d_cons, shop) == "Per MPN / Spec"

    # Direct shop.units attribute (even if shop.drafting is None)
    s_direct = ShopConfig(name="Direct Units", work_centers=[], materials=[])
    object.__setattr__(s_direct, "units", "in")
    assert traveler.resolve_page(s_direct, "mm") == "letter"
    object.__setattr__(s_direct, "units", "mm")
    assert traveler.resolve_page(s_direct, "in") == "a4"

