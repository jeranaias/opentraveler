"""G001: the print requirements drive the plan, and the drawing reads its limits from the
plan. A draft fails when a limit on the sheet differs from the limit of the plan
characteristic that carries the requirement. The sheet is read with the drawing
checker's requirement rule (TOL-01), fed the plan's own requirement rows."""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("build123d")

from build123d import export_step  # noqa: E402

from mfgr.drawing_lint import lint  # noqa: E402
from mfgr.model import InspectionPlan  # noqa: E402
from mfgr.pipeline import part_from_meta  # noqa: E402

HERO = Path(__file__).resolve().parents[1] / "examples" / "hero"
PARTS = ["pump_hub", "spindle_shaft", "heatsink_block"]  # the checker's ship candidates


def plan_limits(plan: InspectionPlan) -> list[dict]:
    """The plan rows that carry a print requirement, as requirement entries (the shape
    the checker's TOL-01 rule reads): what the sheet must show, limit for limit."""
    out = []
    for c in plan.characteristics:
        if not c.requirement or c.kind == "thread" or c.nominal <= 0 or c.unit != "mm":
            continue
        if c.kind in ("profile", "position") and c.nominal == 0:
            continue  # a geometric tolerance is a frame, not a limit
        out.append({"feature": c.requirement, "nominal": c.nominal, "plus": c.plus, "minus": c.minus,
                    "critical": True})
    return out


def tol01(found) -> list:
    return [v for v in found if v.rule == "TOL-01"]


def _draft(name: str, tmp: Path):
    from mfgr.drawing import draft_drawing
    from mfgr.geometry import analyze
    from mfgr.inspection import draft_plan
    from mfgr.routing import draft_routing
    from mfgr.routing.shop import demo_shop

    sys.path.insert(0, str(HERO))
    try:
        shape = importlib.import_module(name).build()
    finally:
        sys.path.remove(str(HERO))
    step = tmp / f"{name}.step"
    export_step(shape, str(step))
    meta = json.loads((HERO / f"{name}.meta.json").read_text(encoding="utf-8"))
    part = part_from_meta(meta, str(step))
    geo = analyze(str(step), str(tmp))
    plan = draft_plan(part, geo, draft_routing(part, geo, demo_shop()))
    dwg = draft_drawing(part, str(step), geo, plan, str(tmp), notes=meta.get("notes"))
    return geo, plan, dwg


@pytest.mark.timeout(900)  # same heavy hero parts as the true-position test below
@pytest.mark.parametrize("name", PARTS)
def test_sheet_limits_equal_plan_limits(tmp_path, name):
    geo, plan, dwg = _draft(name, tmp_path)
    rows = plan_limits(plan)
    assert rows, "the part's print requirements reach the plan"
    found = tol01(lint(dwg.svg_path, meta={"tolerances": rows}, drawing=dwg, geometry=geo))
    assert not found, [v.message for v in found]
    # the check can fail: a plan limit the sheet does not show is caught
    bad = [dict(rows[0], plus=round(rows[0]["plus"] + 0.017, 4))]
    assert tol01(lint(dwg.svg_path, meta={"tolerances": bad}, drawing=dwg, geometry=geo))


@pytest.mark.timeout(900)  # the heavy hero parts (spindle_shaft ~440 s on a loaded runner)
@pytest.mark.parametrize("name", PARTS)
def test_plan_true_positions_are_frames(tmp_path, name):
    """A true-position row of the plan is a feature control frame with its zone and
    datums on the feature's callout, never a note with a plus/minus suffix; and the
    plan never prints a frame on a draft datum (these parts have no complete print DRF,
    so their locations are plus/minus dimensions)."""
    geo, plan, dwg = _draft(name, tmp_path)
    src = {d.letter: d.source for d in plan.datums}
    pos = [c for c in plan.characteristics if c.kind == "position" and c.nominal == 0 and c.datum_refs]
    assert all(src.get(L) != "draft" for c in pos for L in c.datum_refs)
    assert any(c.kind == "position" and c.nominal > 0 for c in plan.characteristics)
    by_id = {d.characteristic_id: d for d in dwg.dimensions}
    from mfgr.drawing.gdt import _flagged

    for c in pos:
        d = by_id[c.id]
        if _flagged(c):
            # a frame the plan flags (basics that are model values with no clocking datum) is
            # a flagged review note, never a final frame
            assert d.view == "notes" and "⌖" not in d.text and "│" not in d.text, (c.description, d.text)
            assert any(c.id in r for r in dwg.confidence.reasons)
            continue
        zone = ("Ø" if c.zone == "diameter" else "") + f"{c.plus + c.minus:g}"
        assert d.view != "notes" and "⌖" in d.text and zone in d.text, (c.description, d.text)
        assert all(f"│ {L} │" in d.text or d.text.rstrip().endswith(f"│ {L} │") for L in c.datum_refs), d.text
    assert not any(d.view == "notes" and "/-0)" in d.text for d in dwg.dimensions)


