"""Synthetic load for the performance benchmark: N parts as STEP files plus a manifest.

    python scripts/perf_load.py --n 1000 --out out/perf/load [--faceted 5] [--workers 4]

The mix: seeded job-shop parts from testbench.synth (plates, brackets, housings, shafts,
bushings, sheet brackets, weldments), a few heavy faceted meshes (sewn triangle tori of
10,000-20,000 planar facets, the kind exported from a mesh tool), and two fixtures for the
job runner's test hook (MFGR_TEST_HOOKS=1): one whose worker crashes while sectioning and one
that hangs while projecting views. Everything is made up; part numbers are PERF-*.

``manifest.json`` lists {file, part_number, description, material, quantity, finish, kind}.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))


# ---------- a closed triangle mesh as a STEP B-rep (one planar face per triangle) ----------

def torus_mesh(R: float, r: float, nu: int, nv: int):
    verts = []
    for i in range(nu):
        u = 2 * math.pi * i / nu
        for j in range(nv):
            v = 2 * math.pi * j / nv
            verts.append(((R + r * math.cos(v)) * math.cos(u), (R + r * math.cos(v)) * math.sin(u), r * math.sin(v)))
    tris = []
    for i in range(nu):
        for j in range(nv):
            a = i * nv + j
            b = ((i + 1) % nu) * nv + j
            c = ((i + 1) % nu) * nv + (j + 1) % nv
            d = i * nv + (j + 1) % nv
            tris += [(a, b, c), (a, c, d)]
    return verts, tris


def _f(x: float) -> str:
    s = f"{x:.6f}".rstrip("0")
    return s + "0" if s.endswith(".") else s


def write_mesh_step(path: Path, verts, tris, name: str = "MESH") -> None:
    """A manifold solid whose faces are the mesh triangles (outward, counter-clockwise)."""
    out: list[str] = []
    n = [0]

    def ent(text: str) -> int:
        n[0] += 1
        out.append(f"#{n[0]}={text};")
        return n[0]

    app = ent("APPLICATION_CONTEXT('automotive design')")
    ent(f"APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',2000,#{app})")
    pc = ent(f"PRODUCT_CONTEXT('',#{app},'mechanical')")
    prod = ent(f"PRODUCT('{name}','{name}','',(#{pc}))")
    pdf = ent(f"PRODUCT_DEFINITION_FORMATION('','',#{prod})")
    pdc = ent(f"PRODUCT_DEFINITION_CONTEXT('part definition',#{app},'design')")
    pd = ent(f"PRODUCT_DEFINITION('design','',#{pdf},#{pdc})")
    pds = ent(f"PRODUCT_DEFINITION_SHAPE('','',#{pd})")
    lu = ent("(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.))")
    au = ent("(NAMED_UNIT(*)PLANE_ANGLE_UNIT()SI_UNIT($,.RADIAN.))")
    su = ent("(NAMED_UNIT(*)SI_UNIT($,.STERADIAN.)SOLID_ANGLE_UNIT())")
    unc = ent(f"UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-06),#{lu},'distance_accuracy_value','')")
    ctx = ent(f"(GEOMETRIC_REPRESENTATION_CONTEXT(3)GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT((#{unc}))"
              f"GLOBAL_UNIT_ASSIGNED_CONTEXT((#{lu},#{au},#{su}))REPRESENTATION_CONTEXT('',''))")
    pts = [ent(f"CARTESIAN_POINT('',({_f(x)},{_f(y)},{_f(z)}))") for x, y, z in verts]
    vps = [ent(f"VERTEX_POINT('',#{p})") for p in pts]
    edges: dict[tuple[int, int], int] = {}

    def edge(a: int, b: int) -> tuple[int, bool]:
        key = (min(a, b), max(a, b))
        if key not in edges:
            (x0, y0, z0), (x1, y1, z1) = verts[key[0]], verts[key[1]]
            dx, dy, dz = x1 - x0, y1 - y0, z1 - z0
            ln = math.sqrt(dx * dx + dy * dy + dz * dz) or 1.0
            dr = ent(f"DIRECTION('',({_f(dx / ln)},{_f(dy / ln)},{_f(dz / ln)}))")
            vec = ent(f"VECTOR('',#{dr},{_f(ln)})")
            line = ent(f"LINE('',#{pts[key[0]]},#{vec})")
            edges[key] = ent(f"EDGE_CURVE('',#{vps[key[0]]},#{vps[key[1]]},#{line},.T.)")
        return edges[key], a == key[0]

    faces = []
    for a, b, c in tris:
        oes = []
        for p, q in ((a, b), (b, c), (c, a)):
            e, fwd = edge(p, q)
            oes.append(ent(f"ORIENTED_EDGE('',*,*,#{e},{'.T.' if fwd else '.F.'})"))
        loop = ent(f"EDGE_LOOP('',(#{oes[0]},#{oes[1]},#{oes[2]}))")
        bound = ent(f"FACE_OUTER_BOUND('',#{loop},.T.)")
        (x0, y0, z0), (x1, y1, z1), (x2, y2, z2) = verts[a], verts[b], verts[c]
        ux, uy, uz = x1 - x0, y1 - y0, z1 - z0
        vx, vy, vz = x2 - x0, y2 - y0, z2 - z0
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        nl = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
        ul = math.sqrt(ux * ux + uy * uy + uz * uz) or 1.0
        nd = ent(f"DIRECTION('',({_f(nx / nl)},{_f(ny / nl)},{_f(nz / nl)}))")
        rd = ent(f"DIRECTION('',({_f(ux / ul)},{_f(uy / ul)},{_f(uz / ul)}))")
        ax = ent(f"AXIS2_PLACEMENT_3D('',#{pts[a]},#{nd},#{rd})")
        pl = ent(f"PLANE('',#{ax})")
        faces.append(ent(f"ADVANCED_FACE('',(#{bound}),#{pl},.T.)"))
    shell = ent(f"CLOSED_SHELL('',({','.join(f'#{f}' for f in faces)}))")
    solid = ent(f"MANIFOLD_SOLID_BREP('{name}',#{shell})")
    rep = ent(f"ADVANCED_BREP_SHAPE_REPRESENTATION('',(#{solid}),#{ctx})")
    ent(f"SHAPE_DEFINITION_REPRESENTATION(#{pds},#{rep})")
    head = ("ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('synthetic faceted mesh'),'2;1');\n"
            f"FILE_NAME('{path.name}','2026-01-01T00:00:00',(''),(''),'perf_load','perf_load','');\n"
            "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));\nENDSEC;\nDATA;\n")
    path.write_text(head + "\n".join(out) + "\nENDSEC;\nEND-ISO-10303-21;\n", encoding="ascii")


# ---------- the load ----------

def _synth(index: int, seed: int, out: str) -> dict:
    from testbench.synth import generate_one

    t = generate_one(index, seed, out)
    return {"index": index, "truth": t}


def hooked_copy(src: Path, dest: Path, action: str) -> None:
    """A copy of a STEP file that asks the worker to crash / hang (MFGR_TEST_HOOKS=1 only)."""
    text = src.read_text(encoding="utf-8", errors="replace")
    dest.write_text(text.replace("HEADER;", f"HEADER;\n/* MFGR_TEST_HOOK={action} */", 1), encoding="utf-8")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=1000)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--faceted", type=int, default=5, help="heavy faceted meshes (10-20k facets)")
    ap.add_argument("--no-hooks", action="store_true", help="leave out the crash and hang fixtures")
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args(argv)
    out = Path(a.out)
    parts_dir = out / "parts"
    parts_dir.mkdir(parents=True, exist_ok=True)
    hooks = [] if a.no_hooks else ["crash:sectioning", "hang:projecting views"]
    n_synth = a.n - a.faceted - len(hooks)
    t0 = time.time()
    from testbench.pool import run_all

    manifest = []
    done = 0
    for r in run_all(_synth, [(i, a.seed, str(out / "synth")) for i in range(n_synth)], a.workers):
        t = r["truth"]
        pi = t["part_input"]
        src = out / "synth" / "parts" / t["step_file"]
        pn = f"PERF-{r['index']:04d}"
        dest = parts_dir / f"{pn}.step"
        dest.write_bytes(src.read_bytes())
        manifest.append({"file": str(dest), "part_number": pn, "description": pi["description"],
                         "material": pi["material"], "quantity": pi["quantity"], "finish": pi.get("finish"),
                         "kind": t["family"], "project": ["ALPHA", "BETA", "GAMMA", "DELTA"][r["index"] % 4]})
        done += 1
        if done % 100 == 0:
            print(f"{done}/{n_synth} synthetic parts", flush=True)
    manifest.sort(key=lambda m: m["part_number"])
    for k in range(a.faceted):
        facets = 10000 + (10000 * k) // max(1, a.faceted - 1) if a.faceted > 1 else 15000
        nu = 100
        nv = max(10, facets // (2 * nu))
        verts, tris = torus_mesh(40.0 + 5 * k, 12.0 + k, nu, nv)
        pn = f"PERF-MESH-{k:02d}"
        dest = parts_dir / f"{pn}.step"
        write_mesh_step(dest, verts, tris, pn)
        manifest.append({"file": str(dest), "part_number": pn, "description": f"Faceted mesh {len(tris)} facets",
                         "material": "AL6061-T6", "quantity": 5, "finish": None, "kind": "faceted",
                         "project": "MESH"})
        print(f"{pn}: {len(tris)} facets", flush=True)
    if hooks and manifest:
        src = Path(manifest[0]["file"])
        for h in hooks:
            pn = f"PERF-HOOK-{h.split(':')[0].upper()}"
            dest = parts_dir / f"{pn}.step"
            hooked_copy(src, dest, h.split(" ")[0])  # "hang:projecting" matches the stage "projecting views"
            manifest.append({"file": str(dest), "part_number": pn, "description": f"Test hook: {h}",
                             "material": "AL6061-T6", "quantity": 1, "finish": None, "kind": "hook",
                             "project": "HOOK", "hook": h})
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1))
    print(f"{len(manifest)} parts in {time.time() - t0:.0f} s -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
