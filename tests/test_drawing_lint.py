"""Drawing linter: every machine-checked rule fires on a small hand-drawn sheet
that breaks it, and stays quiet on one that does not."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from drawing_lint_svg import Sheet
from mfgr.drawing_lint import lint, lint_text, read_svg, score, verdict
from mfgr.drawing_lint.__main__ import main as cli_main
from mfgr.drawing_lint.rules import numbers

FIX = Path(__file__).parent / "fixtures" / "drawing_lint"

META_HUB = {
    "part_number": "OT-9001", "revision": "A", "material": "316 stainless steel",
    "tolerances": [
        {"feature": "Shaft bore dia", "nominal": 25.0, "plus": 0.021, "minus": 0.0, "critical": True, "note": "H7"},
    ],
    "notes": [],
}


def run(sh: Sheet, tmp_path: Path, **kw):
    p = tmp_path / "sheet.svg"
    p.write_text(sh.svg(), encoding="utf-8")
    return lint(str(p), **kw)


def rules(found, sev=None):
    return {v.rule for v in found if sev is None or v.severity.value == sev}


# ---------------------------------------------------------------- reader

def test_reader_finds_frame_title_scale_and_views(tmp_path):
    sh = Sheet().plate()
    sm = read_svg(sh.svg())
    assert sm.frame == (10, 10, 410, 287)
    assert sm.title == pytest.approx((220, 227, 410, 287), abs=1.5)
    assert sm.scale == 1.0 and sm.scale_text == "1:1"
    assert len(sm.views) == 1 and not sm.views[0].pictorial
    assert {t.region for t in sm.texts if t.s.startswith("2. UNLESS")} == {"notes"}
    assert len(sm.arrows) == 4


def test_reader_joins_runs_split_by_symbol_glyphs():
    sh = Sheet(notes=False)
    sh.text(100, 100, "4X Ø3.3 ")
    from mfgr.drawing_lint.svgsheet import _text_width

    x = 100 + _text_width("4X Ø3.3 ", 3.5, False)
    sh.depth_glyph(x, 100)
    sh.text(x + 0.95 * 3.5, 100, "10")
    sm = read_svg(sh.svg())
    assert "4X Ø3.3 ↧ 10" in [t.s for t in sm.texts]


def test_reader_rotated_text_box_runs_upward():
    sh = Sheet(notes=False).text(50, 150, "57.213", rot=90)
    t = next(t for t in read_svg(sh.svg()).texts if t.s == "57.213")
    assert t.rot == 90
    assert t.box[3] == pytest.approx(150, abs=0.01) and t.box[1] < 140  # extends up from the anchor
    assert t.box[2] - t.box[0] == pytest.approx(3.5, abs=0.01)


def test_reader_path_circle_and_untagged_balloon():
    sh = Sheet(notes=False)
    sh.path("M 110 100 A 10 10 0 0 1 90 100 A 10 10 0 0 1 110 100 Z")
    sh.circle(200, 100, 3.6, "medium").text(198.5, 101, "7")
    sm = read_svg(sh.svg())
    assert any(abs(c.r - 10) < 0.05 and abs(c.cx - 100) < 0.05 for c in sm.circles)
    assert [b.numbers for b in sm.balloons] == [[7]] and not sm.balloons[0].tagged


def test_number_tokens():
    k = {(n.text, n.kind) for n in numbers("4X Ø11 THRU M10x1.5-6H +0.021 ±0.1 45° R6")}
    assert ("4", "count") in k and ("11", "nominal") in k and ("10", "thread") in k
    assert ("1.5", "other") in k and ("0.021", "tol") in k and ("0.1", "tol") in k
    assert ("45", "angle") in k and ("6", "nominal") in k


# ---------------------------------------------------------------- the clean sheet

def test_clean_plate_passes(tmp_path):
    found = run(Sheet().plate(), tmp_path, meta={"part_number": "OT-9001", "revision": "A"})
    ok, counts = verdict(found)
    assert ok, [str(v) for v in found]


# ---------------------------------------------------------------- inspection linkage

def test_duplicate_balloons_and_mismatched_range(tmp_path):
    sh = Sheet().plate()
    sh.balloon("1", ["C001"], 330, 60).balloon("1", ["C002"], 330, 80)  # number used twice
    sh.balloon("2", ["C001"], 330, 100)  # C001 ballooned twice
    sh.balloon("3-5", ["C003", "C004"], 330, 120)  # three numbers, two characteristics
    found = run(sh, tmp_path)
    msgs = " | ".join(v.message for v in found)
    assert {"INS-01", "INS-04"} <= rules(found, "major")
    assert "balloon number 1 appears 2 times" in msgs
    assert "C001 is ballooned 2 times" in msgs
    assert "covers 3 number(s) but only 2 characteristic(s)" in msgs


def test_one_number_for_several_characteristics(tmp_path):
    found = run(Sheet().plate().balloon("4", ["C004", "C005", "C006"], 330, 60), tmp_path)
    assert any(v.rule == "INS-01" and "hides 3 characteristics" in v.message for v in found)


def test_holes_belong_to_their_view_and_short_crosses_count(tmp_path):
    sh = Sheet().plate(40, 40, 160, 120)
    sh.rect(40, 130, 160, 142)  # front view below the plan, same width
    for hx, hy in ((60, 60), (140, 60), (60, 100), (140, 100)):
        sh.circle(hx, hy, 3.3).line(hx - 1.2, hy, hx + 1.2, hy, "thin").line(hx, hy - 1.2, hx, hy + 1.2, "thin")
    sm = read_svg(sh.svg())
    assert len(sm.views) == 2  # the holes joined the plan view
    found = run(sh, tmp_path)
    assert not {"CON-02", "CON-03"} & rules(found), [str(v) for v in found]


def test_title_block_symbol_is_not_drawing_content(tmp_path):
    sh = Sheet().plate()
    sh.circle(380, 262, 3, "visible").line(370, 262, 397, 262, "center")  # projection symbol in the title block
    assert not {"CON-03", "CON-04"} & rules(run(sh, tmp_path))


def test_plan_linkage(tmp_path):
    sh = Sheet().plate().balloon("1", ["C001"], 330, 60).balloon("2", ["C099"], 330, 80)
    plan = {"characteristics": [
        {"id": "C001", "description": "Width", "nominal": 260, "critical": False},
        {"id": "C002", "description": "Bore", "nominal": 25, "critical": True},
    ]}
    drawing = {"dimensions": [{"characteristic_id": "C001", "view": "front", "text": "260", "balloon": 3}]}
    found = run(sh, tmp_path, plan=plan, drawing=drawing)
    by = {(v.rule, v.severity.value) for v in found}
    assert ("INS-02", "critical") in by  # critical characteristic not ballooned
    assert ("INS-03", "major") in by  # C099 is not in the plan
    assert ("INS-05", "major") in by  # sheet says 1, record says 3


def test_stacked_balloons_on_one_dimension(tmp_path):
    sh = Sheet().plate()
    sh.text(340, 60, "101.136")
    sh.balloon("7", ["C007"], 325, 58.8).balloon("8", ["C008"], 333.2, 58.8)
    found = run(sh, tmp_path)
    assert any(v.rule == "INS-06" and "7, 8" in v.message for v in found)
    assert "CMP-04" in rules(found, "major")


def test_plan_from_pipeline_summary(tmp_path):
    from mfgr.drawing_lint import load_plan

    p = tmp_path / "summary.json"
    p.write_text(json.dumps({"plan": ["C001 None Overall length 312.00 312.0 mm", "C002 F003 Hole dia 12.00 12.0 mm"]}))
    plan = load_plan(str(p))
    assert [c["id"] for c in plan] == ["C001", "C002"] and plan[1]["nominal"] == 12.0


# ---------------------------------------------------------------- tolerancing

def _bore_sheet(*texts):
    sh = Sheet(pn="OT-9001").plate()
    sh.circle(170, 120, 12.5).line(154, 120, 186, 120, "center").line(170, 104, 170, 136, "center")
    for x, y, s in texts:
        sh.text(x, y, s)
    return sh


@pytest.mark.parametrize("texts,ok", [
    ([(320, 80, "Ø25")], False),
    ([(320, 80, "Ø25 H7")], True),
    ([(320, 80, "Ø25 H7 (+0.021/0)")], True),
    ([(320, 80, "Ø25"), (327, 78.2, "+0.021"), (327, 82.2, "0")], True),
    ([(320, 80, "Ø25.021"), (320, 84.5, "25.000")], True),
    ([(320, 80, "Ø25 ±0.1")], False),
])
def test_critical_fit_tolerance(tmp_path, texts, ok):
    found = run(_bore_sheet(*texts), tmp_path, meta=META_HUB)
    crit = [v for v in found if v.rule == "TOL-01"]
    assert (not crit) == ok, [str(v) for v in crit]
    if not ok:
        assert crit[0].severity.value == "critical"


def test_weld_size_limits_in_a_note(tmp_path):
    # welded bracket C024: z5 fillet +1/0. AWS A2.4 puts the size in the symbol and the limits in
    # a note; the symbol's bare '5' plus a note stating the limits satisfies TOL-01
    meta = {"part_number": "OT-9001", "revision": "A", "tolerances": [
        {"feature": "fillet weld z5 (a3.5) x 38 long both sides", "nominal": 5.0, "plus": 1.0, "minus": 0.0}]}

    def sheet(note):
        sh = Sheet().plate().text(300, 80, "5").text(312, 80, "38")
        return sh.text(20, 259, note, 3.5) if note else sh

    assert "TOL-01" not in rules(run(sheet("4. FILLET WELD SIZES +1/0 UNLESS OTHERWISE SPECIFIED."), tmp_path, meta=meta))
    for bad in (None,                                          # no limits anywhere
                "4. FILLET WELD SIZES +2/0 UNLESS OTHERWISE SPECIFIED.",   # other limits
                "4. ALL DIMENSIONS +1/0."):                    # not about weld size
        found = run(sheet(bad), tmp_path, meta=meta)
        assert any(v.rule == "TOL-01" and "without its tolerance" in v.message for v in found), bad


def test_tolerance_missing_entirely(tmp_path):
    found = run(_bore_sheet(), tmp_path, meta=META_HUB)
    assert any(v.rule == "TOL-01" and "not dimensioned anywhere" in v.message for v in found)


def test_limit_dimensions_are_not_derived_values(tmp_path):
    found = run(_bore_sheet((320, 80, "Ø25.021"), (320, 84.5, "25.000")), tmp_path, meta=META_HUB)
    assert "CMP-04" not in rules(found)


def test_runout_and_thread_requirements(tmp_path):
    meta = {"part_number": "OT-9001", "revision": "A", "tolerances": [
        {"feature": "Flange face runout to bore", "nominal": 0.0, "plus": 0.02, "minus": 0.0, "critical": True,
         "note": "axial runout 0.02 to datum A"},
        {"feature": "Thread M30x1.5-6g", "nominal": 30.0, "plus": 0, "minus": 0, "critical": False},
    ], "notes": ["Datum A = 25 H7 bore"]}
    bad = run(_bore_sheet((320, 80, "M30")), tmp_path, meta=meta)
    assert ("TOL-01", "critical") in {(v.rule, v.severity.value) for v in bad}
    assert ("TOL-07", "major") in {(v.rule, v.severity.value) for v in bad}
    assert "TOL-04" in rules(bad)  # datum A has no symbol
    sh = _bore_sheet((320, 80, "M30x1.5-6g"), (320, 100, "0.02"), (330, 100, "A"), (320, 110, "A"))
    sh.rect(318.5, 106.0, 324.5, 111.5, "thin")  # the datum feature symbol's box
    good = run(sh, tmp_path, meta=meta)
    assert not {"TOL-01", "TOL-07", "TOL-04"} & rules(good), [str(v) for v in good]


def test_no_general_tolerance_block(tmp_path):
    sh = Sheet(notes=False).plate()
    sh.text(20, 241, "1. DIMENSIONS ARE IN MILLIMETERS.").text(20, 247, "2. BREAK SHARP EDGES.")
    found = run(sh, tmp_path)
    assert "TOL-03" in rules(found, "major")


def test_surface_finish_requirement(tmp_path):
    meta = {"part_number": "OT-9001", "notes": ["Groove surface finish Ra 0.8 for static face seal"]}
    assert "TOL-06" in rules(run(Sheet().plate(), tmp_path, meta=meta), "major")
    assert "TOL-06" not in rules(run(Sheet().plate().text(320, 60, "Ra 0.8"), tmp_path, meta=meta))


def test_tap_drill_callout_is_critical(tmp_path):
    found = run(Sheet().plate().text(320, 60, "(TAP DRILL FOR M10)"), tmp_path)
    assert "CMP-07" in rules(found, "critical")


# ---------------------------------------------------------------- conventions

def _flange(callout: str | None, centre_circle=True, scale="1:1"):
    sh = Sheet(scale=scale).plate(40, 40, 300, 220)
    cx, cy, R = 170, 130, 47.5
    sh.circle(cx, cy, 60).circle(cx, cy, 12.5)
    sh.line(cx - 66, cy, cx + 66, cy, "center").line(cx, cy - 66, cx, cy + 66, "center")
    for k in range(6):
        a = math.radians(30 + 60 * k)
        hx, hy = cx + R * math.cos(a), cy + R * math.sin(a)
        sh.circle(round(hx, 4), round(hy, 4), 5.5)
        sh.line(hx - 8, hy, hx + 8, hy, "center").line(hx, hy - 8, hx, hy + 8, "center")
    if centre_circle:
        sh.circle(cx, cy, R, "center")
    if callout:
        sh.text(305, 60, callout)
    return sh


def test_bolt_circle_needs_pcd_callout(tmp_path):
    bad = run(_flange(None), tmp_path)
    assert any(v.rule == "CON-07" and "6 holes Ø11" in v.message and "Ø95" in v.message for v in bad)
    good = run(_flange("6X Ø11 THRU EQ SP ON Ø95 PCD"), tmp_path)
    assert "CON-07" not in rules(good), [str(v) for v in good if v.rule == "CON-07"]
    no_line = run(_flange("6X Ø11 THRU EQ SP ON Ø95 PCD", centre_circle=False), tmp_path)
    assert ("CON-07", "minor") in {(v.rule, v.severity.value) for v in no_line}


def _hex_field_with_pem(dx: float = 100.0) -> Sheet:
    """The enclosure's 37X Ø4 hex field (5.5 pitch, columns vertical) centred at (60, 150)
    and a Ø4.22 PEM hole at (10, 127), shifted dx right: the PEM hole is 65.95 from exactly
    three field holes."""
    sh = Sheet().plate(40, 40, 300, 220)
    for q in range(-3, 4):
        for r in range(-3, 4):
            if max(abs(q), abs(r), abs(q + r)) > 3:
                continue
            x, y = 5.5 * (r * math.sqrt(3) / 2), 5.5 * (q + r / 2)
            sh.circle(round(60 + dx + x, 4), round(150 + y, 4), 2.0)
    sh.circle(10 + dx, 127, 2.11)
    sh.text(200, 180, "37X Ø4 THRU STAGGERED 60° ON 5.5 PITCH")
    return sh


def test_holes_of_a_hex_field_are_not_a_bolt_circle(tmp_path):
    # enclosure (drawing/integ1 f8628e9): three field holes 65.95 from a PEM hole read as a Ø131.9 PCD
    found = run(_hex_field_with_pem(), tmp_path)
    assert "CON-07" not in rules(found), [str(v) for v in found if v.rule == "CON-07"]
    # a real bolt circle with no callout still fails, field or no field
    sh = _flange(None)
    assert any(v.rule == "CON-07" and v.severity.value == "major" for v in run(sh, tmp_path))


def test_characteristic_symbol_set_as_font_text_is_major(tmp_path):
    # robot (drawing/sheet-lane 6964848): the profile frames set '⌓' as text; the PDF shows a filled box
    sh = _frame(Sheet().plate(), 310, 60, ["0.5", "A", "B", "D"])
    sh.text(312.0, 63.7, "⌓")
    hits = [v for v in run(sh, tmp_path) if v.rule == "TOL-16"]
    assert len(hits) == 1 and hits[0].severity.value == "major" and "⌓" in hits[0].message
    stroked = _frame(Sheet().plate(), 310, 60, ["0.5", "A", "B", "D"])  # symbol drawn as strokes
    assert "TOL-16" not in rules(run(stroked, tmp_path))


def test_toleranced_row_ballooned_on_a_reference_dimension_is_major(tmp_path):
    # spindle (drawing/sheet-lane 6964848): C001 overall 312 ±0.4 ballooned on '(312)'
    rows = [_row("C001", "Overall length 312.00", 312.0, 0.4, 0.4)]
    dims = [{"characteristic_id": "C001", "text": "(312)", "view": "front", "balloon": 12}]
    hits = [v for v in run(Sheet().plate(), tmp_path, plan={"characteristics": rows}, drawing={"dimensions": dims})
            if v.rule == "INS-11"]
    assert len(hits) == 1 and hits[0].severity.value == "major" and "balloon 12" in hits[0].message
    dims[0]["text"] = "312"
    found = run(Sheet().plate(), tmp_path, plan={"characteristics": rows}, drawing={"dimensions": dims})
    assert "INS-11" not in rules(found)
    # pump hub (feat/map-bind bc37988): groove OD 73.2 ±0.25 ballooned on the callout's '(Ø73.2)'
    rows = [_row("C014", "F012 groove outer dia", 73.2, 0.25, 0.25), _row("C015", "F012 groove inner dia", 66.0, 0.25, 0.25),
            _row("C016", "F013 dia 60", 60.0, 0.0, 0.03)]
    call = "FACE GROOVE ID Ø66 OD (Ø73.2) SEE DETAIL D"
    dims = [{"characteristic_id": "C014", "text": call, "view": "front", "balloon": 9},
            {"characteristic_id": "C015", "text": call, "view": "front", "balloon": 8},
            {"characteristic_id": "C016", "text": "Ø60 h7 (0/-0.03)", "view": "front", "balloon": 10}]
    hits = [v for v in run(Sheet().plate(), tmp_path, plan={"characteristics": rows}, drawing={"dimensions": dims})
            if v.rule == "INS-11"]
    assert len(hits) == 1 and "balloon 9" in hits[0].message


def test_fill_ceiling_is_eighty_percent(tmp_path):
    # quad at A3 2:1 measured 77% and reads clear at full size (round 27): the ceiling is 80%
    from mfgr.drawing_lint.rules import Config
    assert Config().fill_max == 0.80
    msgs = [v.message for v in run(Sheet().plate(12, 12, 405, 220), tmp_path) if v.rule == "LAY-07"]
    assert any("above 80%" in m for m in msgs), msgs
    mid = Sheet().plate(15, 15, 380, 195)
    fill = [v for v in run(mid, tmp_path, config=Config(fill_max=0.70)) if v.rule == "LAY-07"]
    assert fill and "above 70%" in fill[0].message  # between 70 and 80: crowded only under a lower ceiling
    assert "LAY-07" not in rules(run(mid, tmp_path))


def test_thread_that_lost_its_designation_is_critical(tmp_path):
    # gearbox (integ1 ce45ba9): the 6X M6 around the output bore printed as '6X Ø5 ↧11 (Ø5) ↧14'
    bad = {"dimensions": [{"text": "6X Ø5 ↧11 (Ø5) ↧14 EQ SP ON │ Ø86 │ PCD", "view": "bottom", "balloon": 30}]}
    found = [v for v in run(Sheet().plate(), tmp_path, drawing=bad) if v.rule == "CMP-07"]
    assert len(found) == 1 and found[0].severity.value == "critical"
    good = {"dimensions": [{"text": "4X M6X1-6H ↧11 (Ø5) ↧14 EQ SP ON │ Ø66 │ PCD", "view": "bottom", "balloon": 27},
                           {"text": "6X Ø5.5 THRU ⌴ Ø9.5 ↧5.5", "view": "top", "balloon": 15}]}
    assert "CMP-07" not in rules(run(Sheet().plate(), tmp_path, drawing=good))


def test_balloon_limits_must_match_the_print(tmp_path):
    # heatsink (published): C025 slot pitch 6 ±0.1 and C035 fin pitch 6 ±0.05 on one '6 ±0.05 PITCH'
    call = "13X 80 X 4 SLOT ↧32 R2 ON 6 ±0.05 PITCH 14X FIN (2) THK"
    rows = [_row("C025", "13X slot pitch Y 6", 6.0, 0.1, 0.1), _row("C035", "Fin pitch 6", 6.0, 0.05, 0.05),
            _row("C009", "keyway depth over bore 28.3", 28.3, 0.2, 0.0), _row("C003", "bore H7", 25.0, 0.021, 0.0),
            _row("C004", "keyway depth t1", 4.0, 0.2, 0.0), _row("C015", "M6 thread", 6.0, 0.0, 0.0)]
    dims = [{"characteristic_id": "C025", "text": call, "view": "top", "balloon": 16},
            {"characteristic_id": "C035", "text": call, "view": "top", "balloon": 17},
            {"characteristic_id": "C009", "text": "28.3 +0.2/0", "view": "right", "balloon": 11},
            {"characteristic_id": "C003", "text": "Ø25 H7 (+0.021/0) THRU │ A │", "view": "right", "balloon": 18},
            {"characteristic_id": "C004", "text": "21 0/-0.2", "view": "front", "balloon": 32},
            {"characteristic_id": "C015", "text": "4X M6X1-6H ↧11 (Ø5) ↧14", "view": "bottom", "balloon": 27}]
    hits = [v for v in run(Sheet().plate(), tmp_path, plan={"characteristics": rows}, drawing={"dimensions": dims})
            if v.rule == "INS-13"]
    assert len(hits) == 1 and "balloon 16" in hits[0].message and hits[0].severity.value == "major"


def test_frame_with_four_datums_is_major(tmp_path):
    # gearbox (integ1 ce45ba9): 12X Ø9 at ⌖ Ø0.8 | A | B | C | D | - A, B, C already fix the part
    bad = {"dimensions": [{"text": "12X Ø9 THRU │ ⌖ │ Ø0.8 │ A │ B │ C │ D │", "view": "top", "balloon": 11}]}
    found = [v for v in run(Sheet().plate(), tmp_path, drawing=bad) if v.rule == "TOL-17"]
    assert len(found) == 1 and found[0].severity.value == "major"
    good = {"dimensions": [
        {"text": "Ø28 H8 (+0.033/0) THRU │ ⟂ │ 0.02 │ A │ │ ⌖ │ Ø0.8 │ A │ B │ C │   │ D │", "view": "right", "balloon": 25},
        {"text": "KEYSEAT 8 JS9 │ ⌖ │ 0.8 │ A-B │ C │", "view": "front", "balloon": 28}]}
    assert "TOL-17" not in rules(run(Sheet().plate(), tmp_path, drawing=good))


def test_frame_whose_balloon_binds_only_the_size_is_major(tmp_path):
    # spindle (feat/map-bind bc37988): the rear journal's total-runout frame rides on 'Ø30 j5',
    # whose balloon 19 binds only the size row
    rows = [_row("C017", "F007 dia 30 j5", 30.0, 0.005, 0.004), _row("C019", "F008 dia 30 j5", 30.0, 0.005, 0.004),
            _row("C034", "Journal total runout 0.003 A-B", 0.0, 0.003, 0.0)]
    front = "Ø30 j5 (+0.005/-0.004) │ ⌰ │ 0.003 │ A-B │   │ A │"
    rear = "Ø30 j5 (+0.005/-0.004) │ ⌰ │ 0.003 │ A-B │   │ B │"
    dims = [{"characteristic_id": "C017", "text": front, "view": "front", "balloon": 17},
            {"characteristic_id": "C034", "text": front, "view": "front", "balloon": 18},
            {"characteristic_id": "C019", "text": rear, "view": "front", "balloon": 19}]
    hits = [v for v in run(Sheet().plate(), tmp_path, plan={"characteristics": rows}, drawing={"dimensions": dims})
            if v.rule == "INS-12"]
    assert len(hits) == 1 and hits[0].severity.value == "major" and "balloon(s) 19" in hits[0].message
    rows.append(_row("C035", "Rear journal total runout 0.003 A-B", 0.0, 0.003, 0.0))
    dims.append({"characteristic_id": "C035", "text": rear, "view": "front", "balloon": 20})
    found = run(Sheet().plate(), tmp_path, plan={"characteristics": rows}, drawing={"dimensions": dims})
    assert "INS-12" not in rules(found)


def test_bolt_circle_at_half_scale(tmp_path):
    # drawn at 1:2 the same circles stand for a Ø190 bolt circle with Ø22 holes
    bad = run(_flange("6X Ø11 THRU EQ SP ON Ø95 PCD", scale="1:2"), tmp_path)
    assert any(v.rule == "CON-07" and "Ø190" in v.message for v in bad)


def test_rectangular_hole_pattern_is_not_a_bolt_circle(tmp_path):
    sh = Sheet().plate()
    sh.circle(170, 120, 20)
    for hx in (120, 220):
        for hy in (80, 160):
            sh.circle(hx, hy, 4).line(hx - 7, hy, hx + 7, hy, "center").line(hx, hy - 7, hx, hy + 7, "center")
    sh.line(146, 120, 194, 120, "center").line(170, 96, 170, 144, "center")
    assert "CON-07" not in rules(run(sh, tmp_path))


def test_missing_centre_marks_and_overrun(tmp_path):
    sh = Sheet().plate()
    sh.circle(100, 100, 6)  # no centre mark
    sh.circle(200, 100, 6).line(185, 100, 215, 100, "center").line(200, 99, 200, 101, "center")
    found = run(sh, tmp_path)
    assert "CON-03" in rules(found, "major")
    over = [v for v in found if v.rule == "CON-04"]
    assert any("more than" in v.message for v in over) and any("stop less" in v.message for v in over)


def test_an_axis_through_another_holes_centre_is_not_its_centre_mark(tmp_path):
    # the gearbox (FIX lane PR #39): a hidden cross bore's axis (x 219.5-234.5, overrunning its
    # hidden lines at 222 and 232 by 2.5) passes through a dowel hole's centre at 232.3
    sh = Sheet().plate(100, 60, 234.5, 190)
    sh.line(222, 119.3, 222, 133.3, "hidden").line(232, 119.3, 232, 133.3, "hidden")
    sh.line(222, 119.3, 232, 119.3, "hidden").line(222, 133.3, 232, 133.3, "hidden")
    sh.circle(232.3, 126.3, 2.25).line(227.5, 126.3, 237.0, 126.3, "center").line(232.3, 121.5, 232.3, 131.1, "center")
    sh.line(219.5, 126.3, 234.5, 126.3, "center")
    assert "CON-04" not in rules(run(sh, tmp_path))


def test_lopsided_or_short_centre_mark_still_fires(tmp_path):
    # a midpoint-only test would drop these as 'not centred on the hole' and pass them silently
    for x1, x2 in ((197.0, 209.0),    # stops 1 mm inside the hole on the left
                   (195.8, 210.0)):   # 0.2 past on the left, 6 on the right
        sh = Sheet().plate()
        sh.circle(200, 100, 4).line(x1, 100, x2, 100, "center").line(200, 94, 200, 106, "center")
        found = run(sh, tmp_path)
        assert any(v.rule == "CON-04" and "stop less" in v.message for v in found), (x1, x2)


def test_turned_part_needs_axis_centreline_and_section(tmp_path):
    sh = Sheet().plate(40, 100, 340, 140)
    sh.line(41, 112, 339, 112, "hidden").line(41, 128, 339, 128, "hidden")  # Ø16 bore by hidden lines
    geo = {"is_rotational": True,
           "bbox": {"min": {"x": 0, "y": -20, "z": -20}, "max": {"x": 300, "y": 20, "z": 20}},
           "features": [{"kind": "turned_diameter", "axis": {"x": 1, "y": 0, "z": 0}},
                        {"kind": "through_hole", "axis": {"x": 1, "y": 0, "z": 0},
                         "location": {"x": 150, "y": 0, "z": 0}}]}
    found = run(sh, tmp_path, geometry=geo)
    msgs = [v.message for v in found]
    assert any(v.rule == "CON-06" and "bore on its axis" in v.message for v in found), msgs
    assert any(v.rule == "CON-03" and "centreline" in v.message for v in found)
    assert any(v.rule == "CMP-03" for v in found) is False  # nothing is dimensioned to the hidden lines yet


def test_section_view_satisfies_and_must_be_complete(tmp_path):
    sh = Sheet().plate(40, 100, 340, 140)
    sh.line(30, 120, 350, 120, "center")
    sh.line(41, 128, 339, 128, "visible")  # bore wall, seen in section
    for k in range(8):
        x = 60 + 10 * k
        sh.line(x, 128, x + 12, 140, "thin")
    sh.text(160, 150, "SECTION A-A")
    found = run(sh, tmp_path, geometry={"is_rotational": True, "features": []})
    assert any(v.rule == "CON-06" and "cutting-plane" in v.message for v in found)
    sh.line(190, 95, 190, 99, "cutting")
    assert not [v for v in run(sh, tmp_path) if v.rule == "CON-06"]


def test_leaders_at_45_degrees_are_not_hatching(tmp_path):
    sh = Sheet().plate(40, 100, 340, 140)
    for k in range(5):
        x = 60 + 50 * k
        sh.line(x, 100, x + 15, 85, "thin").arrow((x, 100), (-1, 1))
        sh.text(x + 16, 86, f"NOTE {k}")
    meta = {"part_number": "OT-9001", "description": "hub with keyed bore", "tolerances": []}
    assert any(v.rule == "CON-06" and "no section" in v.message for v in run(sh, tmp_path, meta=meta))


def test_dimension_from_hidden_line(tmp_path):
    sh = Sheet().plate()
    sh.line(120, 40, 120, 200, "hidden")  # an internal step seen through the wall
    sh.line(120, 39, 120, 28, "thin")  # extension line taken from it
    sh.line(40, 39, 40, 28, "thin")
    sh.line(40, 30, 120, 30, "thin").arrow((40, 30), (-1, 0)).arrow((120, 30), (1, 0))
    sh.text(76, 28.5, "80")
    found = run(sh, tmp_path)
    assert "CMP-03" in rules(found, "major"), [str(v) for v in found]


def test_arrow_on_hidden_line_and_arrow_in_space(tmp_path):
    sh = Sheet().plate()
    sh.line(120, 60, 120, 180, "hidden")
    sh.line(120, 100, 140, 80, "thin").arrow((120, 100), (-1, 1))  # leader onto the hidden line
    sh.line(250, 300 - 160, 270, 300 - 180, "thin").arrow((250, 140), (-1, 1))  # ends inside the plate on nothing
    found = run(sh, tmp_path)
    assert "CMP-03" in rules(found, "major")
    assert "LAY-05" in rules(found, "major")


def test_views_out_of_projection(tmp_path):
    sh = Sheet().plate(40, 40, 200, 160)
    sh.rect(220, 45, 300, 165)  # side view shifted 5 mm
    found = run(sh, tmp_path)
    assert any(v.rule == "CON-02" and "5.0 mm" in v.message for v in found)
    sh2 = Sheet().plate(40, 40, 200, 160)
    sh2.rect(220, 40, 300, 160)
    assert "CON-02" not in rules(run(sh2, tmp_path))


def test_aligned_text_on_asme_sheet(tmp_path):
    found = run(Sheet().plate().text(320, 80, "57.25", rot=90), tmp_path)
    assert ("CON-09", "minor") in {(v.rule, v.severity.value) for v in found}


# ---------------------------------------------------------------- layout

def test_small_text_and_overlaps(tmp_path):
    sh = Sheet().plate()
    sh.text(320, 60, "SMALL NOTE", 3.0)
    sh.text(320, 80, "OVERLAP ONE").text(325, 80.5, "OVERLAP TWO")
    found = run(sh, tmp_path)
    assert "LAY-01" in rules(found, "major") and "LAY-02" in rules(found, "major")


def test_line_through_text(tmp_path):
    sh = Sheet().plate().text(100, 121, "Ø12 THRU")  # sits on nothing ...
    sh.line(90, 120, 140, 120, "thin")  # ... until a line is drawn through it
    assert "LAY-03" in rules(run(sh, tmp_path), "major")


def test_leaders_crossing(tmp_path):
    sh = Sheet().plate()
    sh.line(60, 60, 120, 120, "thin").arrow((60, 60), (-1, -1))
    sh.line(60, 120, 120, 60, "thin").arrow((60, 120), (-1, 1))
    sh.line(40, 60, 60, 60, "visible").line(40, 120, 60, 120, "visible")
    assert "LAY-04" in rules(run(sh, tmp_path), "major")


def test_balloon_overlaps(tmp_path):
    sh = Sheet().plate().balloon("1", ["C001"], 330, 60).balloon("2", ["C002"], 333, 60)
    sh.balloon("3", ["C003"], 40, 100)  # on the outline
    found = run(sh, tmp_path)
    assert sum(1 for v in found if v.rule == "LAY-06") == 2


def test_balloon_on_an_extension_line(tmp_path):
    sh = Sheet().plate().balloon("1", ["C001"], 300, 215)  # the 260 extension line runs through it
    assert any(v.rule == "LAY-06" and "crossed" in v.message for v in run(sh, tmp_path))


def test_sheet_fill(tmp_path):
    low = run(Sheet().plate(40, 40, 120, 100), tmp_path)
    assert any(v.rule == "LAY-07" and "below" in v.message for v in low)
    high = run(Sheet().plate(30, 20, 400, 215).rect(20, 222, 210, 284, "visible"), tmp_path)
    assert any(v.rule == "LAY-07" and "above" in v.message for v in high)


def test_part_drawn_as_a_speck_is_major(tmp_path):
    # welded (sheet-lane choose step, before its floor): A3 at 1:10, dimensions fanned out so
    # LAY-07 passed while the part itself was a speck
    speck = Sheet(scale="1:10").plate(150, 100, 166, 112)
    for k in range(6):
        speck.line(60 + 50 * k, 60, 60 + 50 * k, 200, "thin").text(58 + 50 * k, 56, f"{10 * k}")
    found = run(speck, tmp_path)
    assert "LAY-12" in rules(found, "major")
    assert "LAY-12" not in rules(run(Sheet().plate(), tmp_path))


def test_non_standard_scale(tmp_path):
    assert "LAY-08" in rules(run(Sheet(scale="1:2.5").plate(), tmp_path), "minor")


def test_text_outside_frame_or_in_title_block(tmp_path):
    found = run(Sheet().plate().text(405, 100, "OUTSIDE").text(215, 229, "INTO TB"), tmp_path)
    assert sum(1 for v in found if v.rule == "LAY-10") == 2


# ---------------------------------------------------------------- title block and notes

def test_title_block_and_identity(tmp_path):
    found = run(Sheet(material="NOT SPECIFIED").plate(), tmp_path, meta={"part_number": "OT-1234", "revision": "B"})
    by = {(v.rule, v.severity.value) for v in found}
    assert ("TBN-01", "major") in by and ("TBN-02", "critical") in by


def test_notes_need_units_edge_break_and_numbering(tmp_path):
    sh = Sheet(notes=False).plate()
    sh.text(20, 235, "NOTES:", bold=True).text(20, 241, "1. UNLESS OTHERWISE SPECIFIED, TOLERANCES ±0.1.")
    sh.text(20, 247, "3. PASSIVATE.")
    meta = {"part_number": "OT-9001", "material": "42CrMo4, Q&T 28-32 HRC, journals induction hardened 52-56 HRC"}
    found = run(sh, tmp_path, meta=meta)
    msgs = " | ".join(v.message for v in found if v.rule == "TBN-03")
    assert "units" in msgs and "edge-break" in msgs and "28-32 HRC" in msgs and "selective hardening" in msgs
    assert "TBN-04" in rules(found, "minor")


# ---------------------------------------------------------------- the round-1 failure modes, end to end

def test_round1_style_flange_fixture_fails_for_the_right_reasons():
    found = lint(str(FIX / "flange_round1.svg"), meta=FIX / "flange_round1.meta.json")
    got = rules(found)
    for r in ("CMP-04", "CON-07", "CMP-07", "INS-06", "TOL-01", "LAY-01", "TBN-03"):
        assert r in got, (r, [str(v) for v in found])
    ok, counts = verdict(found)
    assert not ok and counts["critical"] >= 2


def test_cli_exit_codes(tmp_path, capsys):
    p = tmp_path / "ok.svg"
    p.write_text(Sheet().plate().svg(), encoding="utf-8")
    assert cli_main([str(p)]) == 0
    capsys.readouterr()
    assert cli_main([str(FIX / "flange_round1.svg"), "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["pass"] is False and data["counts"]["critical"] >= 1
    assert cli_main([str(tmp_path / "missing.svg")]) == 2


# ---------------------------------------------------------------- round-2 calibration

def test_gdt_written_as_notes(tmp_path):
    sh = Sheet().plate()
    sh.text(20, 259, "4. DATUM A = 25 H7 BORE.")
    sh.text(20, 265, "5. FLANGE FACE RUNOUT TO BORE (AXIAL RUNOUT 0.02 TO DATUM A) (0.02/-0)")
    found = [v for v in run(sh, tmp_path) if v.rule == "TOL-08"]
    msgs = " | ".join(v.message for v in found)
    assert len(found) == 3 and all(v.severity.value == "major" for v in found), msgs
    assert "datum is defined in a note" in msgs and "plus/minus suffix" in msgs and "runout" in msgs


def test_datum_letter_must_be_a_boxed_symbol(tmp_path):
    meta = {"part_number": "OT-9001", "notes": ["Datum A = bore"], "tolerances": []}
    sh = Sheet().plate().text(320, 110, "A")  # a section or view letter
    assert "TOL-04" in rules(run(sh, tmp_path, meta=meta))
    sh.rect(318.5, 106.0, 324.5, 111.5, "thin")
    assert "TOL-04" not in rules(run(sh, tmp_path, meta=meta))


def test_chamfer_hypotenuse_and_diagonal_values(tmp_path):
    sh = Sheet().plate()
    sh.text(20, 259, "4. CHAMFER 2.121 X 45°")
    sh.text(310, 60, "4X Ø3.4 THRU EQ SP ON Ø45.26 PCD")
    sh.text(310, 80, "3X 40.687 X 26.434 POCKET")
    found = [v for v in run(sh, tmp_path) if v.rule == "CMP-04"]
    msgs = " | ".join(v.message for v in found)
    assert len(found) == 3, msgs
    assert "write 1.5 X 45°" in msgs and "32 x √2" in msgs and "40.687" in msgs
    clean = Sheet().plate().text(20, 259, "4. CHAMFER 1.5 X 45°").text(310, 60, "4X Ø3.4 THRU ON Ø44.25 PCD")
    assert "CMP-04" not in rules(run(clean, tmp_path))


def test_misleading_callout_wording(tmp_path):
    sh = Sheet().plate()
    sh.text(310, 50, "2X 12 WIDE STEP")
    sh.text(310, 60, "3.3 DEEP FROM Ø25 BORE WALL")
    sh.text(20, 259, "4. THREAD UNDERCUT AND GRINDING RELIEFS PER DIN 509 FORM F.")
    sh.text(20, 265, "5. F004 SLOT TRUE POSITION (COMPOUND AXIS) (0.25)")
    found = run(sh, tmp_path)
    got = sorted(v.rule for v in found if v.rule in ("CMP-06", "CON-08", "CMP-04"))
    assert got == ["CMP-04", "CMP-06", "CON-08", "CON-08"], [str(v) for v in found]


def _hub_geo(gap: bool) -> dict:
    lands = [(60, 3.0, -1.5), (120, 12.0, 7.0), (70, 38.0, 34.0)] if gap else         [(60, 4.0, -2.0), (120, 14.0, 7.0), (70, 40.0, 34.0)]
    feats = [{"kind": "turned_diameter", "axis": {"x": 0, "y": 0, "z": 1}, "params": {"diameter": d, "length": L},
              "location": {"x": 0, "y": 0, "z": z}} for d, L, z in lands]
    feats += [{"kind": "chamfer", "params": {"width": 1.0}, "location": {"x": 0, "y": 0, "z": z}}
              for z in (-3.5, 0.5, 13.5, 14.5, 53.5)]
    return {"is_rotational": True, "bbox": {"min": {"x": -60, "y": -60, "z": -4}, "max": {"x": 60, "y": 60, "z": 54}},
            "features": feats}


def test_turned_step_lengths_must_close_on_the_overall_length(tmp_path):
    bad = [v for v in run(Sheet().plate(), tmp_path, geometry=_hub_geo(True)) if v.rule == "CMP-01"]
    assert bad and "5 mm in 4 gap(s)" in bad[0].message and "between chamfers" in bad[0].message,         [v.message for v in bad]
    assert not [v for v in run(Sheet().plate(), tmp_path, geometry=_hub_geo(False)) if v.rule == "CMP-01"]


def test_iso_cutting_plane_with_thick_ends_and_arrows(tmp_path):
    sh = Sheet().plate(40, 100, 340, 140)
    sh.line(41, 128, 339, 128, "visible")
    for k in range(8):
        x = 60 + 10 * k
        sh.line(x, 128, x + 12, 140, "thin")
    sh.text(160, 150, "SECTION A-A")
    for y, d in ((92, 1), (148, -1)):  # stroke, shaft and arrow at each end of the plane
        sh.line(360, y, 360, y + 8 * d, "border").line(360, y, 367, y, "thin").arrow((367, y), (1, 0))
        sh.text(369, y + 1.5, "A")
    found = run(sh, tmp_path, geometry={"is_rotational": True, "features": []})
    assert not [v for v in found if v.rule == "CON-06" and "cutting-plane" in v.message], [str(v) for v in found]
    assert not [v for v in found if v.rule == "LAY-05" and v.where and v.where[0] > 360]


def test_surface_finish_case_insensitive(tmp_path):
    meta = {"part_number": "OT-9001", "notes": ["Groove surface finish Ra 0.8 for static face seal"]}
    assert "TOL-06" not in rules(run(Sheet().plate().text(320, 60, "RA 0.8"), tmp_path, meta=meta))


def test_clearance_hole_for_a_screw_is_not_a_thread_and_gdt_values_are_not_coordinates(tmp_path):
    meta = {"part_number": "OT-9001", "tolerances": [
        {"feature": "M5 counterbore bolt circle PCD", "nominal": 44.0, "plus": 0.1, "minus": 0.1, "critical": False}]}
    sh = Sheet().plate().text(310, 60, "6X Ø5.5 THRU EQ SP ON Ø44 ±0.1 PCD")
    sh.text(20, 259, "4. JOURNAL RUNOUT (TOTAL RUNOUT 0.003 A-B)")
    found = run(sh, tmp_path, meta=meta)
    assert not {"TOL-07", "CMP-04"} & rules(found), [str(v) for v in found]


def _frame(sh: Sheet, x: float, y: float, cells: list[str], datum: str | None = None) -> Sheet:
    """A feature control frame as the generator draws it: thin stroke compartments, the
    symbol as a stroke glyph, each value a separate text; optionally a datum box below."""
    from mfgr.drawing_lint.svgsheet import _text_width

    widths = [8.6] + [max(7.6, _text_width(c, 3.5, False) + 4.0) for c in cells]
    x0 = x
    sh.rect(x, y, x + sum(widths), y + 5.25, "thin")
    sh.line(x + 2, y + 4, x + 6, y + 1.2, "thin")  # the symbol glyph
    for w, c in zip(widths, [""] + cells):
        if c:
            sh.text(x0 + 2.0, y + 3.7, c)
        x0 += w
        sh.line(x0, y, x0, y + 5.25, "thin")
    if datum:
        sh.line(x + 3.8, y + 5.25, x + 3.8, y + 8.6, "thin")
        sh.rect(x, y + 10.85, x + 7.6, y + 16.1, "thin").text(x + 2.6, y + 14.6, datum)
    return sh


def test_stroke_drawn_frames_are_frames_not_coordinates(tmp_path):
    meta = {"part_number": "OT-9001", "notes": ["Datums A and B are the journals"], "tolerances": [
        {"feature": "Journal runout", "nominal": 0.0, "plus": 0.003, "minus": 0.0, "critical": True,
         "note": "total runout 0.003 A-B"},
        {"feature": "Device face flatness", "nominal": 0.0, "plus": 0.05, "minus": 0.0, "critical": True,
         "note": "flatness 0.05"}]}
    sh = Sheet().plate()
    _frame(sh, 310, 40, ["0.003", "A-B"], "A")
    _frame(sh, 310, 70, ["0.003", "A-B"], "B")
    _frame(sh, 310, 100, ["0.05"])
    found = run(sh, tmp_path, meta=meta)
    assert not {"CMP-04", "TOL-01", "TOL-04"} & rules(found), [str(v) for v in found]
    # the same values loose on the sheet are still coordinates and missing frames
    loose = Sheet().plate().text(310, 40, "0.003").text(330, 40, "A-B").text(310, 100, "0.05")
    found = run(loose, tmp_path, meta=meta)
    assert {"CMP-04", "TOL-01", "TOL-04"} <= rules(found), [str(v) for v in found]


def test_title_block_cells_are_not_dimensions(tmp_path):
    sh = Sheet().plate().text(322, 262, "RA 0.025 ON 12.345 FACE")  # in the title block's finish field
    assert "CMP-04" not in rules(run(sh, tmp_path))


def test_din_76_for_the_thread_undercut_is_right(tmp_path):
    sh = Sheet().plate().text(20, 259, "4. THREAD UNDERCUT PER DIN 76; GRINDING RELIEFS PER DIN 509 FORM F.")
    assert "CON-08" not in rules(run(sh, tmp_path))


def _poly_circle(sh: Sheet, cx: float, cy: float, r: float, cls: str = "visible", n: int = 72) -> Sheet:
    pts = [f"{cx + r * math.cos(2 * math.pi * k / n):.3f} {cy + r * math.sin(2 * math.pi * k / n):.3f}"
           for k in range(n + 1)]
    return sh.path("M " + " L ".join(pts), cls)


def test_end_view_with_polyline_circles_is_not_a_pictorial():
    sh = Sheet()
    for r in (60, 35, 12.5):
        _poly_circle(sh, 180, 120, r)
    sh.line(115, 120, 245, 120, "center").line(180, 55, 180, 185, "center")
    sm = read_svg(sh.svg())
    v = max(sm.views, key=lambda v: v.w)
    assert not v.pictorial and v.w == pytest.approx(120, abs=1)


def test_centre_mark_arm_next_to_a_hidden_circle_is_not_an_extension_line(tmp_path):
    sh = Sheet().plate(40, 40, 160, 160)
    sh.circle(100, 100, 36.6, "hidden")
    sh.circle(52.5, 100, 5.5)  # a bolt hole, its centre-mark arm ends 2.9 short of the hidden circle
    sh.line(55.3, 100, 61.0, 100, "thin").line(44, 100, 49.7, 100, "thin")
    sh.line(52.5, 91, 52.5, 109, "thin")
    assert "CMP-03" not in rules(run(sh, tmp_path))


def test_flanged_hub_axis_is_judged_along_the_axis(tmp_path):
    sh = Sheet().plate(60, 40, 120, 160)  # 60 long, 120 across the flange
    sh.line(55, 100, 125, 100, "center")
    geo = {"is_rotational": True, "features": []}
    assert not [v for v in run(sh, tmp_path, geometry=geo) if v.rule == "CON-03" and "axis" in v.message]
    short = Sheet().plate(60, 40, 120, 160).line(80, 100, 100, 100, "center")
    assert [v for v in run(short, tmp_path, geometry=geo) if v.rule == "CON-03" and "axis" in v.message]
    # long-dash short-dash pieces are one centreline; an end view (a crosshair) needs no axis line
    dashed = Sheet().plate(60, 40, 120, 160)
    for x in range(55, 125, 9):
        dashed.line(x, 100, x + 6, 100, "center")
    dashed.circle(250, 100, 60).line(185, 100, 315, 100, "center").line(250, 35, 250, 165, "center")
    assert not [v for v in run(dashed, tmp_path, geometry=geo) if v.rule == "CON-03" and "axis" in v.message]


def test_face_to_face_step_lengths_close_the_chain(tmp_path):
    def chain(vals):
        sh = Sheet().plate()
        for k, v in enumerate(vals):
            sh.text(310, 60 + 8 * k, v)
        return sh
    geo = _hub_geo(True)  # lands 3 / 12 / 38 between 1 mm chamfers, 58 overall
    assert not [v for v in run(chain(["4", "14", "40", "(58)"]), tmp_path, geometry=geo) if v.rule == "CMP-01"]
    assert not [v for v in run(chain(["4", "14", "58"]), tmp_path, geometry=geo) if v.rule == "CMP-01"]
    bad = [v for v in run(chain(["3", "12", "38", "58"]), tmp_path, geometry=geo) if v.rule == "CMP-01"]
    assert bad and "between chamfers" in bad[0].message


def test_shaft_keyseat_depth_given_across_the_shaft(tmp_path):
    meta = {"part_number": "OT-9001", "revision": "A", "tolerances": [
        {"feature": "Keyway depth (t1)", "nominal": 4.0, "plus": 0.2, "minus": 0.0, "critical": True},
    ]}
    sh = Sheet().plate().text(320, 60, "Ø25 h6").text(320, 80, "21 0/-0.2")
    assert "TOL-01" not in rules(run(sh, tmp_path, meta=meta))
    wrong = Sheet().plate().text(320, 60, "Ø25 h6").text(320, 80, "21 +0.2/0")  # not flipped
    assert "TOL-01" in rules(run(wrong, tmp_path, meta=meta), "critical")
    hub = {"part_number": "OT-9001", "revision": "A", "tolerances": [
        {"feature": "Hub keyway depth (t2)", "nominal": 3.3, "plus": 0.2, "minus": 0.0, "critical": True},
    ]}
    sh = Sheet().plate().text(320, 60, "Ø25 H7").text(320, 80, "28.3 +0.2/0")
    assert "TOL-01" not in rules(run(sh, tmp_path, meta=hub))


def test_general_surface_symbol_by_the_title_block_is_attached(tmp_path):
    meta = {"part_number": "OT-9001", "finish": "Ra 1.6", "notes": []}
    plain = Sheet().plate().text(230, 270, "Ra 1.6")
    assert "TOL-06" in rules(run(plain, tmp_path, meta=meta))
    general = Sheet().plate().text(230, 270, "√ Ra 1.6 (√) UOS")
    assert "TOL-06" not in rules(run(general, tmp_path, meta=meta))


def test_cross_section_broken_by_a_keyseat_is_an_end_view(tmp_path):
    geo = {"is_rotational": True, "features": []}
    sh = Sheet().plate(40, 90, 200, 110).line(35, 100, 205, 100, "center")  # the main view, with its axis
    # SECTION C-C: a Ø25 disc whose outline is cut by the keyseat, crosshair short of the outline
    sh.path("M 258.5 90.83 A 12.5 12.5 0 1 0 258.5 109.17", "visible")
    sh.line(258.5, 90.83, 258.5, 109.17)
    sh.line(244, 100, 256, 100, "thin").line(250, 94, 250, 106, "thin")  # a centre mark, drawn thin
    sh.line(237.5, 100, 237.5, 75, "thin").line(258.5, 92, 258.5, 75, "thin")  # the 21 dimension's extensions
    assert not [v for v in run(sh, tmp_path, geometry=geo) if v.rule == "CON-03" and "axis" in v.message]


def test_enlarged_detail_needs_no_axis(tmp_path):
    geo = {"is_rotational": True, "features": []}
    sh = Sheet().plate(40, 90, 200, 110).line(35, 100, 205, 100, "center")
    sh.rect(300, 60, 310, 110).rect(310, 80, 340, 95)  # DETAIL B: a groove at 10:1, no axis in it
    sh.text(300, 120, "DETAIL B  SCALE 10:1")
    assert not [v for v in run(sh, tmp_path, geometry=geo) if v.rule == "CON-03" and "axis" in v.message]
    sh2 = Sheet().plate(40, 90, 200, 110).line(35, 100, 205, 100, "center")
    sh2.rect(300, 60, 310, 110).rect(310, 80, 340, 95)
    assert [v for v in run(sh2, tmp_path, geometry=geo) if v.rule == "CON-03" and "axis" in v.message]


# ---------------------------------------------------------------- round 11: plan-driven GD&T and attribution

def _row(cid, desc, nom, plus=0.0, minus=0.0, fids=None, source="engineer"):
    return {"id": cid, "description": desc, "nominal": nom, "plus": plus, "minus": minus,
            "feature_ids": fids or [], "feature_id": (fids or [None])[0], "critical": False, "source": source}


def _basic(sh: Sheet, x: float, y: float, s: str) -> Sheet:
    from mfgr.drawing_lint.svgsheet import _text_width

    w = _text_width(s, 3.5, False)
    return sh.rect(x - 2.0, y - 3.7, x + w + 2.0, y + 1.55, "thin").text(x, y, s)


def _attr(tmp_path, rows, dims, balloons, extra_text=()):
    sh = Sheet().plate()
    for k, (label, ids) in enumerate(balloons):
        sh.balloon(label, ids, 320 + 14 * k, 120)
    for k, s in enumerate(extra_text):
        sh.text(310, 140 + 6 * k, s)
    drawing = {"dimensions": [{"characteristic_id": c, "text": t, "view": "top"} for c, t in dims]}
    found = run(sh, tmp_path, plan={"characteristics": rows}, drawing=drawing)
    return {(v.rule, v.severity.value, v.message.split(" ")[0]) for v in found if v.rule == "INS-07"}


def test_weld_throat_printed_as_a_dimension_is_critical(tmp_path):
    rows = [_row("C025", "Fillet weld throat a6 upright, a5 gussets 6", 6.0, 1.0, 0.0)]
    assert ("INS-07", "critical", "C025") in _attr(tmp_path, rows, [("C025", "6 +1/0")], [("8", ["C025"])])
    assert not _attr(tmp_path, rows, [("C025", "WELD a6 / a5 PER NOTE 4")], [("8", ["C025"])])
    # welded round 11 false positive: a bore finished '(after welding)' is not a weld size
    bore = [_row("C006", "F001 hole dia 20.00 [Pin bore dia (after welding) H8]", 20.0, 0.033, 0.0, ["F001"])]
    assert not _attr(tmp_path, bore, [("C006", "Ø20 H8 (+0.033/0) THRU")], [("6", ["C006"])])


def test_keyway_depth_from_the_far_side_states_the_requirement(tmp_path):
    # spindle round 11: t1 = 4 on a Ø25 shaft dimensioned as 21 to the far side (ASME practice)
    rows = [_row("C001", "F001 shaft dia 25.00", 25.0, 0.0, 0.013, ["F001"]),
            _row("C005", "F002 keyway depth [Keyway depth (t1)]", 4.0, 0.0, 0.2, ["F002"])]
    dims = [("C001", "Ø25 h6"), ("C005", "21 0/-0.2")]
    assert not _attr(tmp_path, rows, dims, [("1", ["C001"]), ("5", ["C005"])])
    assert ("INS-07", "critical", "C005") in _attr(tmp_path, rows, [("C001", "Ø25 h6"), ("C005", "19 0/-0.2")],
                                                   [("1", ["C001"]), ("5", ["C005"])])


def test_plate_thickness_on_a_slot_callout_is_critical(tmp_path):
    rows = [_row("C004", "Body size X 10.00 (between body faces)", 10.0, 0.15, 0.15),
            _row("C010", "F004..F005 2X slot width", 11.0, 0.15, 0.15, ["F004", "F005"])]
    dims = [("C004", "2X 11 X 11 SLOT ↧10 R5.5"), ("C010", "2X 11 X 11 SLOT ↧10 R5.5")]
    got = _attr(tmp_path, rows, dims, [("10-11", ["C004", "C010"])])
    assert ("INS-07", "critical", "C004") in got and not any(c == "C010" for _, _, c in got)


def test_fin_pitch_ballooned_off_its_pattern_is_critical(tmp_path):
    rows = [_row("C024", "Fin pitch 6", 6.0, 0.05, 0.05)]
    callout = "13X 80 X 4 SLOT ON 6 PITCH"
    assert ("INS-07", "critical", "C024") in _attr(tmp_path, rows, [("C024", "6 ±0.05")], [("5", ["C024"])],
                                                   [callout])
    assert not _attr(tmp_path, rows, [("C024", "13X 80 X 4 SLOT ON 6 ±0.05 PITCH")], [("5", ["C024"])],
                     ["13X 80 X 4 SLOT ON 6 ±0.05 PITCH"])


def test_gusset_leg_riding_on_the_part_width_is_critical(tmp_path):
    rows = [_row("C002", "Overall size Y 80.00", 80.0, 0.25, 0.25),
            _row("C018", "F008 gusset leg X 80", 80.0, 0.25, 0.25, ["F008"])]
    got = _attr(tmp_path, rows, [("C002", "80"), ("C018", "80")], [("3-4", ["C002", "C018"])])
    assert ("INS-07", "critical", "C018") in got and not any(c == "C002" for _, _, c in got)


def test_location_ballooned_on_a_size_callout_is_critical(tmp_path):
    # heatsink round 17: first-slot location Y 4 rode on '13X 80 X 4 SLOT' (4 is the slot width)
    rows = [_row("C027", "F010..F022 13X slot first of field position Y 4.00 from datum B", 4.0, 0.15, 0.15,
                 ["F010"])]
    callout = "13X 80 X 4 SLOT ↧32 R2 ON 6 ±0.05 PITCH 14X FIN 2 THK"
    assert ("INS-07", "critical", "C027") in _attr(tmp_path, rows, [("C027", callout)], [("12-17", ["C027"])])
    assert not _attr(tmp_path, rows, [("C027", "4")], [("27", ["C027"])])


def test_ballooned_value_must_be_in_the_annotation(tmp_path):
    rows = [_row("C003", "F001 hole dia 25.00 [Shaft bore dia H7]", 25.0, 0.021, 0.0, ["F001"])]
    assert ("INS-07", "critical", "C003") in _attr(tmp_path, rows, [("C003", "Ø30 H7 THRU")], [("3", ["C003"])])
    assert not _attr(tmp_path, rows, [("C003", "Ø25 H7 (+0.021/0) THRU")], [("3", ["C003"])])


def test_floating_datum_symbol_is_major(tmp_path):
    # pump hub round 11: the datum B triangle sits above the hub's corner, touching nothing
    float_ = Sheet().plate(60, 60, 200, 160)
    float_.arrow((114.6, 52.0), (1, 0), length=2.6, width=3.2).line(114.6, 52, 120, 52, "thin")
    float_.rect(120, 49, 127.6, 55, "thin").text(122, 53.5, "B")
    assert "TOL-09" in rules(run(float_, tmp_path), "major")
    on = Sheet().plate(60, 60, 200, 160)  # triangle base on the top outline
    on.arrow((130, 57.4), (0, -1), length=2.6, width=3.2).line(130, 57.4, 130, 50, "thin")
    on.rect(126.2, 44, 133.8, 50, "thin").text(128.3, 48.5, "B")
    assert "TOL-09" not in rules(run(on, tmp_path))
    # robot (sheet-lane 040e406): apex on the outline, base out in space on a thin line - inverted
    inv = Sheet().plate(60, 60, 200, 160)
    inv.arrow((130, 60), (0, 1), length=2.6, width=3.2).line(126, 57.4, 134, 57.4, "thin")
    inv.line(130, 57.4, 130, 50, "thin").rect(126.2, 44, 133.8, 50, "thin").text(128.3, 48.5, "B")
    hits = [v for v in run(inv, tmp_path) if v.rule == "TOL-09"]
    assert hits and "inverted" in hits[0].message


def test_basic_location_must_be_boxed(tmp_path):
    rows = [_row("C009", "F004..F009 6X through hole true position dia 0.5 | A | B on PCD 95 BASIC, "
                         "6X 60 deg BASIC (pattern centre BASIC from the DRF)", 0.0, 0.5, 0.0,
                 [f"F00{i}" for i in range(4, 10)], "default")]
    plain = Sheet().plate().text(310, 60, "6X Ø11 THRU").text(310, 66, "EQ SP ON Ø95 ±0.1 PCD")
    assert "TOL-10" in rules(run(plain, tmp_path, plan={"characteristics": rows}), "major")
    boxed = _basic(Sheet().plate().text(310, 60, "6X Ø11 THRU EQ SP ON"), 312, 70, "Ø95")
    assert "TOL-10" not in rules(run(boxed, tmp_path, plan={"characteristics": rows}))
    # a pitch given by two boxed ordinates (heatsink 68 / 12 for the 56 pitch)
    pitch = [_row("C006", "F001..F004 4X through hole true position dia 0.5 | A | B | C on 2X 56 Y pitch BASIC",
                  0.0, 0.5, 0.0, ["F001"], "default")]
    ords = _basic(_basic(Sheet().plate(), 310, 60, "68"), 310, 120, "12")
    assert "TOL-10" not in rules(run(ords, tmp_path, plan={"characteristics": pitch}))
    # a position row on draft datums printed as a review note (no frame) puts no BASIC on the sheet
    draft = [{"letter": "A", "source": "draft"}, {"letter": "B", "source": "draft"}]
    note = {"dimensions": [{"characteristic_id": "C009", "view": "notes",
                            "text": "6X HOLE POSITION: LOCATION TOLERANCE AND DATUMS ARE A DRAFT, ENGINEER TO CONFIRM"}]}
    assert "TOL-10" not in rules(run(plain, tmp_path, plan={"characteristics": rows, "datums": draft}, drawing=note))
    framed = {"dimensions": [{"characteristic_id": "C009", "view": "top", "text": "6X Ø11 THRU │ ⌖ │ Ø0.5 │ A │ B │"}]}
    assert "TOL-10" in rules(run(plain, tmp_path, plan={"characteristics": rows, "datums": draft}, drawing=framed))


def test_location_both_basic_and_toleranced_is_major(tmp_path):
    fids = [f"F00{i}" for i in range(4, 10)]
    rows = [_row("C009", "F004..F009 6X through hole true position dia 0.5 | A | B on PCD 95 BASIC", 0.0, 0.5,
                 0.0, fids, "default"),
            _row("C024", "F004..F009 6X through hole PCD 95.00 [Bolt circle PCD]", 95.0, 0.1, 0.1, fids)]
    assert "TOL-11" in rules(run(Sheet().plate(), tmp_path, plan={"characteristics": rows}), "major")
    assert "TOL-11" not in rules(run(Sheet().plate(), tmp_path, plan={"characteristics": rows[:1]}))


def test_clocking_angle_of_a_positioned_pcd_pattern_must_be_basic(tmp_path):
    # pump hub round 16: 2X M10 ON [Ø95] PCD with a position frame, clocked by a plain 30°
    dims = {"dimensions": [{"characteristic_id": "C006", "view": "top",
                            "text": "2X M10X1.5-6H THRU ON │ Ø95 │ PCD │ ⌖ │ Ø0.5 │ A │ B │"}]}
    plain = Sheet().plate().text(150, 120, "30°")
    assert "TOL-14" in rules(run(plain, tmp_path, drawing=dims), "major")
    boxed = _basic(Sheet().plate(), 150, 120, "30°")
    assert "TOL-14" not in rules(run(boxed, tmp_path, drawing=dims))
    assert "TOL-14" not in rules(run(plain, tmp_path, drawing={"dimensions": []}))


def test_size_or_location_given_by_note_is_major(tmp_path):
    # welded round 14: notes 6-10 carried pitches and gusset legs in model-axis words
    sh = Sheet().plate()
    sh.text(20, 235, "NOTES:", bold=True).text(20, 241, "1. WELD PER ISO 5817 CLASS C.")
    sh.text(20, 247, "2. 2X THROUGH HOLE PITCH Y 26").text(20, 253, "3. 2X GUSSET THICKNESS 8")
    found = [v for v in run(sh, tmp_path) if v.rule == "INS-08"]
    assert len(found) == 2 and all(v.severity.value == "major" for v in found)
    # robot round 16: the review note's callout lost its size
    lost = Sheet().plate()
    lost.text(20, 235, "NOTES:", bold=True).text(20, 241, "1. WELD PER ISO 5817 CLASS C.")
    lost.text(20, 247, "2. 2X X POCKET: OUTLINE TOLERANCE TO THE MODEL AND DATUMS ARE A DRAFT, ENGINEER TO CONFIRM")
    assert "INS-08" in rules(run(lost, tmp_path), "major")
    ok = Sheet().plate()
    ok.text(20, 235, "NOTES:", bold=True).text(20, 241, "1. WELD PER ISO 5817 CLASS C.")
    ok.text(20, 247, "2. MACHINE PIN BORE AFTER WELDING AND STRESS RELIEF.")
    assert "INS-08" not in rules(run(ok, tmp_path))


def test_common_datum_cited_as_two_datums_is_major(tmp_path):
    # spindle round 13: journals A and B make A-B, but the keyseat frame cites | A | B | C |
    dims = [{"characteristic_id": "C017", "view": "front",
             "text": "Ø30 j5 (+0.005/-0.004) │ ⌰ │ 0.003 │ A-B │   │ A │"},
            {"characteristic_id": "C007", "view": "front",
             "text": "KEYSEAT 8 JS9 (±0.018) WIDE X 32 LONG │ ⌖ │ 0.8 │ A │ B │ C │"}]
    assert "TOL-13" in rules(run(Sheet().plate(), tmp_path, drawing={"dimensions": dims}), "major")
    dims[1]["text"] = "KEYSEAT 8 JS9 (±0.018) WIDE X 32 LONG │ ⌖ │ 0.8 │ A-B │ C │"
    assert "TOL-13" not in rules(run(Sheet().plate(), tmp_path, drawing={"dimensions": dims}))


def test_frame_on_a_draft_datum_is_major(tmp_path):
    rows = [_row("C007", "F002 slot true position 0.8 | A | B", 0.0, 0.8, 0.0, ["F002"], "default")]
    dims = [{"characteristic_id": "C007", "text": "KEYSEAT 8 JS9 │ ⌖ │ 0.8 │ A │ B │", "view": "front"}]
    draft = [{"letter": "A", "kind": "axis", "source": "draft", "note": "turning axis (largest turned diameter)"},
             {"letter": "B", "kind": "plane", "source": "draft", "note": "end face"}]
    found = run(Sheet().plate(), tmp_path, plan={"characteristics": rows, "datums": draft},
                drawing={"dimensions": dims})
    hits = [v for v in found if v.rule == "TOL-12"]
    assert len(hits) == 1 and "A, B" in hits[0].message  # one finding per sheet, every draft letter named
    # pump hub round 12: '│ A │' identifies the bore as datum A, and the engineer's runout row cites A
    eng = [_row("C003", "F001 hole dia 25.00 [Shaft bore dia H7]", 25.0, 0.021, 0.0, ["F001"]),
           _row("C025", "Flange face runout to bore axial runout 0.02 to datum A", 0.0, 0.02, 0.0)]
    dims2 = [{"characteristic_id": "C003", "text": "Ø25 H7 (+0.021/0) THRU   │ A │", "view": "right"},
             {"characteristic_id": "C025", "text": "│ ↗ │ 0.02 │ A │", "view": "front"}]
    found = run(Sheet().plate(), tmp_path, plan={"characteristics": eng, "datums": draft},
                drawing={"dimensions": dims2})
    assert "TOL-12" not in rules(found)
    ident = [{"characteristic_id": "C003", "text": "Ø25 H7 (+0.021/0) THRU   │ A │", "view": "right"}]
    found = run(Sheet().plate(), tmp_path, plan={"characteristics": eng[:1], "datums": draft},
                drawing={"dimensions": ident})
    assert "TOL-12" not in rules(found)  # a datum feature symbol cites nothing
    confirmed = [dict(d, source="engineer") for d in draft]
    found = run(Sheet().plate(), tmp_path, plan={"characteristics": rows, "datums": confirmed},
                drawing={"dimensions": dims})
    assert "TOL-12" not in rules(found)


def test_datum_cited_by_a_ballooned_row_must_be_identified(tmp_path):
    # heatsink round 19: C027 'position Y 4 from datum B' ballooned on an ordinate, no datum B on the sheet
    rows = [_row("C027", "F010..F022 13X slot first of field position Y 4.00 from datum B", 4.0, 0.1, 0.1,
                 ["F010"], "general")]
    dims = [{"characteristic_id": "C027", "text": "4", "view": "top", "balloon": 9}]
    found = run(Sheet().plate(), tmp_path, plan={"characteristics": rows}, drawing={"dimensions": dims})
    hits = [v for v in found if v.rule == "TOL-15"]
    assert len(hits) == 1 and hits[0].severity.value == "major" and "B (balloon 9)" in hits[0].message
    marked = Sheet().plate()
    marked.arrow((100, 37.4), (0, -1), length=2.6, width=3.2).line(100, 37.4, 100, 32, "thin")
    marked.rect(96.2, 26, 103.8, 32, "thin").text(98.3, 30.5, "B")
    found = run(marked, tmp_path, plan={"characteristics": rows}, drawing={"dimensions": dims})
    assert "TOL-15" not in rules(found)
    unballooned = [dict(dims[0], balloon=None)]
    found = run(Sheet().plate(), tmp_path, plan={"characteristics": rows}, drawing={"dimensions": unballooned})
    assert "TOL-15" not in rules(found)


def _iso_box(sh: Sheet, cx: float, cy: float, a: float) -> Sheet:
    """An isometric block: top rhombus, three verticals and the two lower edges."""
    c30, s30 = a * math.cos(math.radians(30)), a * math.sin(math.radians(30))
    top = [(cx, cy - a), (cx + c30, cy - a + s30), (cx, cy - a + 2 * s30), (cx - c30, cy - a + s30)]
    for k in range(4):
        sh.line(*top[k], *top[(k + 1) % 4])
    for x, y in top[1:]:
        sh.line(x, y, x, y + 1.2 * a)
    sh.line(top[3][0], top[3][1] + 1.2 * a, top[2][0], top[2][1] + 1.2 * a)
    sh.line(top[2][0], top[2][1] + 1.2 * a, top[1][0], top[1][1] + 1.2 * a)
    return sh


@pytest.mark.parametrize("label,small", [("SCALE 1:5", True), ("SCALE 1:2", False)])
def test_thumbnail_pictorial_in_free_space_is_minor(tmp_path, label, small):
    # heatsink round 19: a 1:5 isometric alone in the empty upper right of a 1:2 sheet
    sh = _iso_box(Sheet(scale="1:2").plate(40, 40, 200, 160), 330, 90, 10 if small else 25)
    sh.text(310, 108 if small else 128, f"ISOMETRIC VIEW  {label}")
    sm = read_svg(sh.svg())
    assert any(v.pictorial for v in sm.views)
    found = run(sh, tmp_path)
    assert ("LAY-11" in rules(found, "minor")) is small


def test_dimension_with_no_characteristic_is_major(tmp_path):
    # robot round 22: pocket ordinates 94.25 / 113.5 and a 45 deg clocking angle printed, never inspected
    rows = [_row("C001", "Overall size X 218.00", 218.0, 0.4, 0.4)]
    dims = [{"characteristic_id": "C001", "text": "218", "view": "top", "balloon": 7},
            {"characteristic_id": None, "text": "94.25", "view": "top", "balloon": None},
            {"characteristic_id": None, "text": "113.5", "view": "top", "balloon": None},
            {"characteristic_id": None, "text": "(82.6)", "view": "top", "balloon": None},
            {"characteristic_id": None, "text": "0", "view": "top", "balloon": None},
            {"characteristic_id": None, "text": "│ B │", "view": "top", "balloon": None}]
    sh = Sheet().plate().text(320, 80, "45°")
    hits = [v for v in run(sh, tmp_path, plan={"characteristics": rows}, drawing={"dimensions": dims})
            if v.rule == "INS-09"]
    assert len(hits) == 1 and hits[0].severity.value == "major"
    assert all(s in hits[0].message for s in ("94.25", "113.5", "45°"))
    assert "82.6" not in hits[0].message
    clean = [dims[0], dims[3], dims[4], dims[5]]
    boxed = _basic(Sheet().plate(), 320, 80, "45°")
    found = run(boxed, tmp_path, plan={"characteristics": rows}, drawing={"dimensions": clean})
    assert "INS-09" not in rules(found)
    # pump hub: the boxed BASIC 40 under the M8 position frame is listed in the record as a bare '40'
    basic = [dims[0], {"characteristic_id": None, "text": "40", "view": "front", "balloon": None}]
    found = run(_basic(Sheet().plate(), 320, 80, "40"), tmp_path, plan={"characteristics": rows},
                drawing={"dimensions": basic})
    assert "INS-09" not in rules(found)


def test_one_plain_dimension_for_two_features_is_critical(tmp_path):
    # spindle: balloon 8-9 put both Ø38 collar lengths on the left collar's '8'; the right '8' had none
    rows = [_row("C026", "F011 length 8", 8.0, 0.15, 0.15, ["F011"]),
            _row("C028", "F012 length 8", 8.0, 0.15, 0.15, ["F012"])]
    dims = [{"characteristic_id": "C026", "text": "8", "view": "front", "balloon": 8},
            {"characteristic_id": "C028", "text": "8", "view": "front", "balloon": 9}]

    def go(rws, ds):
        sh = Sheet().plate().balloon(f"8-{7 + len(rws)}", [r["id"] for r in rws], 320, 120)
        return [v for v in run(sh, tmp_path, plan={"characteristics": rws}, drawing={"dimensions": ds})
                if v.rule == "INS-10"]

    hits = go(rows, dims)
    assert len(hits) == 1 and hits[0].severity.value == "critical" and "F011" in hits[0].message
    # robot: one Y 36 ordinate locates both bores - a shared location is not a shared size
    pos = [_row("C005", "F001 through hole position Y 36.00 from the front face", 36.0, 0.25, 0.25, ["F001"]),
           _row("C013", "F006 counterbore position Y 36.00 from the front face", 36.0, 0.25, 0.25, ["F006"])]
    assert not go(pos, [{"characteristic_id": "C005", "text": "36", "view": "top", "balloon": 8},
                        {"characteristic_id": "C013", "text": "36", "view": "top", "balloon": 9}])
    assert not go(rows, [dict(d, text="2X 8") for d in dims])
    # welded: a both-sides fillet symbol states two welds; four welds on it are still two too many
    weld = [_row(f"C0{k}", f"F0{k} fillet weld throat 5", 5.0, 1.0, 0.0, [f"F0{k}"]) for k in (34, 35, 36, 37)]
    sym = "5 +1/0 ◣ 38 FILLET WELD SYMBOL, BOTH SIDES"
    wd = [{"characteristic_id": r["id"], "text": sym, "view": "front", "balloon": 8 + k} for k, r in enumerate(weld)]
    assert not go(weld[:2], wd[:2])
    assert go(weld, wd)
    one_side = [dict(d, text="5 +1/0 ◣ 38 FILLET WELD SYMBOL, ARROW SIDE") for d in wd[:2]]
    assert go(weld[:2], one_side)  # two joints on a one-sided symbol with no 2X


SAMPLES = Path(__file__).parent.parent / "docs" / "samples"


@pytest.mark.parametrize("svg", sorted(SAMPLES.glob("drawing_hero_*.svg")), ids=lambda p: p.stem)
def test_lint_text_matches_lint_on_published_samples(svg):
    summary = svg.with_suffix(".summary.json")
    plan = summary if summary.exists() else None
    key = lambda found: [(v.rule, v.severity.value, v.message) for v in found]  # noqa: E731
    from_file = lint(str(svg), plan=plan)
    from_text = lint_text(svg.read_text(encoding="utf-8"), plan=plan)
    assert key(from_text) == key(from_file)
    assert score(from_text) == score(from_file)


def test_score_weights_and_pass_bound(tmp_path):
    from mfgr.drawing_lint import MAX_MINOR, Severity, Violation
    found = [Violation("X", Severity.critical, "c"), Violation("Y", Severity.major, "m"),
             Violation("Z", Severity.minor, "n"), Violation("Z", Severity.minor, "n")]
    assert score(found) == 1102 and score([]) == 0
    ok, _ = verdict(found[2:])
    assert ok and score(found[2:]) <= MAX_MINOR
    with pytest.raises(ValueError):
        lint_text(str(tmp_path / "sheet.svg"))
