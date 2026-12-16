"""Regression tests for ``src/mfgr/exports/printfiles.py`` (Wave 2)."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest

from mfgr.exports.printfiles import (
    PrintSpecError,
    XS_NS,
    bounds,
    orient,
    up_rotation,
    write_3mf,
    write_print_files,
)
from mfgr.model import (
    BBox,
    Confidence,
    Draft,
    DraftStatus,
    Drawing,
    InspectionPlan,
    PartGeometry,
    PartInput,
    PrintSpec,
    Routing,
    StockKind,
    Vec3,
)


def _cube_mesh(_step_path: str):
    verts = [(float(x), float(y), float(z)) for x in (0, 10) for y in (0, 10) for z in (0, 10)]
    tris = [
        (0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5),
        (0, 4, 5), (0, 5, 1), (2, 3, 7), (2, 7, 6),
        (0, 2, 6), (0, 6, 4), (1, 5, 7), (1, 7, 3),
    ]
    return verts, tris


def _draft(part_number: str, revision: str = "A", *, draft_id: str = "d1", step_path: str = "part.step",
           source_file: str = "part.step", orientation: str = "+z", qty: int = 2) -> Draft:
    sp = PrintSpec(process="FDM", material="PETG", layer_mm=0.2, walls=3, orientation=orientation, structural=True)  # type: ignore[arg-type]
    conf = Confidence(score=0.95, ready=True)
    return Draft(
        id=draft_id,
        part=PartInput(
            part_number=part_number,
            revision=revision,
            description="Printed part",
            material="PETG",
            quantity=qty,
            step_path=step_path,
            print_spec=sp,
        ),
        geometry=PartGeometry(
            source_file=source_file,
            bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=10.0, y=10.0, z=10.0)),
            volume_mm3=1000.0,
            surface_area_mm2=600.0,
            face_count=6,
            is_rotational=False,
            is_sheet_metal=False,
            stock=StockKind.plate,
            stock_size_mm=(10.0, 10.0, 10.0),
            removed_volume_mm3=0.0,
            features=[],
        ),
        routing=Routing(part_number=part_number, revision=revision, family="printed", operations=[], print_spec=sp),
        inspection=InspectionPlan(part_number=part_number, revision=revision, characteristics=[]),
        drawing=Drawing(
            part_number=part_number,
            revision=revision,
            views=["front"],
            dimensions=[],
            svg_path="d.svg",
            pdf_path="d.pdf",
            dxf_path="d.dxf",
            confidence=conf,
        ),
        status=DraftStatus.approved,
        approved_by="j.engineer",
        approved_at="2026-12-01T10:00:00Z",
    )


def test_unknown_orientation_and_empty_mesh_raise_print_spec_error() -> None:
    with pytest.raises(PrintSpecError, match="unknown build orientation"):
        up_rotation("upside-down")
    with pytest.raises(PrintSpecError, match="empty mesh"):
        orient(([], []), "+z")
    with pytest.raises(PrintSpecError, match="empty mesh"):
        bounds(([], []))


def test_3mf_declares_xs_namespace_and_serializes_booleans_as_xs_boolean(tmp_path: Path) -> None:
    sp = PrintSpec.model_construct(
        printer=None, process="FDM", material="PETG", grade=None,
        nozzle_mm=0.4, layer_mm=0.2, walls=3, top_layers=None, bottom_layers=None,
        infill_pct=None, infill_pattern=None, orientation="+z", supports=None,
        post=[], structural=True,
    )
    # Also test boolean field in the loop (e.g. supports coerced or custom bool attribute)
    sp.walls = True  # type: ignore[assignment]
    m = orient(_cube_mesh("part.step"), "+z")
    out = write_3mf(tmp_path / "p.3mf", [("A", m, sp)], [(0, 20.0, 20.0, False)], "t")
    with zipfile.ZipFile(out) as z:
        model_xml = z.read("3D/3dmodel.model").decode("utf-8")
    assert f'xmlns:xs="{XS_NS}"' in model_xml
    root = ET.fromstring(model_xml)
    ns = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}
    metas = {e.get("name"): (e.get("type"), e.text) for e in root.findall(".//m:metadata", ns)}
    assert metas["ot:walls"] == ("xs:boolean", "true")
    assert metas["ot:structural"] == ("xs:boolean", "true")


def test_write_print_files_isolates_failures_rejects_unvalidated_step_and_duplicates(tmp_path: Path) -> None:
    good = _draft("PRT-OK", "A", draft_id="d_ok", step_path=str(tmp_path / "good.step"), qty=2)
    dup = _draft("PRT-OK", "A", draft_id="d_dup", step_path=str(tmp_path / "good.step"), qty=5)
    bad_step = _draft("PRT-BADSTEP", "A", draft_id="d_bad_step", step_path="/etc/passwd")
    empty_mesh = _draft("PRT-EMPTY", "A", draft_id="d_empty", step_path=str(tmp_path / "empty.step"))
    out_dir = tmp_path / "out"

    def _mesher(step_path: str):
        if step_path.endswith("empty.step"):
            return [], []
        return _cube_mesh(step_path)

    res = write_print_files([good, dup, bad_step, empty_mesh], out_dir, mesher=_mesher, step_root=tmp_path)
    assert [p.name for p in res["stl"]] == ["PRT-OK_revA.stl"]
    assert not (out_dir / "PRT-EMPTY_revA.stl").exists()
    assert not (out_dir / "PRT-BADSTEP_revA.stl").exists()
    assert len(res["plates"]) == 1 and res["plates"][0].exists()

    summary = json.loads(res["plates"][0].read_text(encoding="utf-8"))
    assert len(summary["errors"]) == 3
    err_keys = {e["key"] for e in summary["errors"]}
    assert err_keys == {"PRT-OK_revA", "PRT-BADSTEP_revA", "PRT-EMPTY_revA"}
    # Duplicate did not double-count copies
    assert sum(p["parts"] for p in summary["plates"]) == 2