def _plan_only(name: str, tmp: Path):
    from mfgr.geometry import analyze
    from mfgr.inspection import draft_plan
    from mfgr.routing import draft_routing
    from mfgr.routing.shop import demo_shop

    sys.path.insert(0, str(HERO))
    try:
        shape = importlib.import_module(name).build()
    finally:
        sys.path.remove(str(HERO))
    tmp.mkdir(parents=True, exist_ok=True)
    step = tmp / f"{name}.step"
    export_step(shape, str(step))
    meta = json.loads((HERO / f"{name}.meta.json").read_text(encoding="utf-8"))
    part = part_from_meta(meta, str(step))
    geo = analyze(str(step), str(tmp))
    return part, geo, draft_plan(part, geo, draft_routing(part, geo, demo_shop()))


def test_print_datums_define_the_drf(tmp_path):
    """S1: the print's datums keep their letters; draft datums never take them."""
    _, geo, plan = _plan_only("pump_hub", tmp_path / "p")
    feats = {f.id: f for f in geo.features}
    a = next(d for d in plan.datums if d.letter == "A")
    assert a.source == "engineer" and feats[a.feature_id].params.get("diameter") == pytest.approx(25.0)
    _, geo, plan = _plan_only("spindle_shaft", tmp_path / "s")
    feats = {f.id: f for f in geo.features}
    d = {x.letter: x for x in plan.datums}
    assert d["A"].source == d["B"].source == "engineer"
    assert all(feats[d[L].feature_id].params.get("diameter") == pytest.approx(30.0) for L in "AB")
    assert d["A"].feature_id != d["B"].feature_id
    assert all(x.feature_id for x in plan.datums)  # no envelope-edge datum without a feature


@pytest.mark.parametrize("name", PARTS + ["robot_elbow_bracket", "welded_bracket", "sheet_enclosure"])
def test_basic_locations_have_an_origin_and_print_rows_win(tmp_path, name):
    """S1: every basic location has an origin in the datums its frame cites, and no
    frame cites a draft datum. S2: a location the print tolerances carries no second
    (drafted) row: no frame and no plus/minus location of the same features at its value."""
    from mfgr.inspection.plan import _DRF, _drf_fixes

    _, geo, plan = _plan_only(name, tmp_path)
    src = {d.letter: d.source for d in plan.datums}
    a = next((d for d in plan.datums if d.letter == "A"), None)
    # a draft primary is the draft's own (a face; the axis of a turned part), never a
    # secondary bore re-lettered after an assumed primary was dropped
    assert a is None or a.source != "draft" or geo.is_rotational or a.kind == "plane", a
    drf = _DRF(datums=plan.datums, origin=(0.0, 0.0, 0.0), letters=[d.letter for d in plan.datums],
               feature_of={}, reasons=[])
    for c in plan.characteristics:
        if c.kind == "position" and c.datum_refs:
            assert all(src.get(L) != "draft" for L in c.datum_refs), c.description
            assert all(_drf_fixes(drf, c.datum_refs, b) for b in c.basic), c.description
    reqs = [c for c in plan.characteristics if c.requirement and c.kind == "position" and c.nominal > 0]
    for r in reqs:
        for c in plan.characteristics:
            if c is r or c.requirement or not set(c.feature_ids) & set(r.feature_ids):
                continue
            assert not (c.kind == "position" and c.nominal == 0 and c.datum_refs), (r.description, c.description)
            assert not (c.kind == "position" and abs(c.nominal - r.nominal) < 0.01), (r.description, c.description)


