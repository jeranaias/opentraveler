"""Measure-aware inspection scoring: a plan row is checked against the truth quantity it
names (testbench.metrics.measure_truth), not against any value the truth happens to hold."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from testbench import metrics as M  # noqa: E402

pytestmark = pytest.mark.timeout(60, method="thread")

Z = {"x": 0.0, "y": 0.0, "z": 1.0}
# a 120 x 80 x 10 plate with a 2 x 2 field of 6.6 holes at x 20/100, y 15/65
HOLES = [(20.0, 15.0), (100.0, 15.0), (20.0, 65.0), (100.0, 65.0)]


def _truth():
    feats = [{"id": f"T{k + 1:03d}", "kind": "through_hole", "axis": Z, "location": {"x": x, "y": y, "z": 10.0},
              "params": {"diameter": 6.6, "depth": 10.0}} for k, (x, y) in enumerate(HOLES)]
    return {"features": feats, "characteristics_expected": [],
            "bbox": {"min": [0.0, 0.0, 0.0], "max": [120.0, 80.0, 10.0]}}


def _geo():
    return {"features": [{"id": f"F{k + 1:03d}", "kind": "through_hole", "axis": Z,
                          "location": {"x": x, "y": y, "z": 10.0}, "params": {"diameter": 6.6}}
                         for k, (x, y) in enumerate(HOLES)]
            + [{"id": "F005", "kind": "planar_face", "axis": Z, "location": {"x": 60.0, "y": 40.0, "z": 10.0},
                "params": {}}]}


# datum B: the plate's front face (y = 0); datum C: its left end face (x = 0)
DATUMS = [{"letter": "A", "kind": "plane", "origin": {"x": 0, "y": 0, "z": 0}, "direction": {"x": 0, "y": 0, "z": -1}},
          {"letter": "B", "kind": "plane", "origin": {"x": 0, "y": 0, "z": 0}, "direction": {"x": 0, "y": -1, "z": 0}},
          {"letter": "C", "kind": "plane", "origin": {"x": 0, "y": 0, "z": 0}, "direction": {"x": -1, "y": 0, "z": 0}}]


def _row(nominal, measure, cid="C001", unit="mm"):
    return {"id": cid, "description": f"row {nominal:g}", "nominal": nominal, "unit": unit,
            "feature_ids": measure.get("feature_ids", []), "confidence": {"score": 1.0, "ready": True},
            "measure": measure}


def _escapes(rows, datums=DATUMS):
    return M.score_inspection(_truth(), {"characteristics": rows, "datums": datums}, _geo())["escapes"]


FIELD = ["F001", "F002", "F003", "F004"]


def test_correct_location_rows_pass():
    rows = [
        _row(20.0, {"quantity": "location", "what": "offset", "from_ref": "C", "direction": "x",
                    "feature_ids": FIELD, "scope": "pattern", "n": 4}, "C001"),  # first of field from datum C
        _row(15.0, {"quantity": "location", "what": "offset", "from_face": "-y", "direction": "y",
                    "feature_ids": ["F001"]}, "C002"),
        _row(80.0, {"quantity": "pitch", "what": "pitch", "direction": "x", "feature_ids": FIELD}, "C003"),
        _row(50.0, {"quantity": "pitch", "what": "pitch", "direction": "y", "feature_ids": FIELD}, "C004"),
        _row(6.6, {"quantity": "size", "what": "diameter", "feature_ids": FIELD}, "C005"),
        _row(120.0, {"quantity": "size", "what": "overall", "direction": "x"}, "C006"),
        _row(80.0, {"quantity": "location", "what": "distance", "from_ref": "F001", "feature_ids": ["F001", "F002"],
                    "direction": "x"}, "C007"),
        _row(40.0, {"quantity": "location", "what": "offset", "from_ref": "B", "direction": "y",
                    "feature_ids": FIELD}, "C008"),  # the field's centre from datum B
    ]
    assert _escapes(rows) == []


def test_wrong_location_value_fails():
    # 22.5 is a value some other quantity could have, but not this field's offset from datum C
    rows = [_row(22.5, {"quantity": "location", "what": "offset", "from_ref": "C", "direction": "x",
                        "feature_ids": FIELD})]
    (e,) = _escapes(rows)
    assert "C001" in e and "datum C" in e


def test_value_true_elsewhere_still_fails():
    # 80 is the X pitch and the plate's width, but it is not the Y pitch
    rows = [_row(80.0, {"quantity": "pitch", "what": "pitch", "direction": "y", "feature_ids": FIELD})]
    assert len(_escapes(rows)) == 1


def test_wrong_feature_id_fails():
    # 15 is F001's Y offset; F003 sits at Y 65
    rows = [_row(15.0, {"quantity": "location", "what": "offset", "from_face": "-y", "direction": "y",
                        "feature_ids": ["F003"]})]
    assert len(_escapes(rows)) == 1
    rows = [_row(15.0, {"quantity": "location", "what": "offset", "from_face": "-y", "direction": "y",
                        "feature_ids": ["F099"]})]
    (e,) = _escapes(rows)
    assert "not in the geometry" in e


def test_wrong_datum_origin_fails():
    row = _row(20.0, {"quantity": "location", "what": "offset", "from_ref": "C", "direction": "x",
                      "feature_ids": ["F001"]})
    # datum C moved to x = 5, where the part has no face
    moved = [d if d["letter"] != "C" else dict(d, origin={"x": 5.0, "y": 0, "z": 0}) for d in DATUMS]
    (e,) = _escapes([row], moved)
    assert "not on a truth face" in e
    # from the right end face (+x) the hole is 100 away, not 20
    row = _row(20.0, {"quantity": "location", "what": "offset", "from_face": "+x", "direction": "x",
                      "feature_ids": ["F001"]})
    assert len(_escapes([row])) == 1
    # a datum letter the plan does not define
    row = _row(20.0, {"quantity": "location", "what": "offset", "from_ref": "D", "direction": "x",
                      "feature_ids": ["F001"]})
    (e,) = _escapes([row])
    assert "neither a datum" in e


def test_rows_without_measure_or_truth_quantity_keep_the_old_scoring():
    old = {"id": "C010", "description": "Hole dia 6.60", "nominal": 6.6, "unit": "mm",
           "confidence": {"score": 1.0, "ready": True}}
    face = _row(10.0, {"quantity": "location", "what": "height", "from_face": "-z", "direction": "z",
                       "feature_ids": ["F005"]}, "C011")  # a planar face: not a truth feature
    bogus = dict(old, id="C012", nominal=1234.5)
    s = M.score_inspection(_truth(), {"characteristics": [old, face, bogus], "datums": DATUMS}, _geo())
    assert s["scored_by"] == {"measure": 0, "legacy": 3}
    assert len(s["escapes"]) == 1 and "C012" in s["escapes"][0]
    # no geometry: everything is scored the old way
    assert M.score_inspection(_truth(), {"characteristics": [old, face]})["escapes"] == []


def test_weldment_upright_face_is_a_truth_face():
    # a T weldment: L 125, upright 6 thick centred (x 59.5..65.5); datum B on the upright's face
    t = _truth()
    t.update(family="weldment", params={"style": "T", "L": 125.0, "W": 80.0, "H": 80.0, "t_base": 10.0,
                                        "t_upright": 6.0},
             bbox={"min": [0.0, 0.0, 0.0], "max": [125.0, 80.0, 90.0]})
    datums = [dict(DATUMS[0]), {"letter": "B", "kind": "plane", "origin": {"x": 59.5, "y": 0, "z": 0},
                                "direction": {"x": -1, "y": 0, "z": 0}}]
    row = _row(39.5, {"quantity": "location", "what": "offset", "from_ref": "B", "direction": "x",
                      "feature_ids": ["F001"]})  # F001 at x 20: 39.5 from the upright face
    plan = {"characteristics": [row], "datums": datums}
    assert M.score_inspection(t, plan, _geo())["escapes"] == []
    datums[1]["origin"] = {"x": 61.0, "y": 0, "z": 0}  # mid-plate: not a face
    row["nominal"] = 41.0
    assert len(M.score_inspection(t, plan, _geo())["escapes"]) == 1


# ---------------------------------------------------------------- first-pass yield with expected questions

def _part(material="AL6061-T6", finish=None, expected=()):
    return {"part_input": {"material": material, "finish": finish}, "expected_questions": list(expected)}


def test_expected_flag_counts_only_the_questions_the_truth_set_up():
    q = lambda text: {"where": "question", "reasons": [text]}  # noqa: E731
    zinc = _part(finish="zinc plate", expected=["finish"])
    assert M.expected_flag(zinc, q("No outside-processing work center for zinc plate: add the supplier process."))
    odd = _part(material="Inconel 718", expected=["material"])
    assert M.expected_flag(odd, q("Material 'Inconel 718' is not in the shop material list; choose one of ..."))
    # a part that legitimately has no finish: "Finish not specified" is not a question it was built to ask
    bare = _part()
    assert not M.expected_flag(bare, q("Finish not specified: routing assumes no coating or heat treatment."))
    # anodize on stainless: the generator did not set this up as a question
    ss = _part(material="SS304", finish="black anodize")
    assert not M.expected_flag(ss, q("Finish 'black anodize' asks for anodize, which does not suit SS304."))
    # the right kind of words on an operation line or the drawing are not the expected question
    assert not M.expected_flag(zinc, {"where": "op 60", "reasons": ["zinc plate: choose the supplier"]})


def test_first_pass_yield_expected_in_the_verdict():
    from testbench.e2e import verdict

    res = {"metrics": {}, "escapes": [], "errors": [], "stages": {},
           "release": None, "flags": [{"where": "question", "reasons": ["x"], "expected": True}]}
    res["release"] = {"ok": True, "readback_diff": [], "readback_ops": 1, "expected_ops": 1, "readback_chars": 1,
                      "expected_chars": 1, "second": {"ok": True, "same_item": True, "same_method": True}}
    v = verdict(res, None)
    assert v["status"] == "pass" and not v["first_pass"] and v["first_pass_expected"]
    res["flags"].append({"where": "drawing", "reasons": ["y"], "expected": False})
    v = verdict(res, None)
    assert not v["first_pass"] and not v["first_pass_expected"]
    res["flags"] = []
    v = verdict(res, None)
    assert v["first_pass"] and v["first_pass_expected"]


def test_pocket_width_is_the_shorter_side():
    t = _truth()
    t["features"].append({"id": "T005", "kind": "pocket", "axis": Z, "location": {"x": 60.0, "y": 40.0, "z": 10.0},
                          "params": {"length": 30.0, "width": 50.0, "depth": 4.0}})  # length along X
    geo = _geo()
    geo["features"].append({"id": "F006", "kind": "pocket", "axis": Z, "location": {"x": 60.0, "y": 40.0, "z": 10.0},
                            "params": {"length": 50.0, "width": 30.0, "depth": 4.0}})
    ok = [_row(30.0, {"quantity": "size", "what": "width", "feature_ids": ["F006"]}, "C001"),
          _row(50.0, {"quantity": "size", "what": "length", "feature_ids": ["F006"]}, "C002")]
    assert M.score_inspection(t, {"characteristics": ok, "datums": DATUMS}, geo)["escapes"] == []
    bad = [_row(50.0, {"quantity": "size", "what": "width", "feature_ids": ["F006"]}, "C003")]
    assert len(M.score_inspection(t, {"characteristics": bad, "datums": DATUMS}, geo)["escapes"]) == 1
