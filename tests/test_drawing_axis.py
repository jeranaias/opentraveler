"""A hole's axis seen side-on runs between the ends of its own walls, not to the view box."""

from __future__ import annotations

import numpy as np

from mfgr.drawing.annotate import _wall_span
from mfgr.drawing.views import View


def _front() -> View:
    # the quad mount's front view: a 28 wall (x 0-28) with a Ø16 bore through it at y 8,
    # and a flange running on to x 57 that widens the view box past the wall
    v = View("front", np.array([1.0, 0, 0]), np.array([0, 1.0, 0]), np.array([0, 0, 1.0]))
    v.bbox = (0.0, -10.0, 57.0, 22.0)
    v.visible = [[(0.0, -10.0), (28.0, -10.0), (28.0, 18.0), (57.0, 18.0), (57.0, 22.0), (0.0, 22.0), (0.0, -10.0)]]
    v.hidden = [[(0.0, 0.0), (28.0, 0.0)], [(0.0, 16.0), (28.0, 16.0)]]
    return v


def test_wall_span_is_the_bore_not_the_view_box():
    # located at mid-length (x 14): the walls run 14 each way
    assert _wall_span(_front(), (14.0, 8.0), (1.0, 0.0), 8.0) == (-14.0, 14.0)


def test_no_walls_at_that_radius_gives_no_span():
    assert _wall_span(_front(), (14.0, 8.0), (1.0, 0.0), 5.0) is None