def test_coaxial_axes_give_no_axial_origin():
    from mfgr.inspection.plan import _DRF, _drf_fixes
    from mfgr.model import BasicLocation, Datum, Vec3

    ax = [Datum(letter=L, kind="axis", origin=Vec3(x=0, y=0, z=z), direction=Vec3(x=0, y=0, z=1), source="engineer")
          for L, z in (("A", 20.0), ("B", 200.0))]
    face = Datum(letter="C", kind="plane", origin=Vec3(x=0, y=0, z=0), direction=Vec3(x=0, y=0, z=-1),
                 source="engineer")
    drf = _DRF(datums=ax + [face], origin=(0.0, 0.0, 0.0), letters=["A", "B", "C"], feature_of={}, reasons=[])
    keyseat = BasicLocation(feature_id="F002", x=0.0, y=0.0, z=288.0)
    assert not _drf_fixes(drf, ["A", "B"], keyseat)
    assert _drf_fixes(drf, ["A", "B", "C"], keyseat)


def test_floor_thickness_is_taken_from_the_web(tmp_path):
    """The robot's pockets are 10 deep in a 16 web (the hubs make the part 28 tall): the
    print's floor thickness 6 lands on a pocket, not as an unlocated row."""
    _, geo, plan = _plan_only("robot_elbow_bracket", tmp_path)
    rows = [c for c in plan.characteristics if c.requirement == "Pocket floor thickness"]
    pockets = {f.id for f in geo.features if f.kind.value == "pocket"}
    # every pocket: the requirement means them all, each backed by the web's bottom face
    assert {i for c in rows for i in c.feature_ids} == pockets and len(pockets) == 5
    assert all(c.nominal == 6.0 and c.confidence.ready for c in rows)


def test_pocket_sits_at_its_outline_centre(tmp_path):
    """The gearbox cavity (224 x 134, centred) is located at its outline's centre, not
    at its floor's centroid (pulled off by the bearing bosses: the old 138.076)."""
    _, geo, plan = _plan_only("gearbox_housing", tmp_path)
    (cav,) = [f for f in geo.features if f.kind.value == "pocket" and f.params.get("length") == 224.0]
    assert (cav.location.x, cav.location.y) == (pytest.approx(0.0, abs=1e-3), pytest.approx(0.0, abs=1e-3))
    assert not any(cav.id in c.feature_ids and c.kind == "position" and abs(c.nominal - 138.08) < 0.01
                   for c in plan.characteristics)
    # the M6 cap screws round the two bearing bores are two bolt circles on the bore axes,
    # not ten holes each placed at model values (61.67, 162.76, ...): with the print's
    # frame (A face, B and C the bearing bores) each is a true position on a basic PCD
    pcd = sorted([c.nominal for c in plan.characteristics if "bolt circle PCD" in c.description
                  and " axis" in c.description]
                 + [c.pattern["pcd"] for c in plan.characteristics if c.kind == "position" and c.datum_refs
                    and c.pattern and c.pattern.get("pcd")])
    assert 66.0 in pcd and 86.0 in pcd
    assert not any(c.kind == "position" and abs(c.nominal * 100 - round(c.nominal * 100)) < 1e-6
                   and abs(c.nominal * 2 - round(c.nominal * 2)) > 1e-6 for c in plan.characteristics),         [c.description for c in plan.characteristics if c.kind == "position" and c.nominal * 2 % 1]


