"""Regression tests for REM-OT-1101: validate key and contain output paths in write_print_files."""

from __future__ import annotations

from pathlib import Path

import pytest

from mfgr.exports.printfiles import write_print_files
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


def _printed_draft(part_number: str, revision: str = "A", *, is_printed: bool = True) -> Draft:
    conf = Confidence(score=0.95, ready=True)
    sp = PrintSpec(process="FDM", material="PETG", layer_mm=0.2) if is_printed else None
    return Draft(
        id="d-pf-1",
        part=PartInput(
            part_number=part_number,
            revision=revision,
            description="Printed part",
            material="PETG",
            quantity=2,
            step_path="part.step",
            print_spec=sp,
        ),
        geometry=PartGeometry(
            source_file="part.step",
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
        routing=Routing(
            part_number=part_number,
            revision=revision,
            family="printed" if is_printed else "machined",
            operations=[],
            print_spec=sp,
        ),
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


@pytest.mark.parametrize(
    ("part_number", "revision"),
    [
        ("../../evil", "A"),
        ("..\\..\\evil", "A"),
        ("/etc/passwd", "A"),
        ("sub/part", "A"),
        ("PRT-1", "../escape"),
        ("..", "A"),
        (".hidden", "A"),
        ("PRT 1", "A"),
    ],
)
def test_write_print_files_rejects_traversal_and_unsafe_keys(
    tmp_path: Path, part_number: str, revision: str
) -> None:
    out_dir = tmp_path / "nested" / "prints"
    d = _printed_draft(part_number, revision)

    with pytest.raises(ValueError, match="invalid"):
        write_print_files([d], out_dir, mesher=_cube_mesh)

    assert not (tmp_path / "nested" / "evil_revA.stl").exists()
    assert not (tmp_path / "evil_revA.stl").exists()


def test_write_print_files_rejects_traversal_on_skipped_drafts_too(tmp_path: Path) -> None:
    out_dir = tmp_path / "prints"
    d = _printed_draft("../../evil", "A", is_printed=False)
    with pytest.raises(ValueError, match="invalid"):
        write_print_files([d], out_dir, mesher=_cube_mesh)


def test_write_print_files_allows_safe_keys_within_out_dir(tmp_path: Path) -> None:
    out_dir = tmp_path / "prints"
    d = _printed_draft("PRT-10.2", "B")
    res = write_print_files([d], out_dir, mesher=_cube_mesh)
    out_resolved = out_dir.resolve()
    assert res["stl"] and res["3mf"] and res["plates"]
    for paths in res.values():
        for p in paths:
            assert p.is_file()
            assert p.resolve().is_relative_to(out_resolved)
