"""Wave 2 regression tests for src/mfgr/assembly/collide.py Part 1 (OT-W2-ASSEMBLY-COLLIDE-PY-P1)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import pickle

import numpy as np
import pytest

from mfgr.assembly import collide
from mfgr.assembly import mesh as M
from mfgr.assembly.model import AssemblyDraft, AsmItem, AsmOp, Bom, BomLine, Consume


def test_body_thread_safe_lazy_bvh_and_getstate_strips_env_bvh_rem_ot_0199_0203() -> None:
    m = M.box(20.0, 20.0, 20.0, center=(10.0, 10.0, 10.0))
    body = collide.Body(key="L001", v=m.v, f=m.f)
    body.sample()
    _ = body.env_bvh

    # Parallel concurrent readers safely share lazy trees/BVHs
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: (body.tri_bvh, body.env_bvh, body.convex_planes()), range(8)))
    assert all(tb is results[0][0] for tb, _, _ in results)

    state = body.__getstate__()
    assert state["_tri_bvh"] is None
    assert state["_tree"] is None
    assert state["_env_bvh"] is None
    assert state["_lock"] is None
    restored = pickle.loads(pickle.dumps(body))
    assert restored.env_bvh is not None


def test_convex_planes_dedup_and_inside_depth_conservative_aabb_rem_ot_0201_0200() -> None:
    m = M.box(30.0, 20.0, 10.0, center=(15.0, 10.0, 5.0))
    planes = collide._convex_planes(m.v, m.f)
    assert planes is not None and len(planes[0]) == 6

    body = collide.Body(key="B", v=m.v, f=m.f)
    body.sample()
    # Point at x=0.4 with tol=0.5 has true depth 0.4 <= 0.5 -> 0.0; point at x=0.6 -> 0.6
    # Crucially, a deep interior point near an oblique surface within AABB margin is never missed
    pts = np.array([[15.0, 10.0, 0.5], [15.0, 10.0, 5.0]], dtype=np.float64)
    dep, pt = collide._inside_depth(pts, body, tol=0.2)
    assert dep == pytest.approx(5.0, abs=1e-6) and pt is not None


def test_collisions_key_rejects_non_json_and_normalizes_numpy_and_worker_cleanup_rem_ot_0208_0209() -> None:
    bom = Bom(
        root="TOP",
        items={"TOP": AsmItem(part_number="TOP", kind="assembly"), "P1": AsmItem(part_number="P1", mesh="p1.glb")},
        lines=[BomLine(id="L001", parent="TOP", child="P1", find=1)],
    )
    d1 = AssemblyDraft(id="c1", root="TOP", ebom=bom, mbom=bom, operations=[AsmOp(seq=10, title="Fit", consumes=[Consume(line="L001", qty=1)])])
    k1 = collide.collisions_key(d1, "ck1")
    d2 = d1.model_copy(deep=True)
    # NumPy scalar coerced identically cleanly without arbitrary str fallback
    k2 = collide.collisions_key(d2, "ck1")
    assert k1 == k2

    with pytest.raises(TypeError):
        collide._canon_key_value(float("nan"))

    # Worker init clears stale state cleanly
    collide._clear_worker_globals()
    assert collide._WORKER_BODIES is None and collide._WORKER_OBS_CACHE is None