def test_meta_datums_complete_the_drf(tmp_path):
    """Our own hero metas name the whole frame: the spindle's C is the front end face
    (the keyseat's 288 is from it), the pump hub's B the flange face on the spigot side.
    A print-only DRF is final: the keyseat prints as a frame on A-B | C, the two journals
    being one common datum axis (checker TOL-13), never a primary A and a secondary B."""
    _, geo, plan = _plan_only("spindle_shaft", tmp_path / "s")
    d = {x.letter: x for x in plan.datums}
    assert sorted(d) == ["A", "B", "C"] and all(x.source == "engineer" for x in d.values())
    assert d["C"].kind == "plane" and d["C"].origin.z == pytest.approx(0.0, abs=1e-3)
    (key,) = [c for c in plan.characteristics if c.kind == "position" and c.datum_refs and "slot" in c.description]
    assert key.datum_refs == ["A-B", "C"] and [b.z for b in key.basic] == [288.0]
    assert not any(c.datum_refs[:2] == ["A", "B"] for c in plan.characteristics)
    assert not any("chosen by the draft" in r for r in key.confidence.reasons)
    _, geo, plan = _plan_only("pump_hub", tmp_path / "p")
    d = {x.letter: x for x in plan.datums}
    assert sorted(d) == ["A", "B", "C"] and d["B"].kind == "plane"
    # C: the keyway's centre plane clocks the frame (rotation about A)
    key = next(f for f in geo.features if f.id == d["C"].feature_id)
    assert key.params.get("keyway") and d["C"].kind == "plane" and d["C"].clocking
    assert abs(d["C"].direction.x) == pytest.approx(1.0)
    assert d["B"].origin.z == pytest.approx(0.0, abs=1e-3) and d["B"].direction.z == pytest.approx(-1.0)
    # B is the flange's large annular face on the spigot side, 4 above the spigot end
    # face (the envelope's low end), never that small end face
    flange = next(f for f in geo.features if f.id == d["B"].feature_id)
    assert flange.kind.value == "turned_diameter" and flange.params["diameter"] == pytest.approx(120.0)
    assert d["B"].origin.z - geo.bbox.min.z == pytest.approx(4.0, abs=1e-3)
    end = min((f for f in geo.features if f.kind.value == "planar_face"), key=lambda f: f.location.z)
    assert end.id != d["B"].feature_id and end.location.z == pytest.approx(geo.bbox.min.z, abs=1e-3)
    # the M8 set screw is 40 BASIC from B (z = 40 on the model), not 44 from the spigot end
    # (found by its tap drill: it moved to -Y with the keyway, and its basic sits where
    # the model places the hole, not at a fixed radius)
    tap = next(f for f in geo.features if f.params.get("tap_drill_for_M") == 8.0)
    m8 = next(c for c in plan.characteristics if c.kind == "position" and c.datum_refs == ["A", "B", "C"]
              and tap.id in (c.feature_ids or [c.feature_id]))
    assert [b.z for b in m8.basic] == [40.0]
    # the 2X M10 jacking pair: on PCD 95 round A, clocked 30 deg BASIC from the keyway datum C
    m10 = [f.id for f in geo.features if f.params.get("tap_drill_for_M") == 10.0]
    (jk,) = [c for c in plan.characteristics if c.kind == "position" and set(m10) <= set(c.feature_ids)]
    assert jk.datum_refs == ["A", "B", "C"] and jk.confidence.ready, jk.confidence.reasons
    assert jk.pattern["pcd"] == 95.0 and jk.pattern["start_angle_deg"] == 30.0 and jk.pattern["pitch_angle_deg"] == 180.0
    assert "30 deg BASIC" in jk.description and [(b.x, b.y) for b in jk.basic] == [(0.0, 0.0)]


def test_weld_legs_from_the_meta_make_ready_rows(tmp_path):
    """The welded clevis's meta gives the leg sizes its beads are modelled at: every
    joint row carries its leg requirement and is ready (fillet weld gauge)."""
    _, geo, plan = _plan_only("welded_bracket", tmp_path)
    rows = [c for c in plan.characteristics if c.kind == "weld"]
    # one row per joint (both beads of a both-sides weld): 12 beads, 6 joints
    assert len(rows) == 6 and all(c.confidence.ready and c.requirement for c in rows)
    assert all(len(c.feature_ids) == 2 for c in rows)
    assert sorted(c.nominal for c in rows) == [5.0] * 4 + [6.0] * 2
    assert not any(c.requirement and "weld" in c.requirement.lower() and not c.feature_ids
                   for c in plan.characteristics)


