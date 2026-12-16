"""Re-measure a generated STEP and compare it with its ground truth.

The truth is analytic (from the generator's parameters); this reads the STEP
back through OCCT and checks body count, exact bounding box, volume and the set
of cylindrical surfaces (radius + axis line), which pins down every hole, bore,
turned diameter, pocket corner and bend.
"""

from __future__ import annotations

from collections import Counter

from .truth import line_key

# Resolved lazily so this module imports without build123d/OCCT present, and so
# callers/tests can patch ``testbench.synth.validate.import_step`` directly.
import_step = None


def _load_import_step():
    """Return the STEP importer, importing build123d on first real use."""
    global import_step
    if import_step is None:
        from build123d import import_step as _imp
        import_step = _imp
    return import_step


def _occ_bbox(shape) -> tuple[list[float], list[float]]:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape.wrapped, box, False, False)
    a, b = box.CornerMin(), box.CornerMax()
    return [a.X(), a.Y(), a.Z()], [b.X(), b.Y(), b.Z()]


def cylinder_signature(shape) -> Counter:
    """Counter of radius -> number of distinct cylinder axis-lines with that radius."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Cylinder

    lines = set()
    for f in shape.faces():
        s = BRepAdaptor_Surface(f.wrapped)
        if s.GetType() != GeomAbs_Cylinder:
            continue
        c = s.Cylinder()
        ax = c.Axis()
        d, p = ax.Direction(), ax.Location()
        lines.add(line_key(c.Radius(), (p.X(), p.Y(), p.Z()), (d.X(), d.Y(), d.Z())))
    return Counter(k[0] for k in lines)


def measure(step_path: str) -> dict:
    shape = _load_import_step()(step_path)
    faces = shape.faces()
    if not faces:
        # REM-OT-2585: an empty/faceless shape has a void bounding box, so the
        # corners would be meaningless numbers. Fail loudly instead.
        raise ValueError("empty shape")
    mn, mx = _occ_bbox(shape)
    solids = shape.solids()
    return {
        "bodies": len(solids),
        "bbox_min": mn,
        "bbox_max": mx,
        "volume_mm3": sum(s.volume for s in solids),
        "faces": len(faces),
        "cylinders": dict(cylinder_signature(shape)),
    }


def _cyl_map(entries) -> dict[str, int]:
    """Normalize (radius, count) pairs into one string-keyed, aggregated map.

    Duplicate radii are summed (never last-wins) and every key is a string, so
    the truth side and the measured side are directly comparable and
    JSON-serializable.
    """
    out: dict[str, int] = {}
    for r, n in entries:
        key = str(round(float(r), 3))
        out[key] = out.get(key, 0) + int(n)
    return out


def compare(truth: dict, m: dict, bbox_tol: float = 0.01, vol_rel: float = 1e-5) -> list[dict]:
    checks = []

    def chk(name, expected, measured, ok):
        checks.append({"name": name, "expected": expected, "measured": measured, "ok": bool(ok)})

    chk("bodies", truth["bodies"], m["bodies"], truth["bodies"] == m["bodies"])
    for i, ax in enumerate("xyz"):
        for which, key in (("min", "bbox_min"), ("max", "bbox_max")):
            e = truth["bbox"][which][i]
            g = m[key][i]
            chk(f"bbox_{which}_{ax}", e, round(g, 4), abs(e - g) <= bbox_tol)
    ev, gv = truth["volume_mm3"], m["volume_mm3"]
    chk("volume_mm3", ev, round(gv, 3), abs(ev - gv) <= max(vol_rel * ev, 0.05))
    if "face_count" in truth:
        chk("faces", truth["face_count"], m["faces"], truth["face_count"] == m["faces"])
    exp = _cyl_map((c["radius"], c["count"]) for c in truth["measure_checks"]["cylinders"])
    got = _cyl_map((r, n) for r, n in m["cylinders"].items())
    chk("cylinders", exp, got, exp == got)
    return checks


def validate_part(step_path: str, truth: dict) -> dict:
    try:
        # REM-OT-2586: only the STEP import / OCCT read is guarded. An unreadable
        # or empty file is a generator failure; validator-internal faults (truth
        # shape KeyErrors, geometry math TypeErrors) must propagate rather than
        # be relabelled as generator failures.
        m = measure(step_path)
    except Exception as e:
        return {"part_id": truth["part_id"], "ok": False, "error": f"{type(e).__name__}: {e}",
                "error_kind": "generator", "checks": []}
    checks = compare(truth, m)
    return {"part_id": truth["part_id"], "ok": all(c["ok"] for c in checks), "checks": checks,
            "measured": {k: v for k, v in m.items() if k != "cylinders"}
            | {"cylinders": _cyl_map((r, n) for r, n in m["cylinders"].items())}}
