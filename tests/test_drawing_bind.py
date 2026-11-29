"""Balloon binding: a characteristic goes only on a value whose feature and meaning
match it. A value of the same size elsewhere is never borrowed."""

from __future__ import annotations

import re

from test_drawing_parts import V, ch

from mfgr.drawing.annotate import Ann, Val, bind
from mfgr.drawing.draft import _without_tool
from mfgr.drawing.gdt import _review_text
from mfgr.model import Feature, FeatureKind


def feat(fid, kind):
    return Feature(id=fid, kind=kind, axis=V(0, 0, -1), location=V(0, 0, 0), params={})


FEATS = [feat("F001", FeatureKind.through_hole), feat("F010", FeatureKind.slot), feat("F008", FeatureKind.gusset)]


def callout(aid, *vals):
    return Ann(aid, "callout", "top", [list(vals)])


def test_fin_pitch_binds_to_the_slot_pitch_not_a_hole_offset():
    lug = Ann("D1", "linear", "top", [[Val(6.0, feature_ids=("F001",))]])
    slots = callout("L1", "ON ", Val(6.0, feature_ids=("F010",), role="pitch"), " PITCH")
    c = ch("C024", "Fin pitch 6", 6.0, tol=0.05)
    unbound, _ = bind([lug, slots], [c], FEATS)
    assert not unbound
    assert slots.values()[0].chars == [c]
    assert not lug.values()[0].chars


def test_a_pitch_value_takes_no_other_characteristic():
    slots = callout("L1", "ON ", Val(6.0, feature_ids=("F010",), role="pitch"), " PITCH")
    c = ch("C030", "Lug offset 6", 6.0)
    unbound, _ = bind([slots], [c], FEATS)
    assert unbound == [c]


def test_weld_size_is_never_a_linear_dimension():
    d = Ann("D1", "linear", "top", [[Val(6.0)]])
    c = ch("C025", "Fillet weld throat a6 upright, a5 gussets 6", 6.0, tol=1.0)
    unbound, _ = bind([d], [c], FEATS)
    assert unbound == [c] and not d.values()[0].chars


def test_plate_thickness_does_not_ride_on_a_slot_callout():
    slot = callout("L2", "2X ", Val(10.0, feature_ids=("F010",)), " SLOT")
    c = ch("C004", "Body size X 10.00 (between body faces)", 10.0)
    unbound, _ = bind([slot], [c], FEATS)
    assert unbound == [c]


def test_gusset_leg_does_not_ride_on_the_part_width():
    width = Ann("D2", "linear", "top", [[Val(80.0, generic=True, waxis="Y")]])
    c = ch("C018", "F008 gusset leg X 80", 80.0, fid="F008")
    unbound, _ = bind([width], [c], FEATS)
    assert unbound == [c]


def test_named_bore_location_still_binds():
    o = Ann("O1", "ordinate", "front", [[Val(90.0, feature_ids=("F001",))]])
    c = ch("C023", "Pin bore height above base 90", 90.0, tol=0.2)
    unbound, _ = bind([o], [c], FEATS)
    assert not unbound and o.values()[0].chars == [c]


def test_fin_thickness_binds_to_the_fin_value():
    slots = callout("L1", "ON ", Val(6.0, feature_ids=("F010",), role="pitch"), " PITCH")
    slots.lines.append(["14X FIN ", Val(2.0, kind="explicit", role="fin"), " THK"])
    c = ch("C023", "Fin thickness 2", 2.0, tol=0.1)
    unbound, _ = bind([slots], [c], FEATS)
    assert not unbound and slots.values()[1].chars == [c]


def test_notes_name_no_tool():
    assert _without_tool("Fin roots R2 from a 4 mm ball nose") == "Fin roots R2"
    assert _without_tool("Pocket corner radius R6, 10 mm end mill") == "Pocket corner radius R6"
    assert _without_tool("Weld per ISO 5817 class C") == "Weld per ISO 5817 class C"


def test_review_note_carries_no_zone_or_datum_letters():
    c = ch("C009", "6X through hole true position dia 0.5 | A | B on PCD 95 BASIC, 6X 60 deg BASIC", 0.0,
           tol=0.25, fid="F004")
    t = _review_text(c)
    assert t.startswith("6X THROUGH HOLE: LOCATION TOLERANCE")
    assert "POSITION" not in t  # the linter reads a GD&T word in a note as a frame written as text
    assert not re.search(r"\d(?!X)", t.replace("6X", ""))
    assert "|" not in t and "0.5" not in t
    c2 = ch("C020", "F022..F025 4X blind hole around F016 true position dia 0.8 | A | B | C", 0.0, tol=0.4,
            fid="F022")
    assert not re.search(r"F\d{3}", _review_text(c2))


def test_basic_value_in_a_callout_has_its_own_frame():
    v = Val(95.0, prefix="Ø", role="pcd")
    v.basic = True
    assert v.render() == "│ Ø95 │"
    v.chars.append(ch("C024", "6X through hole PCD 95.00", 95.0, tol=0.1, fid="F004"))
    assert "│" not in v.render()  # an engineer +/- value is never basic


def test_every_characteristic_symbol_is_stroked():
    # TOL-16: a symbol set as text renders as a box in fonts without the glyph
    from mfgr.drawing.export import svg_text
    from mfgr.drawing.gdt import SYM
    from mfgr.drawing.sheet import SYMBOLS, Sheet, Text, symbol_strokes

    for name, glyph in SYM.items():
        assert glyph in SYMBOLS, name
        assert symbol_strokes(SYMBOLS[glyph], 3.5), name
    sh = Sheet()
    sh.add(Text(50, 50, "│ ⌓ │ 0.5 │ A │", 3.5))
    assert "⌓" not in svg_text(sh)
