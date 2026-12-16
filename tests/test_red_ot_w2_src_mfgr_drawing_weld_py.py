"""Regression tests for OT-W2-DRAWING-WELD-PY.

Covers:
  - REM-OT-1008: _size handles None description, rejects Mz5 letter prefixes and non-positive legs
  - REM-OT-1010: Ann.weld['tol'] preserves layout contract while embedding exception limits cleanly
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from mfgr.drawing.views import View
from mfgr.drawing.weld import _size, weld_symbols
from mfgr.model import Feature, FeatureKind, Vec3


def _weld_feat(fid, loc=(10.0, 10.0, 0.0), axis=(0.0, 0.0, 1.0), params=None):
    return Feature(
        id=fid,
        kind=FeatureKind.weld,
        axis=Vec3(x=axis[0], y=axis[1], z=axis[2]),
        location=Vec3(x=loc[0], y=loc[1], z=loc[2]),
        params=params or {"leg_x": 5.0, "length": 30.0},
    )


def test_size_guards_none_description_prefixed_tokens_and_non_positive_legs():
    f_bad = _weld_feat("W1", params={"leg_x": 0.0, "leg_y": -2.0, "length": 20.0})
    assert _size(SimpleNamespace(description=None), f_bad) is None
    assert _size(SimpleNamespace(description="Joint Mz5 assembly"), f_bad) is None
    assert _size(SimpleNamespace(description="Fillet z0 joint"), f_bad) is None

    f_good = _weld_feat("W2", params={"leg_x": -1.0, "leg_y": 6.0, "length": 25.0})
    assert _size(SimpleNamespace(description="Side z4.5 weld"), f_good) == 4.5
    assert _size(SimpleNamespace(description=None), f_good) == 6.0


def test_weld_symbols_preserves_tol_contract_for_general_and_exception_rows():
    f1 = _weld_feat("W1", loc=(10.0, 10.0, 0.0))
    f2 = _weld_feat("W2", loc=(60.0, 10.0, 0.0))
    f3 = _weld_feat("W3", loc=(120.0, 10.0, 0.0))
    c1 = SimpleNamespace(id="C1", kind="weld", feature_id="W1", feature_ids=[], description="z5", plus=1.0, minus=0.0)
    c2 = SimpleNamespace(id="C2", kind="weld", feature_id="W2", feature_ids=[], description="z5", plus=1.0, minus=0.0)
    c3 = SimpleNamespace(id="C3", kind="weld", feature_id="W3", feature_ids=[], description="z5", plus=0.5, minus=0.2)

    view = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0]))
    anns = []
    b = SimpleNamespace(
        geo=SimpleNamespace(features=[f1, f2, f3]),
        views={"front": view},
        anns=anns,
        nid=lambda pfx: f"{pfx}{len(anns) + 1}",
        add=lambda a: anns.append(a),
    )
    placed = weld_symbols(b, [c1, c2, c3], ["front"])
    assert len(placed) == 3
    callouts = [a for a in anns if a.kind == "callout"]
    assert len(callouts) == 3
    # Shared (+1/0) keeps bare size; exception (+0.5/-0.2) embeds tolerance in size line while keeping Ann.weld['tol'] == ''
    assert callouts[0].weld["tol"] == "" and "+1" not in callouts[0].lines[0][0]
    assert callouts[2].weld["tol"] == "" and "+0.5/-0.2" in callouts[2].lines[0][0]
