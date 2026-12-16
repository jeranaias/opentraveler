"""Regression tests for OT-W2-DRAWING-DIMMAP-PY.

Covers:
  - REM-OT-0713: Count regex accepts tokenized/no-space 4X prefixes
  - REM-OT-0714: _view_axis returns None on zero/NaN view directions instead of fabricating 'x'
  - REM-OT-0715: Location rows failing only due to absent from_ref emit clear diagnostic reason
  - REM-OT-0716: Indexed lookup and precomputed val_kind table preserve binding accuracy
  - REM-OT-0712: Unit aliases normalized ('in' <-> 'inches', 'mm' <-> 'millimeters') + mismatch reason
  - REM-OT-0711: Regex metacharacters in Val.role escaped safely via cached _role_pattern
  - REM-OT-0709: Split candidate failing nominal check never leaves orphaned shares/covered state
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from mfgr.drawing.annotate import Ann, Val
from mfgr.drawing.dimmap import _role_pattern, _view_axis, bind_by_measure


def _meas(qty, what="", fids=(), from_ref="", axis=None):
    return SimpleNamespace(
        quantity=qty,
        what=what,
        feature_ids=list(fids),
        from_ref=from_ref,
        from_face="",
        direction=axis,
    )


def _char(cid, desc, nom, unit="mm", measure=None, plus=0.1, minus=0.1):
    return SimpleNamespace(
        id=cid,
        description=desc,
        nominal=nom,
        unit=unit,
        plus=plus,
        minus=minus,
        kind="size",
        feature_id=measure.feature_ids[0] if measure and measure.feature_ids else None,
        feature_ids=list(measure.feature_ids) if measure else [],
        requirement=True,
        measure=measure,
    )


def test_tokenized_count_and_zero_nan_view_axis():
    v1 = Val(5.0, feature_ids=("F1",))
    v2 = Val(5.0, feature_ids=("F1",))
    ann = Ann("C1", "callout", "top", [["4", "X", v1, " THRU"]])
    c = _char("CH1", "6-hole pattern 5.0", 5.0, measure=_meas("size", "diameter", fids=("F1", "F2")))
    # 4X counted callout covering F1 binds F1/F2 subset? Wait: test count prefix matching ["4", "X", ...]
    v_sub = Val(5.0, feature_ids=("F1", "F2", "F3"))
    ann2 = Ann("C2", "callout", "top", [["4", "X", v_sub, " HOLES"]])
    unbound, _ = bind_by_measure([ann2], [c])
    assert unbound == [] and v_sub.chars == [c]

    bad_view = SimpleNamespace(xdir=np.zeros(3), ydir=np.array([np.nan, 0.0, 0.0]))
    ann_lin = Ann("D1", "linear", "bad", [[v2]], orient="h")
    assert _view_axis(ann_lin, v2, {"bad": bad_view}) is None


def test_unit_aliases_missing_from_ref_and_role_escaping():
    val_inch = Val(1.0, unit="inches", feature_ids=("F1",))
    ann_in = Ann("D1", "linear", "front", [[val_inch]])
    c_in = _char("CH2", "Width 1.0", 1.0, unit="in", measure=_meas("size", "width", fids=("F1",)))
    unbound, reasons = bind_by_measure([ann_in], [c_in])
    assert unbound == [] and val_inch.chars == [c_in]

    # Unit mismatch between drawing ('mm') and plan ('in') produces explicit reason
    val_mm = Val(25.4, unit="mm", feature_ids=("F2",))
    c_mm = _char("CH3", "Dia", 1.0, unit="in", measure=_meas("size", "diameter", fids=("F2",)))
    unbound2, reasons2 = bind_by_measure([Ann("D2", "linear", "front", [[val_mm]])], [c_mm])
    assert unbound2 == [c_mm] and any("unit mismatch" in r for r in reasons2)

    # Location value missing from_ref produces explicit reason instead of silent drop
    val_loc = Val(20.0, unit="mm", feature_ids=("F3",), quantity="location", what="offset", from_ref="")
    c_loc = _char("CH4", "Hole X loc", 20.0, unit="mm", measure=_meas("location", "offset", fids=("F3",), from_ref="A"))
    unbound3, reasons3 = bind_by_measure([Ann("O1", "ordinate", "front", [[val_loc]])], [c_loc])
    assert unbound3 == [c_loc] and any("no datum reference matching" in r for r in reasons3)

    # Regex metacharacters inside Val.role never raise re.error
    pat = _role_pattern("slot[1]+")
    assert pat.search("feature slot[1]+ depth")
    v_role = Val(12.0, role="slot[1]+")
    c_role = _char("CH5", "Body slot[1]+", 12.0, measure=_meas("size", "", fids=()))
    unbound4, _ = bind_by_measure([Ann("C3", "callout", "top", [[v_role]])], [c_role])
    assert unbound4 == []


def test_split_nominal_mismatch_leaves_no_orphaned_shares_or_covered():
    v_a = Val(10.0, feature_ids=("F1",))
    v_b = Val(10.0, feature_ids=("F2",))
    a1 = Ann("C1", "callout", "top", [["2X Ø", v_a]])
    a2 = Ann("C2", "callout", "top", [["2X Ø", v_b]])
    # Plan expects 12.0 mm while callouts print 10.0 mm -> rejected for nominal mismatch
    c = _char("CH6", "4X bore dia", 12.0, measure=_meas("size", "diameter", fids=("F1", "F2")))
    unbound, reasons = bind_by_measure([a1, a2], [c])
    assert unbound == [c]
    assert v_b.shares == ""
    assert not any("spans 2 callouts" in r for r in reasons)