ALL_HEROES = PARTS + ["robot_elbow_bracket", "welded_bracket", "sheet_enclosure", "quad_motor_mount",
                      "gearbox_housing"]


@pytest.mark.parametrize("name", ALL_HEROES)
def test_reviewer_labels_are_engineer_grade(tmp_path, name):
    """What a reviewer reads: no feature ids (they live in feature_ids), no model-axis
    words, a value on every row, and a geometric tolerance as its zone, never +/-."""
    import re

    _, geo, plan = _plan_only(name, tmp_path)
    for c in plan.characteristics:
        lab = c.label or ""
        assert lab, c.description
        assert not re.search(r"\bF\d{3}\b", lab), lab
        assert "first of field" not in lab and "min face" not in lab, lab
        assert "min face" not in c.description, c.description  # the drafting text names real faces too
        assert not re.search(r"\b(?:pitch|position) [XYZ]\b", lab), lab
        assert re.search(r"\d", lab), lab
        assert not re.search(r"\b(\w{3,}) \1\b", lab, re.I), lab
        if c.kind in ("profile", "position") and c.nominal == 0:
            assert c.minus == 0 and "+" not in lab and "±" not in lab, lab


def test_heatsink_locations_from_the_body_datum_face(tmp_path):
    """Lugs stand out of the heatsink body: locations start at the body face (datum C,
    x -40) the drawing's ordinates start at, not the lug tip; the lug holes beyond that
    face are located from it too (never from the lug tip as a model min face)."""
    _, geo, plan = _plan_only("heatsink_block", tmp_path)
    pocket = next(c for c in plan.characteristics if c.kind == "position" and "pocket position X" in c.description)
    assert pocket.nominal == 40.0 and "from datum C" in pocket.description, pocket.description
    assert "from datum C" in (pocket.label or "") and "min face" not in (pocket.label or "")
    lug = {f.id for f in geo.features if f.kind.value == "through_hole" and abs(abs(f.location.x) - 46.0) < 0.01}
    rows = [c for c in plan.characteristics if set(c.feature_ids or [c.feature_id]) & lug
            and "position X" in c.description]
    assert lug and all("datum C" in c.description and c.nominal == 6.0 for c in rows), [c.description for c in rows]
    # the lug holes are 6 beyond the face (on its outward side): the row says so
    assert all("6.00 outside datum C" in c.description and "outside datum C" in (c.label or "") for c in rows), \
        [(c.description, c.label) for c in rows]
    assert "from datum C" in pocket.description  # inside the body: from the face, as before


def test_enclosure_square_pattern_is_located_at_its_centre(tmp_path):
    """The 4X 32 x 32 square is drawn and located at its centre (ON 32 X 32 SQUARE): the
    plan locates it there too, one row per direction, with its two pitch rows."""
    _, geo, plan = _plan_only("sheet_enclosure", tmp_path)
    sq = {"F007", "F010", "F045", "F048"}
    on = [c for c in plan.characteristics if set(c.feature_ids or []) == sq]
    locs = sorted(c.nominal for c in on if c.kind == "position" and "centre" in c.description)
    assert locs == [60.0, 150.0], [c.description for c in on]
    assert not [c for c in on if "first of field" in c.description]
    assert sorted(c.nominal for c in on if "pitch" in c.description) == [32.0, 32.0]


