"""Ground-truth helpers shared by every part family.

The truth is computed from the generator's parameters, never measured from the
model, so re-measuring the STEP (``validate.py``) is an independent check.

Conventions (also documented in docs/TESTBENCH.md):
- ``axis`` on a hole/pocket/slot is the access direction: the outward normal of
  the face the tool enters from. Through holes use the +Z/+X/... side.
- Expected characteristics are one per inspected dimension per feature instance
  plus the three overall envelope dimensions. Chamfers are covered by a general
  note and produce no characteristic.
- Drawing-required dimensions are the distinct (label, nominal) pairs of the
  expected characteristics.
"""

from __future__ import annotations

import math
from collections import Counter

AXES = {
    "+X": (1.0, 0.0, 0.0), "-X": (-1.0, 0.0, 0.0),
    "+Y": (0.0, 1.0, 0.0), "-Y": (0.0, -1.0, 0.0),
    "+Z": (0.0, 0.0, 1.0), "-Z": (0.0, 0.0, -1.0),
}


def r3(v: float) -> float:
    return round(float(v), 4)


def vec(t) -> dict:
    return {"x": r3(t[0]), "y": r3(t[1]), "z": r3(t[2])}


def axis_label(a) -> str:
    """Name of the closest principal direction, e.g. (0,0,1) -> '+Z'."""
    best, lab = -2.0, "+Z"
    for k, v in AXES.items():
        d = a[0] * v[0] + a[1] * v[1] + a[2] * v[2]
        if d > best:
            best, lab = d, k
    return lab


