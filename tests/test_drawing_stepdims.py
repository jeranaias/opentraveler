"""A step's width and height dimensions stand on the floor line's own ends, not on the
feature centroid +/- half the width (a fillet or a hole pulls the centroid off the
middle; round 28, quad 26.5 drawn 0.9 mm off both edges)."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from test_drawing_parts import V

from mfgr.drawing.annotate import Builder
from mfgr.drawing.views import View
from mfgr.model import Feature, FeatureKind


def _front() -> View:
    # looking along +Y: view x = world X, view y = world Z
    v = View("front", np.array([1.0, 0, 0]), np.array([0, 0, 1.0]), np.array([0, 1.0, 0]))
    v.lines_v = [(2.0, 10.0, 28.5, 10.0),  # the floor seen edge-on, 26.5 long
                 (28.5, 10.0, 28.5, 15.0), (0.0, 0.0, 40.0, 0.0)]
    v.bbox = (0.0, 0.0, 40.0, 20.0)
    return v


def test_step_width_from_the_floor_line_ends():
    anns = []
    fake = SimpleNamespace(views={"front": _front()}, add=anns.append,
                           nid=lambda p: f"{p}{len(anns) + 1}")
    # the centroid sits 0.85 left of the floor's middle (15.25): a fillet at one end
    ft = Feature(id="F011", kind=FeatureKind.step, axis=V(0, 0, 1), location=V(14.4, 5.0, 10.0),
                 params={"height": 5.0, "width": 26.5})
    assert Builder._step_dims(fake, ft)
    width = next(a for a in anns if a.orient == "h")
    assert sorted((width.p1[0], width.p2[0])) == [2.0, 28.5]
    height = next(a for a in anns if a.orient == "v")
    assert height.p1[0] in (2.0, 28.5)


def test_side_wall_step_width_runs_to_the_wall():
    # the gearbox end-wall step: floor square to X, 57 wide up Z before its root fillet, the
    # wall it blends into at Z 60: the width is the wall ends, not the floor line's
    v = _front()
    v.lines_v = [(120.0, 0.0, 120.0, 57.0), (120.0, 0.0, 132.0, 0.0), (0.0, 60.0, 145.0, 60.0)]
    v.bbox = (-145.0, -8.0, 145.0, 72.0)
    anns = []
    fake = SimpleNamespace(views={"front": v}, add=anns.append, nid=lambda p: f"{p}{len(anns) + 1}")
    ft = Feature(id="F034", kind=FeatureKind.step, axis=V(1, 0, 0), location=V(120.0, 0.0, 26.6),
                 params={"depth": 12.0, "width": 57.0, "width_axis": 2.0, "wall_lo": 0.0, "wall_hi": 60.0})
    assert Builder._step_dims(fake, ft)
    width = next(a for a in anns if a.orient == "v")
    assert sorted((width.p1[1], width.p2[1])) == [0.0, 60.0]
    assert width.values()[0].nominal == 60.0
