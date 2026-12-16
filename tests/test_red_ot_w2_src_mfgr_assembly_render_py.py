"""Wave 2 regression tests for src/mfgr/assembly/render.py (OT-W2-ASSEMBLY-RENDER-PY)."""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import numpy as np

from mfgr.assembly import mesh as M
from mfgr.assembly import render


def test_smooth_face_normals_vectorized_matches_reference_rem_ot_0413() -> None:
    m = M.box(20.0, 15.0, 10.0)
    tri = m.v[m.f]
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    fn = n / np.where(ln == 0, 1.0, ln)
    sn = render.smooth_face_normals(m, fn, crease_deg=35.0)
    assert sn.shape == fn.shape
    # For a sharp 90-degree box with 35-deg crease, coplanar tri pairs smooth identically to face normal
    assert np.allclose(sn, fn, atol=1e-6)


def test_feature_edges_and_thread_safe_topo_cache_without_mesh_attr_rem_ot_0416_0417() -> None:
    m = M.box(30.0, 20.0, 10.0)
    edges = render.feature_edges(m)
    assert len(edges) > 0
    assert not hasattr(m, "_render_topo")

    # Even a proxy object that rejects attribute assignment must succeed via _mesh_render_topo
    class FrozenProxy:
        __slots__ = ("v", "f")

        def __init__(self, v: np.ndarray, f: np.ndarray) -> None:
            object.__setattr__(self, "v", v)
            object.__setattr__(self, "f", f)

        def __setattr__(self, _name: str, _val: object) -> None:
            raise FrozenInstanceError("frozen")

    proxy = FrozenProxy(m.v, m.f)
    edges_proxy = render.feature_edges(proxy)
    assert len(edges_proxy) == len(edges)


def test_zbuffer_and_full_segments_bbox_rem_ot_0414_0412() -> None:
    m1 = M.box(40.0, 40.0, 10.0, center=(0.0, 0.0, 0.0))
    m2 = M.box(20.0, 20.0, 10.0, center=(60.0, 0.0, 0.0))
    anchors: dict = {}
    items = render.render(
        [render.Body(m1, render.Style()), render.Body(m2, render.Style())],
        anchors=anchors,
    )
    assert len(items) > 0
    assert set(anchors) == {0, 1}