def test_quad_motor_pattern_by_pcd_and_angle(tmp_path):
    """The 16 x 19 motor pattern: two opposite pairs round the centre bore, each pair
    by its PCD (the print's 16 and 19 centre distances) and the angle of its first hole,
    never a hole's X/Y from a part face."""
    import math

    _, geo, plan = _plan_only("quad_motor_mount", tmp_path)
    holes = [f for f in geo.features if f.kind.value == "through_hole" and f.params.get("diameter")]
    centre = next(f for f in holes if abs(f.params["diameter"] - 8.0) < 0.05)  # the 8 mm shaft clearance

    def radial(f):  # distance of the hole's axis from the centre bore's axis, in the seat plane
        a, c, ax = f.location, centre.location, centre.axis
        d = (a.x - c.x, a.y - c.y, a.z - c.z)
        along = d[0] * ax.x + d[1] * ax.y + d[2] * ax.z
        return math.sqrt(max(sum(v * v for v in d) - along * along, 0.0))

    # the motor pattern by geometry: the 3.2 clearance holes on the 16 and 19 PCDs round that bore
    motor = {f.id for f in holes if abs(f.params["diameter"] - 3.2) < 0.05
             and min(abs(radial(f) - 8.0), abs(radial(f) - 9.5)) < 0.05}
    assert len(motor) == 4, sorted((f.id, f.params["diameter"], round(radial(f), 2)) for f in holes)
    on = [c for c in plan.characteristics if set(c.feature_ids or [c.feature_id]) & motor]
    assert not [c for c in on if c.kind == "position" and " from " in (c.label or "")], [c.label for c in on]
    angles = sorted((c.nominal, c.label) for c in on if c.unit == "deg")
    assert [a for a, _ in angles] == [45.0, 135.0], angles
    assert all("horizontal centre line" in lab and "PCD" in lab for _, lab in angles), angles
    pcds = sorted(c.nominal for c in on if c.kind == "position" and c.nominal in (16.0, 19.0))
    assert pcds == [16.0, 19.0], [c.label for c in on]


def test_quad_tube_bore_is_located_from_its_datum_faces(tmp_path):
    """The 16 H8 tube bore: its location rows name the datum faces across them (the
    motor seat above it, the clamp block face beside it), never a model min face."""
    _, geo, plan = _plan_only("quad_motor_mount", tmp_path)
    bore = next(f for f in geo.features if f.kind.value == "through_hole" and f.params.get("diameter") == 16.0)
    seat = next(d for d in plan.datums if "seat" in d.note.lower())
    rows = [c for c in plan.characteristics if c.feature_id == bore.id and c.kind == "position" and c.nominal]
    assert rows, [c.description for c in plan.characteristics if c.feature_id == bore.id]
    z = next(c for c in rows if f"below datum {seat.letter}" in c.description)
    assert z.nominal == pytest.approx(abs(bore.location.z - seat.origin.z), abs=0.01)
    assert f"below datum {seat.letter}" in z.label
    for c in rows:
        assert "min face" not in c.description and "datum" in c.description, c.description


def test_bolt_pattern_on_a_pilot_bore_is_positioned_to_it(tmp_path):
    """The robot's 4X M4 cover holes sit on the 47 H7 bearing seat (datum D): a true
    position |A|D|B| with PCD 60 and 45 deg BASIC from the line D to B (the other hub
    clocks it), not a plus/minus PCD. The print notes give the frame (source engineer);
    the seat's own size row carries the datum letter."""
    _, geo, plan = _plan_only("robot_elbow_bracket", tmp_path)
    d = {x.letter: x for x in plan.datums}
    assert sorted(d) == ["A", "B", "D"] and all(x.source == "engineer" for x in d.values())
    assert (d["A"].feature_id, d["B"].feature_id, d["D"].feature_id) == ("F044", "F001", "F006")
    m4 = {f.id for f in geo.features if f.params.get("tap_drill_for_M") == 4.0}
    (pos,) = [c for c in plan.characteristics if c.kind == "position" and set(c.feature_ids) == m4]
    assert pos.datum_refs == ["A", "D", "B"] and pos.zone == "diameter" and pos.plus == 0.2 and pos.minus == 0.0
    assert pos.pattern == {"pcd": 60.0, "start_angle_deg": 45.0, "pitch_angle_deg": 90.0}
    assert "from the line datum D to datum B" in pos.description and "pitch diameter" in pos.description
    assert pos.confidence.ready, pos.confidence.reasons
    assert not any("PCD 60" in c.description and c.kind == "position" and not c.datum_refs
                   for c in plan.characteristics)
    seat = next(c for c in plan.characteristics if c.datum == "D")
    assert seat.feature_id == "F006" and seat.nominal == 47.0
    assert all(set(c.datum_refs) <= set(d) for c in plan.characteristics)
