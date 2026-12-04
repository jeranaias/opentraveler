"""Universal drawing generation tests across all item categories and geometry source formats.

All geometry fixtures are 100% synthetic with round engineering dimensions:
- Made part from native B-rep STEP
- Made part from faceted STEP (mesh-derived solid)
- Made part from triangle meshes (.stl, .obj, .glb, .3mf)
- Flat-cut made part from 2D profiles (.dxf, .svg)
- Bought item (Source-Control / Envelope drawing): B-rep STEP, STL mesh, and metadata-only
- Consumable item (Consumable Specification Sheet): standalone and on large assemblies
- REST API POST /parts acceptance for all formats and metadata-only buy/consumable items
"""

from __future__ import annotations

import struct
import zipfile
from pathlib import Path

import numpy as np
import pytest

from api_fakes import make_client
from mfgr import pipeline
from mfgr.api.service import lint_drawing
from mfgr.assembly.drawing import assembly_sheet, write_consumable_spec_sheets
from mfgr.assembly.mesh import Mesh
from mfgr.assembly.model import AsmItem, AsmOp, AssemblyDraft, Bom, BomLine, Consume
from mfgr.drawing.titleblock import frame_rect
from mfgr.geometry._sources import write_cad_glb
from mfgr.model import FeatureKind, PartInput
from mfgr.routing.shop import demo_shop


# ------------------------------------------------------------------ synthetic fixtures

def _make_box_mesh(lx: float = 120.0, ly: float = 80.0, lz: float = 12.0) -> tuple[np.ndarray, np.ndarray]:
    """Closed manifold axis-aligned box mesh (12 triangles, outward normals)."""
    verts = np.array([
        [0.0, 0.0, 0.0],
        [lx, 0.0, 0.0],
        [lx, ly, 0.0],
        [0.0, ly, 0.0],
        [0.0, 0.0, lz],
        [lx, 0.0, lz],
        [lx, ly, lz],
        [0.0, ly, lz],
    ], dtype=np.float64)
    faces = np.array([
        [0, 2, 1], [0, 3, 2],  # bottom (-Z)
        [4, 5, 6], [4, 6, 7],  # top (+Z)
        [0, 1, 5], [0, 5, 4],  # front (-Y)
        [2, 3, 7], [2, 7, 6],  # back (+Y)
        [0, 4, 7], [0, 7, 3],  # left (-X)
        [1, 2, 6], [1, 6, 5],  # right (+X)
    ], dtype=np.int64)
    return verts, faces


def _write_binary_stl(path: Path, verts: np.ndarray, faces: np.ndarray) -> Path:
    hdr = b"synthetic binary stl".ljust(80, b"\x00")
    buf = bytearray(hdr)
    buf.extend(struct.pack("<I", len(faces)))
    for i0, i1, i2 in faces:
        v0, v1, v2 = verts[i0], verts[i1], verts[i2]
        n = np.cross(v1 - v0, v2 - v0)
        ln = float(np.linalg.norm(n))
        n = n / ln if ln > 1e-12 else np.array([0.0, 0.0, 1.0])
        buf.extend(struct.pack(
            "<12fH",
            float(n[0]), float(n[1]), float(n[2]),
            float(v0[0]), float(v0[1]), float(v0[2]),
            float(v1[0]), float(v1[1]), float(v1[2]),
            float(v2[0]), float(v2[1]), float(v2[2]),
            0,
        ))
    path.write_bytes(bytes(buf))
    return path


