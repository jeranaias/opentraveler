"""Weldment section (MFGR_DRAWING_V2=weldsec): the members of a fused weldment are
rebuilt from its modelled beads and gussets, so each can be hatched its own way."""

from __future__ import annotations

import numpy as np

from test_drawing_parts import V

from mfgr.drawing.layout import _weld_tail
from mfgr.drawing.section import weld_members
from mfgr.model import Feature, FeatureKind

# the right view of the welded clevis: looking along +X, view x = world Y, view y = world Z
X, Y, Z = np.array([0, 1.0, 0]), np.array([0, 0, 1.0]), np.array([1.0, 0, 0])


def _bead(fid, loc, axis, **p):
    return Feature(id=fid, kind=FeatureKind.weld, axis=V(*axis), location=V(*loc), params=p)


FEATS = [
    # lug-to-base bead outside the -Y lug: runs along X through the cut plane
    _bead("F010", (0, -28, 13), (1, 0, 0), leg_y=6.0, leg_z=6.0, length=60.0, toe_face_y=-25.0, toe_face_z=10.0),
    # and inside it: the base plate is the plane most cut beads stand on
    _bead("F013", (0, -12, 13), (1, 0, 0), leg_y=6.0, leg_z=6.0, length=60.0, toe_face_y=-15.0, toe_face_z=10.0),
    # gusset-to-lug bead: runs along Z, never cut by an X plane
    _bead("F009", (6.5, -27.5, 37), (0, 0, 1), leg_x=5.0, leg_y=5.0, length=38.0, toe_face_y=-25.0, toe_face_x=4.0),
    Feature(id="F007", kind=FeatureKind.gusset, axis=V(1, 0, 0), location=V(0, -40, 37.5),
            params={"thickness": 8.0, "heel_y": -25.0, "leg_y_end": -55.0, "heel_z": 10.0, "leg_z_end": 65.0}),
]


def test_members_of_the_cut():
    mem = weld_members(FEATS, X, Y, Z, 0.0)
    kinds = sorted(k for k, _ in mem)
    assert kinds == ["base", "gusset", "weld", "weld"]
    weld = next(p for k, p in mem if k == "weld")
    assert sorted(weld) == sorted([(-25.0, 10.0), (-31.0, 10.0), (-25.0, 16.0)])
    gus = next(p for k, p in mem if k == "gusset")
    # the box heel to leg ends: a clipped toe's flat stays inside the gusset's region (round 26:
    # a triangle left a sliver beyond the slant hatched as the lug and the slant drawn twice)
    assert sorted(gus) == sorted([(-25.0, 10.0), (-55.0, 10.0), (-55.0, 65.0), (-25.0, 65.0)])
    base = next(p for k, p in mem if k == "base")
    ys = [p[1] for p in base]
    assert max(ys) == 10.0 and min(ys) < -100  # the plate below the beads' toe


def test_a_plane_clear_of_the_gusset_cuts_no_gusset():
    mem = weld_members(FEATS, X, Y, Z, 20.0)
    assert [k for k, _ in mem if k == "gusset"] == []


def test_weld_tail_counts_joints():
    assert _weld_tail({"tol": ""}) == ""
    assert _weld_tail({"tol": "", "count": 2}) == "2X"
    assert _weld_tail({"tol": "+1/0", "count": 3}) == "+1/0 3X"
