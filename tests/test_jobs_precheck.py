"""The STEP pre-check (no geometry kernel), the test hook and the view assets."""

import importlib.util
import json
from pathlib import Path

import numpy as np

from api_fakes import STEP_BYTES
from mfgr.assets import decimate, publish, read_glb, render_thumb, write_glb
from mfgr.jobs import tasks
from mfgr.jobs.precheck import job_timeout, precheck

ROOT = Path(__file__).resolve().parents[1]


def _perf_load():
    spec = importlib.util.spec_from_file_location("perf_load", ROOT / "scripts" / "perf_load.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_sewn_mesh_is_seen_as_faceted_before_any_kernel_runs(tmp_path):
    pl = _perf_load()
    verts, tris = pl.torus_mesh(40, 12, 40, 15)
    p = tmp_path / "mesh.step"
    pl.write_mesh_step(p, verts, tris)
    pc = precheck(str(p))
    assert pc.faces == 1200 and pc.planes == 1200 and pc.edges_per_face == 3.0
    assert pc.kind == "faceted" and pc.heavy and pc.solids == 1
    assert job_timeout(pc, 900) == 900  # under the free allowance
    big = type(pc)(**{**pc.as_dict(), "faces": 20000})
    assert job_timeout(big, 900) > 900


def test_brep_and_surface_models(tmp_path):
    brep = tmp_path / "b.step"
    brep.write_text("ISO-10303-21;\nDATA;\n#1=MANIFOLD_SOLID_BREP('',#2);\n#2=CLOSED_SHELL('',(#3));\n"
                    "#3=ADVANCED_FACE('',(#4),#5,.T.);\n#5=CYLINDRICAL_SURFACE('',#6,5.);\nENDSEC;\n")
    assert precheck(str(brep)).kind == "brep"
    shell = tmp_path / "s.step"
    shell.write_text("ISO-10303-21;\nDATA;\n#1=SHELL_BASED_SURFACE_MODEL('',(#2));\n#2=OPEN_SHELL('',(#3));\n"
                     "#3=ADVANCED_FACE('',(#4),#5,.T.);\nENDSEC;\n")
    assert precheck(str(shell)).kind == "surface"
    empty = tmp_path / "e.step"
    empty.write_bytes(STEP_BYTES)
    assert precheck(str(empty)).kind == "unknown"


def test_the_test_hook_is_off_unless_asked_for(tmp_path, monkeypatch):
    p = tmp_path / "h.step"
    p.write_bytes(STEP_BYTES.replace(b"HEADER;", b"HEADER;\n/* MFGR_TEST_HOOK=crash:sectioning */"))
    monkeypatch.delenv("MFGR_TEST_HOOKS", raising=False)
    assert tasks._hook(str(p)) is None
    monkeypatch.setenv("MFGR_TEST_HOOKS", "1")
    assert tasks._hook(str(p)) == ("crash", "sectioning")


def _cube(n: int = 24):
    # a finely split cube surface: n x n quads per side
    pts, tris = [], []
    for axis in range(3):
        for side in (0.0, 1.0):
            base = len(pts)
            for i in range(n + 1):
                for j in range(n + 1):
                    q = [i / n, j / n]
                    q.insert(axis, side)
                    pts.append(q)
            for i in range(n):
                for j in range(n):
                    a = base + i * (n + 1) + j
                    tris += [(a, a + 1, a + n + 2), (a, a + n + 2, a + n + 1)]
    return np.array(pts) * 50.0, np.array(tris)


def test_preview_mesh_and_thumbnail(tmp_path):
    pos, idx = _cube()
    lp, li = decimate(pos, idx, 1000)
    assert 0 < len(li) <= 1000 < len(idx)
    assert np.allclose(lp.min(axis=0), 0, atol=3) and np.allclose(lp.max(axis=0), 50, atol=3)
    glb = tmp_path / "lod.glb"
    write_glb(glb, lp, li)
    rp, ri = read_glb(glb)
    assert len(ri) == len(li) and np.allclose(rp, lp, atol=1e-3)
    doc = json.loads(glb.read_bytes()[20:20 + int.from_bytes(glb.read_bytes()[12:16], "little")])
    assert doc["nodes"][0]["rotation"][0] < 0 and doc["nodes"][1]["name"] == "lod"
    img = render_thumb(lp, li, dark=False)
    assert img[:4] == b"RIFF" and img[8:12] == b"WEBP" and len(img) > 500


def test_published_names_are_the_content_hash(tmp_path):
    a = tmp_path / "a.svg"
    a.write_text("<svg>1</svg>")
    n1 = publish(a, tmp_path / "store")
    assert n1.endswith(".svg") and len(n1) == 64 + 4
    a.write_text("<svg>2</svg>")
    n2 = publish(a, tmp_path / "store")
    assert n2 != n1 and (tmp_path / "store" / n1[:2] / n1).read_text() == "<svg>1</svg>"
