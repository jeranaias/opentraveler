"""Readiness: a value with more than 2 decimals is not a design value, except a reference
'(x)' on a sheet whose notes put the geometry on the model, printed correctly rounded."""

from __future__ import annotations

from test_drawing_parts import ch

from mfgr.drawing.annotate import Ann, Val
from mfgr.drawing.draft import decimal_reasons, has_model_basis

NOTES = ["1. BREAK SHARP EDGES.", "6. POCKET OUTLINES PER CAD MODEL."]


def _ann(v: Val, aid: str = "D1") -> Ann:
    return Ann(aid, "linear", "front", [[v]], side="top", p1=(0.0, 0.0), p2=(20.0, 0.0))


def test_model_basis_note():
    assert has_model_basis(NOTES)
    assert not has_model_basis(["1. BREAK SHARP EDGES."])


def test_reference_rounded_from_the_model_does_not_block_ready():
    a = _ann(Val(20.213, ref=True))
    assert a._part(a.values()[0]).startswith("(")
    assert decimal_reasons([a], {"D1"}, model_basis=True) == []


def test_reference_needs_the_model_basis_note():
    a = _ann(Val(20.213, ref=True))
    assert decimal_reasons([a], {"D1"}, model_basis=False)


def test_unplanned_value_printed_as_reference_is_exempt():
    a = _ann(Val(46.637, unplanned=True))
    assert decimal_reasons([a], {"D1"}, model_basis=True) == []


def test_wrongly_rounded_reference_still_blocks(monkeypatch):
    v = Val(20.213, ref=True)
    a = _ann(v)
    # the print says (20.3): more than half a unit in its last digit off the model
    monkeypatch.setattr(Ann, "_part", lambda self, p: "(20.3)")
    assert decimal_reasons([a], {"D1"}, model_basis=True)


def test_toleranced_or_ballooned_value_still_blocks():
    v = Val(20.213, chars=[ch("C001", "Pocket width 20.213", 20.213, tol=0.1)])
    assert decimal_reasons([_ann(v)], {"D1"}, model_basis=True)


def test_basic_value_still_blocks():
    a = _ann(Val(20.213))
    a.basic = True
    assert decimal_reasons([a], {"D1"}, model_basis=True)


def test_two_decimal_values_never_block():
    assert decimal_reasons([_ann(Val(20.25))], {"D1"}) == []