def _write_obj(path: Path, verts: np.ndarray, faces: np.ndarray) -> Path:
    lines = ["# synthetic obj"]
    for v in verts:
        lines.append(f"v {v[0]:.4f} {v[1]:.4f} {v[2]:.4f}")
    for f in faces:
        lines.append(f"f {int(f[0]) + 1} {int(f[1]) + 1} {int(f[2]) + 1}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _write_3mf(path: Path, verts: np.ndarray, faces: np.ndarray) -> Path:
    v_xml = "\n".join(f'          <vertex x="{v[0]:.4f}" y="{v[1]:.4f}" z="{v[2]:.4f}" />' for v in verts)
    t_xml = "\n".join(f'          <triangle v1="{int(f[0])}" v2="{int(f[1])}" v3="{int(f[2])}" />' for f in faces)
    model_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">
  <resources>
    <object id="1" type="model">
      <mesh>
        <vertices>
{v_xml}
        </vertices>
        <triangles>
{t_xml}
        </triangles>
      </mesh>
    </object>
  </resources>
  <build>
    <item objectid="1" />
  </build>
</model>
"""
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("3D/3dmodel.model", model_xml)
    return path


def _write_plate_step(path: Path, length: float = 120.0, width: float = 80.0, thickness: float = 10.0,
                      hole_dia: float = 6.0, four_holes: bool = False) -> Path:
    import build123d as bd

    hx, hy = round(length * 0.30, 1), round(width * 0.25, 1)
    locs = [(hx, hy, 0), (-hx, hy, 0), (hx, -hy, 0), (-hx, -hy, 0)] if four_holes else [(-hx, 0, 0), (hx, 0, 0)]
    with bd.BuildPart() as bp:
        bd.Box(length, width, thickness)
        with bd.Locations(locs):
            bd.Hole(hole_dia / 2.0)
    bd.export_step(bp.part, str(path))
    return path


def _write_faceted_plate_step(path: Path, length: float = 140.0, width: float = 90.0, thickness: float = 8.0) -> Path:
    """Synthetic faceted solid STEP (>1000 planar faces) with a through bore."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon, BRepBuilderAPI_MakeSolid, BRepBuilderAPI_Sewing
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS
    from OCP.BRep import BRep_Tool
    import build123d as bd

    # Build a plate with 2 circular holes and tessellate finely into >1000 planar triangle faces
    with bd.BuildPart() as bp:
        bd.Box(length, width, thickness)
        with bd.Locations([(-35, 0, 0), (35, 0, 0)]):
            bd.Hole(10.0)
    shp = bp.part.wrapped
    BRepMesh_IncrementalMesh(shp, 0.05, False, 0.05, True)

    sew = BRepBuilderAPI_Sewing(1e-4)
    exp = TopExp_Explorer(shp, TopAbs_FACE)
    n_tris = 0
    while exp.More():
        face = TopoDS.Face(exp.Current())
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        if tri is not None:
            trsf = loc.Transformation()
            rev = face.Orientation() == 1
            for ti in range(1, tri.NbTriangles() + 1):
                i1, i2, i3 = tri.Triangle(ti).Get()
                if rev:
                    i2, i3 = i3, i2
                p1 = tri.Node(i1).Transformed(trsf)
                p2 = tri.Node(i2).Transformed(trsf)
                p3 = tri.Node(i3).Transformed(trsf)
                # Ensure non-degenerate triangle
                poly = BRepBuilderAPI_MakePolygon(p1, p2, p3, True)
                if poly.IsDone():
                    mf = BRepBuilderAPI_MakeFace(poly.Wire(), True)
                    if mf.IsDone():
                        sew.Add(mf.Face())
                        n_tris += 1
        exp.Next()
    assert n_tris >= 1000, f"expected >= 1000 facets, got {n_tris}"
    sew.Perform()
    sewed = sew.SewedShape()
    from OCP.TopAbs import TopAbs_SHELL

    sh_exp = TopExp_Explorer(sewed, TopAbs_SHELL)
    assert sh_exp.More()
    solid = BRepBuilderAPI_MakeSolid(TopoDS.Shell(sh_exp.Current())).Solid()
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    writer = STEPControl_Writer()
    writer.Transfer(solid, STEPControl_AsIs)
    writer.Write(str(path))
    return path


def _write_dxf_plate(path: Path, length: float = 160.0, width: float = 100.0) -> Path:
    import ezdxf

    doc = ezdxf.new("R2010")
    doc.units = ezdxf.units.MM
    msp = doc.modelspace()
    # Outer chamfered rectangle
    msp.add_lwpolyline([(10, 0), (length - 10, 0), (length, 10), (length, width - 10),
                        (length - 10, width), (10, width), (0, width - 10), (0, 10)], close=True)
    # Inner lightening cutout
    msp.add_lwpolyline([(60, 30), (100, 30), (100, 70), (60, 70)], close=True)
    # Four corner mounting holes (dia 6.4 mm)
    for cx, cy in ((20, 20), (length - 20, 20), (length - 20, width - 20), (20, width - 20)):
        msp.add_circle((cx, cy), radius=3.2)
    doc.saveas(str(path))
    return path


def _write_svg_plate(path: Path, length: float = 150.0, width: float = 90.0) -> Path:
    svg = f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="{length}mm" height="{width}mm" viewBox="0 0 {length} {width}">
  <rect x="0" y="0" width="{length}" height="{width}" fill="none" stroke="#000" stroke-width="0.2" />
  <rect x="55" y="25" width="40" height="40" fill="none" stroke="#000" stroke-width="0.2" />
  <circle cx="20" cy="20" r="4" fill="none" stroke="#000" stroke-width="0.2" />
  <circle cx="{length - 20}" cy="20" r="4" fill="none" stroke="#000" stroke-width="0.2" />
  <circle cx="{length - 20}" cy="{width - 20}" r="4" fill="none" stroke="#000" stroke-width="0.2" />
  <circle cx="20" cy="{width - 20}" r="4" fill="none" stroke="#000" stroke-width="0.2" />
</svg>
"""
    path.write_text(svg, encoding="utf-8")
    return path


def _assert_sheet_outputs(dr, check_views: bool = True):
    assert dr.required is True
    assert dr.svg_path and Path(dr.svg_path).is_file()
    assert dr.pdf_path and Path(dr.pdf_path).is_file()
    assert dr.dxf_path and Path(dr.dxf_path).is_file()
    assert dr.checks.get("outputs_valid") is True
    assert dr.checks.get("all_characteristics_dimensioned") is True
    if check_views:
        assert dr.views and dr.checks.get("views_present") is True
    pdf_bytes = Path(dr.pdf_path).read_bytes()
    assert pdf_bytes.startswith(b"%PDF")


# ------------------------------------------------------------------ 1. Made: B-rep STEP

def test_made_brep_step_gets_orthographic_drawing(tmp_path):
    step = _write_plate_step(tmp_path / "brk100.step")
    p = PartInput(part_number="BRK-100", revision="A", description="Mounting plate", material="6061-T6",
                  quantity=10, step_path=str(step))
    d = pipeline.run(p, tmp_path / "out", shop=demo_shop())
    _assert_sheet_outputs(d.drawing)
    assert {"front", "top", "iso"} <= set(d.drawing.views)
    verdict = lint_drawing(d)
    assert verdict["critical"] == 0 and verdict["major"] == 0, verdict


# ------------------------------------------------------------------ 2. Made: Faceted STEP

def test_made_faceted_step_gets_orthographic_drawing_and_holes(tmp_path):
    step = _write_faceted_plate_step(tmp_path / "fac_plate.step")
    p = PartInput(part_number="FAC-101", revision="A", description="Faceted panel",
                  material="Glass/foam sandwich sheet", quantity=10, step_path=str(step),
                  dxf_controlled=True, dxf_file="FAC-101.dxf")
    d = pipeline.run(p, tmp_path / "out", shop=demo_shop())
    assert any(w.startswith("faceted model") for w in d.geometry.warnings)
    _assert_sheet_outputs(d.drawing)
    assert {"front", "top", "iso"} <= set(d.drawing.views)
    verdict = lint_drawing(d)
    assert verdict["critical"] == 0 and verdict["major"] == 0, verdict


# ------------------------------------------------------------------ 3. Made: Triangle meshes (.stl, .obj, .glb, .3mf)

@pytest.mark.parametrize("fmt", ["stl", "obj", "glb", "3mf"])
def test_made_mesh_formats_get_orthographic_drawings(tmp_path, fmt):
    verts, faces = _make_box_mesh(120.0, 80.0, 12.0)
    if fmt == "stl":
        src = _write_binary_stl(tmp_path / "block.stl", verts, faces)
    elif fmt == "obj":
        src = _write_obj(tmp_path / "block.obj", verts, faces)
    elif fmt == "glb":
        src = tmp_path / "block.glb"
        write_cad_glb(Mesh(verts, faces), src)
    else:
        src = _write_3mf(tmp_path / "block.3mf", verts, faces)

    p = PartInput(part_number=f"MSH-{fmt.upper()}", revision="A", description=f"Mesh {fmt} block",
                  material="PETG", quantity=5, step_path=str(src))
    d = pipeline.run(p, tmp_path / f"out_{fmt}", shop=demo_shop())
    assert d.geometry.bbox.size == pytest.approx((120.0, 80.0, 12.0), abs=0.1)
    _assert_sheet_outputs(d.drawing)
    assert {"front", "top", "right", "iso"} <= set(d.drawing.views)
    verdict = lint_drawing(d)
    assert verdict["critical"] == 0 and verdict["major"] == 0, verdict


# ------------------------------------------------------------------ 4 & 5. Made: 2D profiles (.dxf & .svg)

def test_made_dxf_flat_profile_gets_drawing(tmp_path):
    dxf = _write_dxf_plate(tmp_path / "rib_profile.dxf")
    p = PartInput(part_number="PLT-201", revision="A", description="Flat routed plate",
                  material="Glass/foam sandwich sheet", shell_thickness_mm=6.0, quantity=10,
                  step_path=str(dxf))
    d = pipeline.run(p, tmp_path / "out_dxf", shop=demo_shop())
    assert d.routing.family == "routed_panel"
    assert d.geometry.bbox.size == pytest.approx((160.0, 100.0, 6.0), abs=0.2)
    holes = [f for f in d.geometry.features if f.kind == FeatureKind.through_hole]
    assert len(holes) == 4  # 4 corner mounting holes
    _assert_sheet_outputs(d.drawing)
    assert {"front", "top", "iso"} <= set(d.drawing.views)
    svg = Path(d.drawing.svg_path).read_text(encoding="utf-8")
    assert "OUTLINE AND HOLES PER CUT FILE" in svg
    verdict = lint_drawing(d)
    assert verdict["critical"] == 0 and verdict["major"] == 0, verdict


def test_made_svg_flat_profile_gets_drawing(tmp_path):
    svg_in = _write_svg_plate(tmp_path / "gusset.svg")
    p = PartInput(part_number="PLT-202", revision="A", description="SVG flat plate",
                  material="G10 laminate sheet", shell_thickness_mm=3.0, quantity=20,
                  step_path=str(svg_in))
    d = pipeline.run(p, tmp_path / "out_svg", shop=demo_shop())
    assert d.routing.family == "routed_panel"
    assert d.geometry.bbox.size == pytest.approx((150.0, 90.0, 3.0), abs=0.2)
    holes = [f for f in d.geometry.features if f.kind == FeatureKind.through_hole]
    assert len(holes) == 4  # 4 circles
    _assert_sheet_outputs(d.drawing)
    assert {"front", "top", "iso"} <= set(d.drawing.views)
    svg = Path(d.drawing.svg_path).read_text(encoding="utf-8")
    assert "OUTLINE AND HOLES PER CUT FILE" in svg
    verdict = lint_drawing(d)
    assert verdict["critical"] == 0 and verdict["major"] == 0, verdict


# ------------------------------------------------------------------ 6, 7, 8. Buy: Source-Control / Envelope drawing

def test_buy_brep_step_gets_source_control_drawing(tmp_path):
    step = _write_plate_step(tmp_path / "actuator.step", length=80.0, width=50.0, thickness=25.0, hole_dia=4.0,
                             four_holes=True)
    p = PartInput(part_number="BUY-301", revision="A", description="Rotary actuator assembly",
                  make_buy="buy", supplier="Acme Motion", mpn="AM-400-HV", mass_kg=0.145,
                  spec="IP67 MIL-STD-810G", step_path=str(step))
    d = pipeline.run(p, tmp_path / "out_buy_step", shop=demo_shop())
    assert d.routing.family == "buy"
    _assert_sheet_outputs(d.drawing)
    assert {"front", "top", "right"} <= set(d.drawing.views)
    svg = Path(d.drawing.svg_path).read_text(encoding="utf-8")
    for want in ("SOURCE CONTROL", "ACME MOTION", "AM-400-HV", "0.145 KG", "IP67 MIL-STD-810G", "MOUNTING HOLE"):
        assert want in svg, f"missing {want} in buy SVG"
    verdict = lint_drawing(d)
    assert verdict["critical"] == 0 and verdict["major"] == 0, verdict
    # Redraw preserves source-control drawing
    dr2 = pipeline.redraw(d, tmp_path / "out_buy_step")
    _assert_sheet_outputs(dr2)


def test_buy_stl_mesh_gets_source_control_drawing(tmp_path):
    verts, faces = _make_box_mesh(90.0, 55.0, 30.0)
    stl = _write_binary_stl(tmp_path / "sensor.stl", verts, faces)
    p = PartInput(part_number="BUY-302", revision="A", description="IMU sensor module",
                  make_buy="buy", supplier="Northstar Avionics", mpn="NS-IMU-9", mass_kg=0.065,
                  step_path=str(stl))
    d = pipeline.run(p, tmp_path / "out_buy_stl", shop=demo_shop())
    _assert_sheet_outputs(d.drawing)
    assert {"front", "top", "right"} <= set(d.drawing.views)
    verdict = lint_drawing(d)
    assert verdict["critical"] == 0 and verdict["major"] == 0, verdict


def test_buy_metadata_only_gets_schematic_source_control_drawing(tmp_path):
    p = PartInput(part_number="BUY-303", revision="A", description="RF telemetry receiver",
                  make_buy="buy", supplier="RadioWorks", mpn="RW-900-PRO", mass_kg=0.032,
                  spec="DATASHEET REV 3.1", step_path="")
    d = pipeline.run(p, tmp_path / "out_buy_meta", shop=demo_shop())
    _assert_sheet_outputs(d.drawing)
    assert d.drawing.views == ["envelope"]
    svg = Path(d.drawing.svg_path).read_text(encoding="utf-8")
    assert "VENDOR ENVELOPE (NO 3D CAD MODEL SUPPLIED)" in svg
    assert "RADIOWORKS" in svg and "RW-900-PRO" in svg
    verdict = lint_drawing(d)
    assert verdict["critical"] == 0 and verdict["major"] == 0, verdict


# ------------------------------------------------------------------ 9. Consumable: Spec sheet

def test_consumable_gets_spec_sheet(tmp_path):
    p = PartInput(part_number="CON-401", revision="A", description="Two-part toughened structural epoxy",
                  material="Structural epoxy adhesive", make_buy="consumable",
                  supplier="BondTech", mpn="BT-9394-QT", unit="g", mass_kg=0.500,
                  spec="AMS-A-25463 TYPE II", cure_min=360.0, shelf_life_days=365,
                  storage_temp="15-25 C", step_path="")
    d = pipeline.run(p, tmp_path / "out_cons", shop=demo_shop())
    assert d.routing.family == "consumable"
    assert d.inspection.kind == "receiving"
    _assert_sheet_outputs(d.drawing)
    assert d.drawing.views == ["spec_sheet"]
    svg = Path(d.drawing.svg_path).read_text(encoding="utf-8")
    for want in ("CONSUMABLE SPECIFICATION SHEET", "BONDTECH", "BT-9394-QT", "AMS-A-25463", "360 MIN", "365 DAYS"):
        assert want in svg, f"missing {want} in consumable SVG"
    verdict = lint_drawing(d)
    assert verdict["critical"] == 0 and verdict["major"] == 0, verdict


# ------------------------------------------------------------------ 10. Assembly: large BOM + consumables listed & spec sheets

def test_large_assembly_lists_all_consumables_inside_border_and_writes_spec_sheets(tmp_path):
    items = {"A-TOP": AsmItem(part_number="A-TOP", description="Top synthetic assembly", kind="assembly")}
    lines = []
    for i in range(1, 59):
        pn = f"P-{i:03d}"
        items[pn] = AsmItem(part_number=pn, description=f"Structural panel {i}", kind="part")
        lines.append(BomLine(id=f"L{i}", parent="A-TOP", child=pn, qty=1, unit="ea", find=i))
    cons_specs = [
        ("C-EPOXY", "Two-part epoxy adhesive", 240.0),
        ("C-FAST", "Stainless fastener kit", None),
        ("C-PRIMER", "Two-part epoxy primer", 60.0),
    ]
    for offset, (pn, desc, cure) in enumerate(cons_specs, start=59):
        items[pn] = AsmItem(part_number=pn, description=desc, kind="consumable", cure_min=cure, supplier="ChemCo")
        lines.append(BomLine(id=f"L{offset}", parent="A-TOP", child=pn, qty=1, unit="kit", find=offset))

    ops = [
        AsmOp(seq=10, title="Bond panels", work_center_id="WC-1",
              callouts=[f"Torque fasteners step {k}" for k in range(1, 13)],
              consumes=[Consume(line="L59", qty=1), Consume(line="L60", qty=1)]),
        AsmOp(seq=20, title="Prime surface", work_center_id="WC-1",
              consumes=[Consume(line="L61", qty=1)]),
    ]
    draft = AssemblyDraft(id="asm_synth", root="A-TOP", ebom=Bom(root="A-TOP", items=items, lines=lines),
                          mbom=Bom(root="A-TOP", items=items, lines=lines), operations=ops)

    so = assembly_sheet(draft, "A-TOP", meshes={}, shop=demo_shop(), date="2026-01-01")
    fr = frame_rect(so.sheet)
    # Verify ALL parts-list primitives stay strictly inside the sheet frame (no overflow past top border!)
    pl_texts = [p for p in so.sheet.prims if getattr(p, "owner", "") == "partslist" and hasattr(p, "y")]
    assert pl_texts
    assert max(p.y for p in pl_texts) < fr[3], "Parts list overflowed top sheet border"
    # Verify all 3 consumables appear in both parts list and notes (none truncated by [:10]!)
    pl_str = " ".join(p.s for p in pl_texts)
    note_str = " ".join(p.s for p in so.sheet.prims if getattr(p, "owner", "") == "notes" and hasattr(p, "s"))
    for pn, _, _ in cons_specs:
        assert pn in pl_str, f"{pn} missing from assembly parts list"
        assert pn in note_str, f"{pn} truncated from assembly notes"

    # Standalone consumable spec sheets generated alongside assembly drawing
    specs = write_consumable_spec_sheets(draft, tmp_path / "asm_out", shop=demo_shop())
    assert len(specs) == 3
    for s in specs:
        assert Path(s["svg"]).is_file() and Path(s["pdf"]).is_file() and Path(s["dxf"]).is_file()
        assert s["ready"] is True


# ------------------------------------------------------------------ 11. REST API: upload all formats & metadata-only items

def test_api_accepts_stl_dxf_svg_buy_and_consumable(tmp_path):
    st = pipeline.Stages(shop=demo_shop, history=lambda: None)
    client, svc, _ = make_client(tmp_path, stages=st)
    verts, faces = _make_box_mesh(110.0, 70.0, 10.0)
    stl = _write_binary_stl(tmp_path / "api_part.stl", verts, faces)
    dxf = _write_dxf_plate(tmp_path / "api_plate.dxf")
    svg_p = _write_svg_plate(tmp_path / "api_plate.svg")

    with client:
        # 1. STL mesh upload
        r1 = client.post("/parts", data={"part_number": "API-STL", "revision": "A", "material": "PETG", "quantity": "5"},
                         files={"file": (stl.name, stl.read_bytes(), "model/stl")})
        assert r1.status_code == 202, r1.text
        d1 = client.get(f"/drafts/{r1.json()['draft_id']}").json()
        assert d1["drawing"]["svg_path"] and client.get(f"/files/{d1['id']}/drawing.svg").status_code == 200

        # 2. DXF flat profile upload
        r2 = client.post("/parts", data={"part_number": "API-DXF", "revision": "A", "material": "G10 sheet",
                                         "shell_thickness_mm": "4.0", "quantity": "10"},
                         files={"file": (dxf.name, dxf.read_bytes(), "image/vnd.dxf")})
        assert r2.status_code == 202, r2.text
        d2 = client.get(f"/drafts/{r2.json()['draft_id']}").json()
        assert d2["routing"]["family"] == "routed_panel" and d2["drawing"]["svg_path"]
        assert client.get(f"/files/{d2['id']}/drawing.pdf").status_code == 200

        # 3. SVG flat profile upload
        r3 = client.post("/parts", data={"part_number": "API-SVG", "revision": "A", "material": "G10 sheet",
                                         "shell_thickness_mm": "3.0", "quantity": "10"},
                         files={"file": (svg_p.name, svg_p.read_bytes(), "image/svg+xml")})
        assert r3.status_code == 202, r3.text
        d3 = client.get(f"/drafts/{r3.json()['draft_id']}").json()
        assert d3["routing"]["family"] == "routed_panel" and d3["drawing"]["svg_path"]

        # 4. Metadata-only Buy item (no file uploaded)
        r4 = client.post("/parts", data={"part_number": "API-BUY", "revision": "A", "make_buy": "buy",
                                         "description": "Connector plug", "supplier": "ConnCo", "mpn": "CC-12",
                                         "mass_kg": "0.015"})
        assert r4.status_code == 202, r4.text
        d4 = client.get(f"/drafts/{r4.json()['draft_id']}").json()
        assert d4["routing"]["family"] == "buy" and d4["drawing"]["svg_path"]
        assert "SOURCE CONTROL" in client.get(f"/files/{d4['id']}/drawing.svg").text

        # 5. Metadata-only Consumable item (no file uploaded)
        r5 = client.post("/parts", data={"part_number": "API-CON", "revision": "A", "make_buy": "consumable",
                                         "description": "Threadlocker", "supplier": "LockCo", "mpn": "LC-243",
                                         "spec": "MIL-S-46163", "unit": "ml", "cure_min": "60", "shelf_life_days": "730"})
        assert r5.status_code == 202, r5.text
        d5 = client.get(f"/drafts/{r5.json()['draft_id']}").json()
        assert d5["routing"]["family"] == "consumable" and d5["drawing"]["svg_path"]
        assert "CONSUMABLE SPECIFICATION" in client.get(f"/files/{d5['id']}/drawing.svg").text
