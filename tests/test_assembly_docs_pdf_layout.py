"""Tests for printable PDF layout (booklet_pdf, kits_pdf, traveler_pdf),
step_bodies sub-assembly sequencing, delta fixture kit picks, full traceability schema,
draft preview watermark, and backward-compatible serialization."""

from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
import zlib
from pathlib import Path

from mfgr.assembly import bom_io, docs, draft as D, example, mesh as M, service as asm_svc
from mfgr.assembly.model import (
    AsmItem,
    AssemblyDraft,
    AsmOp,
    Bom,
    BomLine,
    InspectionPoint,
    OpSignoff,
    SerialUnit,
    approval_hash,
)
from mfgr.api.store import Store


def _tr(x: float = 0.0, y: float = 0.0, z: float = 0.0) -> list[float]:
    return [1.0, 0.0, 0.0, x, 0.0, 1.0, 0.0, y, 0.0, 0.0, 1.0, z, 0.0, 0.0, 0.0, 1.0]


def _extract_pdf_pages(pdf_path: Path) -> list[dict]:
    """Extract per-page text and line bounding boxes using PyMuPDF (directly if installed,
    or via system python if available), with a pure-Python FlateDecode stream fallback."""
    script = (
        "import fitz, json, sys\n"
        "doc = fitz.open(sys.argv[1])\n"
        "out = []\n"
        "for page in doc:\n"
        "    lines = []\n"
        "    for blk in page.get_text('dict')['blocks']:\n"
        "        for ln in blk.get('lines', []):\n"
        "            txt = ''.join(sp['text'] for sp in ln.get('spans', [])).strip()\n"
        "            if txt:\n"
        "                lines.append({'text': txt, 'bbox': list(ln['bbox'])})\n"
        "    out.append({'text': page.get_text('text'), 'lines': lines})\n"
        "print(json.dumps(out))\n"
    )
    try:
        import fitz  # type: ignore
        doc = fitz.open(str(pdf_path))
        out = []
        for page in doc:
            lines = []
            for blk in page.get_text("dict")["blocks"]:
                for ln in blk.get("lines", []):
                    txt = "".join(sp["text"] for sp in ln.get("spans", [])).strip()
                    if txt:
                        lines.append({"text": txt, "bbox": list(ln["bbox"])})
            out.append({"text": page.get_text("text"), "lines": lines})
        return out
    except ImportError:
        py_sys = shutil.which("python") or shutil.which("python3")
        if py_sys:
            proc = subprocess.run(
                [py_sys, "-c", script, str(pdf_path)],
                capture_output=True, text=True, timeout=30, check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return json.loads(proc.stdout)

    raw = pdf_path.read_bytes()
    chunks = []
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", raw, re.S):
        data = m.group(1).strip()
        if data.endswith(b"~>"):
            try:
                data = base64.a85decode(b"".join(data[:-2].split()))
            except ValueError:
                pass
        try:
            chunks.append(zlib.decompress(data).decode("latin-1", errors="ignore"))
        except zlib.error:
            chunks.append(data.decode("latin-1", errors="ignore"))
    full = "\n".join(chunks)

    def _unescape(s: str) -> str:
        s = re.sub(r"\\([0-7]{1,3})", lambda mm: chr(int(mm.group(1), 8)), s)
        return (
            s.replace(r"\n", "\n")
            .replace(r"\r", "\r")
            .replace(r"\t", "\t")
            .replace(r"\(", "(")
            .replace(r"\)", ")")
            .replace(r"\\", "\\")
        )

    tokens = [_unescape(lit[1:-1]) for lit in re.findall(r"\((?:\\.|[^\\()])*\)", full)]
    return [{"text": " ".join(tokens), "lines": []}]


def _count_text_overlaps(pages: list[dict]) -> list[tuple[int, str, str]]:
    """Detect genuine same-page colliding text lines (excluding diagonal draft watermarks)."""
    hits: list[tuple[int, str, str]] = []
    for pi, page in enumerate(pages, 1):
        lines = [
            ln for ln in page.get("lines", [])
            if "NOT FOR PRODUCTION" not in ln["text"]
            and "NOT APPROVED" not in ln["text"]
            and ln["text"].strip()
        ]
        for i in range(len(lines)):
            ax0, ay0, ax1, ay1 = lines[i]["bbox"]
            ah = max(ay1 - ay0, 1.0)
            aw = max(ax1 - ax0, 1.0)
            for j in range(i + 1, len(lines)):
                bx0, by0, bx1, by1 = lines[j]["bbox"]
                bh = max(by1 - by0, 1.0)
                bw = max(bx1 - bx0, 1.0)
                ox = min(ax1, bx1) - max(ax0, bx0)
                oy = min(ay1, by1) - max(ay0, by0)
                if ox > 0.25 * min(aw, bw) and oy > 0.35 * min(ah, bh):
                    hits.append((pi, lines[i]["text"], lines[j]["text"]))
    return hits


def _build_large_synthetic_assembly():
    """Synthetic 45-part, 12-op assembly (SUB-A, SUB-B, TOP-ASM) with 55 kit items,
    long 85-char inspection checks, 4 carried fixtures, and full traceability sign-off data."""
    items: dict[str, AsmItem] = {
        "TOP-ASM": AsmItem(part_number="TOP-ASM", description="Synthetic airframe assembly", kind="assembly"),
        "SUB-A": AsmItem(part_number="SUB-A", description="Forward frame sub-assembly", kind="assembly",
                         partner="Cell-Alpha"),
        "SUB-B": AsmItem(part_number="SUB-B", description="Aft module sub-assembly", kind="assembly",
                         partner="Cell-Alpha"),
    }
    for fi in range(1, 5):
        items[f"FX-JIG-{fi}"] = AsmItem(
            part_number=f"FX-JIG-{fi}", description=f"Precision fixture cradle #{fi}",
            kind="fixture", fixture_for=["SUB-A", "SUB-B", "TOP-ASM"],
            box_mm=(300, 150, 20), placement=_tr(0, 0, -20 * fi),
        )
    lines: list[BomLine] = [
        BomLine(id="L001", parent="TOP-ASM", child="SUB-A", qty=1, find=1, placement=_tr()),
        BomLine(id="L002", parent="TOP-ASM", child="SUB-B", qty=1, find=2, placement=_tr(400, 0, 0)),
    ]
    meshes: dict[str, M.Mesh] = {}
    next_id = 3

    sub_a_pns: list[str] = []
    for i in range(1, 16):
        pn = f"PA-{i:02d}"
        sub_a_pns.append(pn)
        items[pn] = AsmItem(part_number=pn, description=f"Forward structural rib {i:02d}",
                            kind="part", mass_kg=0.12, mesh=f"{pn}.glb", location=f"BIN-A{i:02d}")
        lines.append(BomLine(id=f"L{next_id:03d}", parent="SUB-A", child=pn, qty=1, find=i,
                             placement=_tr(i * 15.0, 0.0, 0.0)))
        meshes[pn] = M.box(10.0, 40.0, 20.0, center=(5.0, 0.0, 10.0))
        next_id += 1

    sub_b_pns: list[str] = []
    for i in range(1, 16):
        pn = f"PB-{i:02d}"
        sub_b_pns.append(pn)
        items[pn] = AsmItem(part_number=pn, description=f"Aft module bulkhead {i:02d}",
                            kind="part", mass_kg=0.11, mesh=f"{pn}.glb", location=f"BIN-B{i:02d}")
        lines.append(BomLine(id=f"L{next_id:03d}", parent="SUB-B", child=pn, qty=1, find=i,
                             placement=_tr(i * 15.0, 0.0, 0.0)))
        meshes[pn] = M.box(10.0, 40.0, 20.0, center=(5.0, 0.0, 10.0))
        next_id += 1

    top_pns: list[str] = []
    for i in range(1, 16):
        pn = f"PT-{i:02d}"
        top_pns.append(pn)
        items[pn] = AsmItem(part_number=pn, description=f"Top mating bracket {i:02d}",
                            kind="part", mass_kg=0.08, mesh=f"{pn}.glb", location=f"BIN-T{i:02d}")
        lines.append(BomLine(id=f"L{next_id:03d}", parent="TOP-ASM", child=pn, qty=1, find=2 + i,
                             placement=_tr(250.0 + i * 8.0, 0.0, 25.0)))
        meshes[pn] = M.box(6.0, 20.0, 10.0, center=(3.0, 0.0, 5.0))
        next_id += 1

    cons_pns: list[str] = []
    for i in range(1, 11):
        pn = f"CONS-{i:02d}"
        cons_pns.append(pn)
        items[pn] = AsmItem(part_number=pn, description=f"Structural adhesive pack {i:02d}",
                            kind="consumable", unit="ea", consumable_basis="each",
                            mass_kg=0.05, location=f"FRIDGE-{i:02d}")
        lines.append(BomLine(id=f"L{next_id:03d}", parent="TOP-ASM", child=pn, qty=1, find=17 + i))
        next_id += 1

    bom = Bom(root="TOP-ASM", items=items, lines=lines)
    long_check_1 = (
        "Verify forward-to-aft datum alignment flatness across full 800 mm rail span within 0.25 mm"
    )
    long_check_2 = (
        "Confirm continuous structural bond fillet with zero voids along upper and lower flange seams"
    )
    steps_raw = [
        {"seq": 10, "title": "Build SUB-A stage 1", "kind": "bench", "partner": "Cell-Alpha",
         "fixtures": ["FX-JIG-1", "FX-JIG-2", "FX-JIG-3", "FX-JIG-4"], "parts": sub_a_pns[0:5]},
        {"seq": 20, "title": "Build SUB-A stage 2", "kind": "bond", "partner": "Cell-Alpha",
         "fixtures": ["FX-JIG-1", "FX-JIG-2", "FX-JIG-3", "FX-JIG-4"], "parts": sub_a_pns[5:10],
         "fixed_min": 25.0, "cure_min": 120.0},
        {"seq": 30, "title": "Build SUB-A stage 3", "kind": "bench", "partner": "Cell-Alpha",
         "fixtures": ["FX-JIG-1", "FX-JIG-2"], "parts": sub_a_pns[10:15]},
        {"seq": 40, "title": "Inspect SUB-A geometry", "kind": "inspect", "partner": "Cell-Alpha",
         "fixtures": ["FX-JIG-1"]},
        {"seq": 50, "title": "Build SUB-B stage 1", "kind": "bench", "partner": "Cell-Alpha",
         "fixtures": ["FX-JIG-1", "FX-JIG-2", "FX-JIG-3", "FX-JIG-4"], "parts": sub_b_pns[0:5]},
        {"seq": 60, "title": "Build SUB-B stage 2", "kind": "bond", "partner": "Cell-Alpha",
         "fixtures": ["FX-JIG-1", "FX-JIG-2", "FX-JIG-3", "FX-JIG-4"], "parts": sub_b_pns[5:10],
         "fixed_min": 25.0, "cure_min": 180.0},
        {"seq": 70, "title": "Build SUB-B stage 3", "kind": "bench", "partner": "Cell-Alpha",
         "fixtures": ["FX-JIG-1", "FX-JIG-2"], "parts": sub_b_pns[10:15]},
        {"seq": 80, "title": "Cure and inspect SUB-B", "kind": "cure", "partner": "Cell-Alpha",
         "fixtures": ["FX-JIG-1"], "cure_min": 60.0},
        {"seq": 90, "title": "Mate SUB-A and SUB-B", "kind": "bond", "partner": "Cell-Alpha",
         "fixtures": ["FX-JIG-1", "FX-JIG-2", "FX-JIG-3", "FX-JIG-4"],
         "parts": ["SUB-A", "SUB-B"] + top_pns[0:5] + cons_pns[0:5],
         "fixed_min": 40.0, "cure_min": 240.0},
        {"seq": 100, "title": "Install top brackets batch 2", "kind": "bench", "partner": "Cell-Alpha",
         "fixtures": ["FX-JIG-1", "FX-JIG-2"], "parts": top_pns[5:10] + cons_pns[5:8]},
        {"seq": 110, "title": "Install final brackets and packs", "kind": "kit_out", "partner": "Cell-Alpha",
         "fixtures": ["FX-JIG-1"], "parts": top_pns[10:15] + cons_pns[8:10]},
        {"seq": 120, "title": "Final QC alignment and mass check", "kind": "inspect", "partner": "Cell-Alpha",
         "fixtures": ["FX-JIG-1"]},
    ]
    shop = example.shop()
    steps = bom_io.load_sequence(json.dumps({"schema": "opentraveler.sequence/3", "steps": steps_raw}))
    d, seeds = D.draft_assembly("asm_pdf_full", bom, shop, {k: m.bounds for k, m in meshes.items()}, steps=steps)
    D.refresh(d, shop, {k: m.bounds for k, m in meshes.items()}, seeds)

    op90 = d.op(90)
    assert op90 is not None
    op90.inspection.append(InspectionPoint(
        id="IP090-LONG1", characteristic=long_check_1, method="feeler gauge",
        nominal=0.0, tol_plus=0.25, tol_minus=0.0, unit="mm",
    ))
    op90.inspection.append(InspectionPoint(
        id="IP090-LONG2", characteristic=long_check_2, method="visual",
        criteria="continuous 3 mm fillet, zero voids",
    ))
    return d, meshes, shop, long_check_1, long_check_2


def test_booklet_kits_traveler_pdfs_and_step_bodies(tmp_path):
    d, meshes, shop, long_check_1, long_check_2 = _build_large_synthetic_assembly()

    # 1. step_bodies(): SUB-B bodies must NOT appear in TOP-ASM before Op 90 (join op),
    #    and MUST be highlighted at Op 90; _built_at('SUB-B') == '80' (not '70'!).
    assert D._built_at(d, "SUB-B") == "80"
    assert D._built_at(d, "SUB-A") == "40"

    b_20, _ = docs.step_bodies(d, 20, meshes)
    assert len(b_20) <= 14
    b_90, arrows_90 = docs.step_bodies(d, 90, meshes)
    assert len(b_90) >= 35
    add_lines_90 = {k for _, _, k in arrows_90}
    assert "L001" in add_lines_90 and "L002" in add_lines_90

    # 2. Delta fixture picks in draft.kits(): NOT 12 * 4 = 48 redundant picks!
    kit_rows = D.kits(d)
    total_fx_stage = sum(len(k["fixtures_stage"]) for k in kit_rows)
    total_fx_return = sum(len(k["fixtures_return"]) for k in kit_rows)
    assert total_fx_stage <= 12
    assert total_fx_return >= 4
    op90_kit = next(k for k in kit_rows if k["seq"] == 90)
    sub_b_item = next(it for it in op90_kit["rows"] if it["part_number"] == "SUB-B")
    assert sub_b_item["location"] == "sub-assembly (built at op 80)"

    # 3. booklet_pdf: zero overlapping text lines, full wrapped Fixtures and long inspection rows
    booklet_path = docs.booklet_pdf(d, meshes, tmp_path / "booklet.pdf", shop)
    assert booklet_path.is_file() and booklet_path.read_bytes()[:4] == b"%PDF"
    b_pages = _extract_pdf_pages(booklet_path)
    b_overlaps = _count_text_overlaps(b_pages)
    assert b_overlaps == [], f"Text collisions detected in booklet_pdf: {b_overlaps[:5]}"
    b_text = re.sub(r"\s+", " ", " ".join(p["text"] for p in b_pages))
    assert "FX-JIG-4" in b_text
    assert "800 mm rail span within 0.25 mm" in b_text
    assert "upper and lower flange seams" in b_text

    # 4. kits_pdf: ALL 55 BOM items present (zero 30-row truncation!), zero footer overprint
    kits_path = docs.kits_pdf(d, tmp_path / "kits.pdf", shop)
    assert kits_path.is_file() and kits_path.read_bytes()[:4] == b"%PDF"
    k_pages = _extract_pdf_pages(kits_path)
    k_overlaps = _count_text_overlaps(k_pages)
    assert k_overlaps == [], f"Overprints detected in kits_pdf: {k_overlaps[:5]}"
    k_text = " ".join(p["text"] for p in k_pages)
    for i in range(1, 16):
        assert f"PA-{i:02d}" in k_text
        assert f"PB-{i:02d}" in k_text
        assert f"PT-{i:02d}" in k_text
    for i in range(1, 11):
        assert f"CONS-{i:02d}" in k_text
    assert "FX+" in k_text

    # 5. traveler_pdf: zero ch[:46] slicing, full traceability tables, and DRAFT preview watermark
    unit = SerialUnit(
        serial="SN-042",
        mbom_sha256="deadbeef01234567",
        created_at="2026-02-01T09:00:00Z",
        created_by="k.patel",
        part_serial_lots={"PA-01": "LOT-2026-A1", "PT-01": "SN-BRK-09"},
        calibrated_tool_ids=["TW-014", "FG-003"],
        tech_signoff="r.silva",
        qa_signoff="k.patel",
        ops={
            "90": OpSignoff(
                op_seq=90, status="done", by="r.silva", at="2026-02-01T10:00:00Z",
                actual_min=42.0,
                measurements={"IP090-LONG1": "0.12 mm"},
                part_serial_lots={"SUB-A": "SA-042", "SUB-B": "SB-042"},
                adhesive_batch="EPX-9918B",
                adhesive_expiry="2027-06-30",
                ambient_temp_c=22.5,
                ambient_rh_pct=46.0,
                cure_log="240 min @ 23 C ramp",
                witness_coupon_id="WC-042-90",
                calibrated_tool_ids=["TW-014", "THERM-02"],
                tech_signoff="r.silva",
                qa_signoff="k.patel",
            ),
        },
    )
    trav_path = docs.traveler_pdf(d, unit, tmp_path / "traveler.pdf", shop)
    assert trav_path.is_file() and trav_path.read_bytes()[:4] == b"%PDF"
    t_pages = _extract_pdf_pages(trav_path)
    t_overlaps = _count_text_overlaps(t_pages)
    assert t_overlaps == [], f"Overprints detected in traveler_pdf: {t_overlaps[:5]}"
    t_text = re.sub(r"\s+", " ", " ".join(p["text"] for p in t_pages))
    assert "800 mm rail span within 0.25 mm" in t_text
    assert "upper and lower flange seams" in t_text
    for token in ("EPX-9918B", "2027-06-30", "22.5", "46", "WC-042-90", "TW-014", "LOT-2026-A1", "r.silva", "k.patel"):
        assert token in t_text, f"Missing traceability token {token!r} in traveler_pdf"

    # Draft preview mode via docs.traveler_pdf AND service.preview_traveler_pdf + kits_csv
    draft_trav = docs.traveler_pdf(d, None, tmp_path / "traveler_draft.pdf", shop, draft_preview=True)
    dt_pages = _extract_pdf_pages(draft_trav)
    dt_text = " ".join(p["text"] for p in dt_pages)
    assert "NOT FOR PRODUCTION" in dt_text

    store = Store(tmp_path / "s.sqlite3")
    svc = asm_svc.AssemblyService(store, tmp_path / "asm_store", shop_fn=lambda: shop)
    with store._lock:
        store._db.execute(
            "INSERT INTO assemblies (id, root, status, data, seeds, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (d.id, d.root, d.status, d.model_dump_json(), "[]", d.created_at, d.created_at),
        )
        store._db.commit()
    p_pdf = svc.preview_traveler_pdf(d.id, tmp_path / "svc_preview.pdf")
    assert p_pdf.read_bytes()[:4] == b"%PDF"
    p_html = svc.preview_traveler_html(d.id)
    assert "DRAFT" in p_html and "NOT FOR PRODUCTION" in p_html
    csv_out = svc.kits_csv(d.id)
    assert "stage_fixture" in csv_out and "PA-01" in csv_out and "CONS-10" in csv_out


def test_backward_compatible_model_loading_preserves_approval_hash():
    """Existing saved AssemblyDraft JSON lacking the newer optional fields must load
    cleanly and produce the exact same approval_hash() before and after round-trip."""
    legacy_payload = {
        "id": "asm_legacy",
        "root": "OLD-ASM",
        "revision": "A",
        "ebom": {
            "root": "OLD-ASM",
            "items": {
                "OLD-ASM": {"part_number": "OLD-ASM", "description": "Old root", "kind": "assembly"},
                "OLD-P1": {"part_number": "OLD-P1", "description": "Old part", "kind": "part", "mass_kg": 1.0},
            },
            "lines": [
                {"id": "L001", "parent": "OLD-ASM", "child": "OLD-P1", "qty": 1, "find": 1},
            ],
        },
        "mbom": {
            "root": "OLD-ASM",
            "items": {
                "OLD-ASM": {"part_number": "OLD-ASM", "description": "Old root", "kind": "assembly"},
                "OLD-P1": {"part_number": "OLD-P1", "description": "Old part", "kind": "part", "mass_kg": 1.0},
            },
            "lines": [
                {"id": "L001", "parent": "OLD-ASM", "child": "OLD-P1", "qty": 1, "find": 1},
            ],
        },
        "operations": [
            {
                "seq": 10, "title": "Fit old part", "kind": "bench",
                "consumes": [{"line": "L001", "qty": 1}],
                "setup_min": 5.0, "fixed_min": 15.0,
            }
        ],
        "waivers": [
            {
                "id": "W001", "gate": "ASM-11", "ref": "op:10", "op": 10,
                "reason": "Legacy approved waiver with substantive engineering rationale",
                "by": "r.silva", "at": "2025-12-01T00:00:00Z",
            }
        ],
        "serials": [
            {
                "serial": "001",
                "mbom_sha256": "abc123",
                "created_at": "2025-12-01T00:00:00Z",
                "created_by": "r.silva",
                "ops": {
                    "10": {"op_seq": 10, "status": "done", "by": "r.silva", "at": "2025-12-02T00:00:00Z"},
                },
            }
        ],
    }
    d1 = AssemblyDraft.model_validate(legacy_payload)
    assert isinstance(d1.operations[0], AsmOp)
    assert d1.operations[0].assembly == ""
    assert d1.operations[0].fixtures_after_insert == ()
    assert d1.operations[0].unattended_cure_min == 0.0
    assert d1.waivers[0].op_seq is None and d1.waivers[0].part_ref == "" and d1.waivers[0].role == ""
    assert d1.serials[0].ops["10"].adhesive_batch is None

    h1 = approval_hash(d1)
    d2 = AssemblyDraft.model_validate_json(d1.model_dump_json())
    assert approval_hash(d2) == h1