class FeatureList:
    def __init__(self) -> None:
        self.items: list[dict] = []

    def add(self, kind: str, params: dict, axis=None, location=None, removed_mm3: float = 0.0,
            group: str | None = None) -> str:
        fid = f"T{len(self.items) + 1:03d}"
        self.items.append({
            "id": fid,
            "kind": kind,
            "params": {k: (r3(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v)
                       for k, v in params.items()},
            "axis": vec(axis) if axis is not None else None,
            "location": vec(location) if location is not None else None,
            "removed_mm3": r3(removed_mm3),
            "group": group,
        })
        return fid

    def counts(self) -> dict[str, int]:
        return dict(sorted(Counter(f["kind"] for f in self.items).items()))


def _fmt(v: float) -> str:
    return f"{v:.2f}"


def characteristics(features: list[dict], bbox_size: tuple[float, float, float]) -> list[dict]:
    out: list[dict] = []

    def add(fid, label, nominal, unit="mm", alternates=()):
        c = {"feature_id": fid, "label": label, "nominal": r3(nominal), "unit": unit,
             "description": f"{label} {_fmt(nominal)}" if unit == "mm" else f"{label} {nominal:g} deg"}
        alts = sorted({r3(a) for a in alternates if abs(a - nominal) > 1e-6})
        if alts:
            c["alternates"] = alts  # equally valid ways to dimension it (e.g. shoulder position from an end)
        out.append(c)

    for name, v in zip(("Overall length X", "Overall width Y", "Overall height Z"), bbox_size):
        add(None, name, v)
    for f in features:
        k, p, fid = f["kind"], f["params"], f["id"]
        if k == "through_hole":
            add(fid, "Hole dia", p["diameter"])
        elif k == "blind_hole":
            add(fid, "Hole dia", p["diameter"])
            add(fid, "Hole depth", p["depth"])
        elif k == "counterbore":
            add(fid, "Hole dia", p["diameter"])
            add(fid, "Counterbore dia", p["cb_diameter"])
            add(fid, "Counterbore depth", p["cb_depth"])
        elif k == "pocket":
            add(fid, "Pocket length", p["length"])
            add(fid, "Pocket width", p["width"])
            add(fid, "Pocket depth", p["depth"])
        elif k == "slot":
            add(fid, "Keyway width", p["width"])
            add(fid, "Keyway depth", p["depth"])
            add(fid, "Keyway length", p["length"])
        elif k == "turned_diameter":
            add(fid, "Turned dia", p["diameter"])
            # Derive axis index from feature axis to pick correct bbox component
            ax = f.get("axis") or {"x": 0.0, "y": 0.0, "z": 1.0}
            ax_vec = (ax["x"], ax["y"], ax["z"])
            ax_label = axis_label(ax_vec)
            ax_idx = {"+X": 0, "-X": 0, "+Y": 1, "-Y": 1, "+Z": 2, "-Z": 2}[ax_label]
            start_key = f"{ax_label[1].lower()}_start"
            end_key = f"{ax_label[1].lower()}_end"
            if end_key in p:
                alt = (p[end_key], bbox_size[ax_idx] - p.get(start_key, 0.0))
            else:
                alt = ()
            add(fid, "Turned length", p["length"], alternates=alt)
        elif k == "bend":
            add(fid, "Bend angle", p["angle"], unit="deg")
    return out


def drawing_dims(chars: list[dict]) -> list[dict]:
    seen, out = set(), []
    for c in chars:
        key = (c["label"], c["nominal"], c["unit"])
        if key not in seen:
            seen.add(key)
            out.append({"label": c["label"], "nominal": c["nominal"], "unit": c["unit"],
                        **({"alternates": c["alternates"]} if c.get("alternates") else {})})
    return out


def line_key(radius: float, point, direction) -> tuple:
    """Identity of a cylinder: radius + its axis line (canonical direction, foot point)."""
    dx, dy, dz = direction
    n = math.sqrt(dx * dx + dy * dy + dz * dz)
    if n < 1e-9:
        raise ValueError("degenerate axis direction: zero norm")
    dx, dy, dz = dx / n, dy / n, dz / n
    lead = next((v for v in (dx, dy, dz) if abs(v) > 1e-6), None)
    if lead is None:
        raise ValueError("degenerate axis direction: no dominant component")
    if lead < 0:
        dx, dy, dz = -dx, -dy, -dz
    px, py, pz = point
    t = px * dx + py * dy + pz * dz
    foot = (px - t * dx, py - t * dy, pz - t * dz)
    return ((round(radius, 3),) + tuple(round(v, 3) + 0.0 for v in foot)
            + tuple(round(v, 3) + 0.0 for v in (dx, dy, dz)))


def cylinders_from_features(features: list[dict]) -> list[dict]:
    """Expected cylindrical surfaces (radius -> distinct axis lines), derived from the
    feature parameters. Coaxial holes of equal radius share one line."""
    lines = set()
    for f in features:
        k, p = f["kind"], f["params"]
        if k == "turned_diameter":
            lines.add(line_key(p["diameter"] / 2, (0, 0, 0), (0, 0, 1)))
            continue
        loc = f["location"] and (f["location"]["x"], f["location"]["y"], f["location"]["z"])
        ax = f["axis"] and (f["axis"]["x"], f["axis"]["y"], f["axis"]["z"])
        if loc is None or ax is None:
            continue
        if k in ("through_hole", "blind_hole"):
            lines.add(line_key(p["diameter"] / 2, loc, ax))
        elif k == "counterbore":
            lines.add(line_key(p["diameter"] / 2, loc, ax))
            lines.add(line_key(p["cb_diameter"] / 2, loc, ax))
        elif k == "pocket":
            rc = p.get("corner_radius", 0.0)
            hx, hy = p["length"] / 2 - rc, p["width"] / 2 - rc
            for sx in (-1, 1):
                for sy in (-1, 1):
                    lines.add(line_key(rc, (loc[0] + sx * hx, loc[1] + sy * hy, 0), ax))
        elif k == "bend":
            lines.add(line_key(p["inner_radius"], loc, ax))
            lines.add(line_key(p["inner_radius"] + p["thickness"], loc, ax))
    c = Counter(k[0] for k in lines)
    return [{"radius": r, "count": n} for r, n in sorted(c.items())]


def cyl_checks(entries: list[tuple[float, int]]) -> list[dict]:
    """entries: (radius, number of distinct cylinder axis-lines with that radius)."""
    c: Counter = Counter()
    for r, n in entries:
        c[round(r, 3)] += n
    return [{"radius": r, "count": n} for r, n in sorted(c.items())]


def box_mm3(l, w, h) -> float:
    return l * w * h


def cyl_mm3(d, h) -> float:
    return math.pi * (d / 2) ** 2 * h


def rounded_rect_mm2(a, b, rc) -> float:
    return a * b - (4 - math.pi) * rc * rc


def revolved_polygon_mm3(pts: list[tuple[float, float]]) -> float:
    """Exact volume of a closed (r, z) polygon revolved 360 deg about Z (frustum sum)."""
    n = len(pts)
    for i in range(n):
        r0, z0 = pts[i]
        r1, z1 = pts[(i + 1) % n]
        if r0 < 0 or r1 < 0:
            raise ValueError(f"negative radius in profile: r={r0} or r={r1}")
        if abs(r0 - r1) < 1e-12 and abs(z0 - z1) < 1e-12:
            raise ValueError("duplicate vertex: zero-length degenerate edge")
    v = 0.0
    for i in range(n):
        r0, z0 = pts[i]
        r1, z1 = pts[(i + 1) % n]
        v += (r0 * r0 + r0 * r1 + r1 * r1) * (z1 - z0)
    return abs(v) * math.pi / 3.0


def keyway_area_mm2(R, w, d) -> float:
    """Cross-section of a flat-bottom keyway of width w cut depth d (from the top of
    a shaft of radius R): disk region with |x| < w/2 and y > R - d."""
    a = w / 2
    if d <= 0:
        raise ValueError(f"depth must be positive, got d={d}")
    if a >= R:
        if a == R:
            return 0.0
        raise ValueError(f"keyway half-width a={a} exceeds or equals shaft radius R={R}")
    return a * math.sqrt(R * R - a * a) + R * R * math.asin(a / R) - 2 * a * (R - d)
