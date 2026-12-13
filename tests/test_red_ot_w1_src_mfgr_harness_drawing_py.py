"""Regression tests for OT-W1-HARNESS-DRAWING-PY (REM-OT-1307, 1308, 1315)."""

from __future__ import annotations

from mfgr.harness.drawing import harness_sheets, write_harness_drawings
from mfgr.harness.example import example_harness
from mfgr.harness.model import Bundle, BundleBranch, Connector, HarnessSpec, Pin, Wire


def test_unresolvable_wires_flagged_explicitly_not_silently_dropped():
    spec = example_harness().model_copy(deep=True)
    spec.wires.append(
        Wire(
            id="W_BAD",
            from_ref="J1",
            from_pin="1",
            to_ref="NO_SUCH_CONN",
            to_pin="9",
            gauge_awg=20,
            color="WH",
            spec="M22759/32",
            length_mm=150.0,
        )
    )
    res = harness_sheets(spec)
    s1_texts = " ".join(t.s for t in res.sheets[0].texts())
    s3_texts = " ".join(t.s for t in res.sheets[2].texts())
    assert "W_BAD" in s1_texts and "NO_SUCH_CONN:9" in s1_texts
    assert "W_BAD" in s3_texts
    har02 = next(c for c in res.checks if c.id == "HAR-02")
    assert har02.ok is False
    assert any("W_BAD" in f for f in har02.findings)


def test_multi_segment_branch_dimensions_segment_len_not_total_and_sanitizes_revision(tmp_path):
    c1 = Connector(
        id="J1", part_number="CON-1", cavity_count=2, formboard_xy=(0.0, 0.0),
        pins=[Pin(pin="1"), Pin(pin="2")],
    )
    c2 = Connector(
        id="P1", part_number="CON-2", cavity_count=2, formboard_xy=(120.0, 60.0),
        pins=[Pin(pin="1"), Pin(pin="2")],
    )
    spec = HarnessSpec(
        part_number="../../evil/HRN-1",
        revision="../REV_X",
        connectors=[c1, c2],
        wires=[Wire(id="W1", from_ref="J1", from_pin="1", to_ref="P1", to_pin="1",
                    gauge_awg=20, color="RD", spec="M22759/32", length_mm=180.0)],
        bundles=[
            Bundle(
                id="B1",
                branches=[
                    BundleBranch(
                        id="BR_M",
                        from_node="J1",
                        to_node="P1",
                        points_xy=[(0.0, 0.0), (120.0, 0.0), (120.0, 60.0)],
                        length_mm=180.0,
                    )
                ],
            )
        ],
    )
    out = tmp_path / "harness_out"
    res, paths = write_harness_drawings(spec, out)

    s2_texts = [t.s for t in res.sheets[1].texts()]
    # Segment dim on best_seg (120 mm) must label segment length 120, NEVER total 180!
    assert any("BR_M SEG: 120 mm" == txt for txt in s2_texts)
    assert not any(txt == "BR_M: 180 mm" for txt in s2_texts)
    # Total multi-segment branch length is reported explicitly in notes
    assert any("BR_M=180 mm" in txt for txt in s2_texts)

    all_written = [*paths["svg"], *paths["dxf"], paths["pdf"]]
    for p in all_written:
        assert p.is_file()
        assert p.resolve().is_relative_to(out.resolve())
        assert ".." not in p.name
