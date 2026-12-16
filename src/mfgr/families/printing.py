"""Printed parts done properly: the print spec, structural checks and the test plan.

A printed part's drawing and traveler must say how it is printed, not only what shape it
is: printer, process, material and grade, nozzle, layer height, walls, top and bottom
layers, infill, build orientation, supports and post-processing. Each field comes from,
in order:

1. the part's own spec (``PartInput.print_spec``: the meta file's ``print`` block, or the
   submission form);
2. the shop's default for the material (``ShopConfig.printing.defaults``);
3. a built-in starting point for common materials (:data:`BUILTIN_DEFAULTS`), which the
   approver confirms once;
4. drafted from the model (build orientation: the part lies flat, its smallest size up).

A **real question** is asked only when something structural is missing: a load-bearing
part with no stated load direction, build orientation or design load.

Structural parts (``structural: true``, a carbon-fibre filled nylon, or a declared load)
get the layer check: a print is weakest across its layers, so a load along the build
axis (z-tension) is raised for the engineer to re-orient or accept. They also get a
first-article proof-load test (or a coupon test when no design load is given) and a lot
sampling plan: the first part of every lot and one in every ``sample_every`` after it.

Entry points: :func:`resolve`, :func:`settings_text`, :func:`drawing_note`,
:func:`proof_text`.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from mfgr.model import PartGeometry, PartInput, PrintDefault, Printer, PrintShop, PrintSpec, ShopConfig

#: the spec fields that describe the print (``sources`` names these)
SETTING_FIELDS = ("printer", "process", "material", "grade", "nozzle_mm", "layer_mm", "walls", "top_layers",
                  "bottom_layers", "infill_pct", "infill_pattern", "orientation", "supports", "post")


def _d(material: str, density: float, **kw) -> PrintDefault:
    return PrintDefault(material=material, density_g_cm3=density, spec=PrintSpec(**kw))


_FDM = dict(process="FDM", nozzle_mm=0.4, layer_mm=0.2, supports="build plate only", infill_pattern="gyroid")
_CF = dict(_FDM, walls=4, top_layers=5, bottom_layers=5, infill_pct=40.0)

#: generic starting points for common print materials (no shop's data): a draft that uses
#: one asks the approver to confirm it, or to add the shop's own default for the material
BUILTIN_DEFAULTS: list[PrintDefault] = [
    _d("PLA", 1.24, **_FDM, walls=3, top_layers=4, bottom_layers=4, infill_pct=20.0),
    _d("PETG", 1.27, **_FDM, walls=3, top_layers=4, bottom_layers=4, infill_pct=25.0),
    _d("ASA", 1.07, **_FDM, walls=3, top_layers=4, bottom_layers=4, infill_pct=25.0),
    _d("ABS", 1.04, **_FDM, walls=3, top_layers=4, bottom_layers=4, infill_pct=25.0),
    _d("TPU", 1.21, **dict(_FDM, supports="none"), walls=2, top_layers=3, bottom_layers=3, infill_pct=15.0),
    _d("PA12-CF", 1.15, **_CF),
    _d("PA6-CF", 1.20, **_CF),
    _d("PA-CF", 1.18, **_CF),
    _d("CF-nylon", 1.18, **_CF),
    _d("nylon-CF", 1.18, **_CF),
    _d("PA12", 1.01, process="SLS", layer_mm=0.1, supports="none (powder bed)"),
]

#: carbon-fibre filled nylons: load-bearing by intent
_CF_NYLON = re.compile(r"\b(?:pa\s?(?:6|11|12)?\s?cf|cf\s?(?:nylon|pa\s?(?:6|11|12)?)|nylon\s?cf|"
                       r"carbon\s?fib(?:re|er)\s?(?:filled\s)?(?:nylon|pa))\b")

#: a load this far (degrees) or more out of the layer plane pulls the layers apart
Z_TENSION_DEG = 45.0
#: below this the load is along the layers; between the two, part of it is across them
ALONG_LAYERS_DEG = 15.0

AXIS_VEC = {"x": (1.0, 0.0, 0.0), "y": (0.0, 1.0, 0.0), "z": (0.0, 0.0, 1.0)}

#: powder-bed additive processes (no nozzle, no walls/infill in the FDM sense)
POWDER_BED_PROCESSES: frozenset[str] = frozenset({"SLS", "MJF"})


def _norm(text: str | None) -> str:
    return " " + re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip() + " "


def _precompute_default_keys(defaults: list[PrintDefault]) -> list[tuple[str, str, PrintDefault]]:
    """Precompute (norm_material, compact_key, default) for each entry."""
    out: list[tuple[str, str, PrintDefault]] = []
    for d in defaults:
        nm = _norm(d.material).strip()
        compact = "".join(nm.split())
        out.append((nm, compact, d))
    return out


_DEFAULT_KEYS_CACHE: dict[int, list[tuple[str, str, PrintDefault]]] = {}


def _get_default_keys(defaults: list[PrintDefault]) -> list[tuple[str, str, PrintDefault]]:
    """Return cached precomputed keys for the given defaults list (keyed by id)."""
    key = id(defaults)
    cached = _DEFAULT_KEYS_CACHE.get(key)
    if cached is not None:
        return cached
    computed = _precompute_default_keys(defaults)
    _DEFAULT_KEYS_CACHE[key] = computed
    return computed


def match_default(material: str | None, defaults: list[PrintDefault]) -> PrintDefault | None:
    """The default whose material word the part's material names (whole words; the longest
    word wins, so "PA12-CF" takes the carbon-fibre default, not plain PA12)."""
    t = _norm(material)
    words = t.split()
    # a material written without its separator ("pa12cf", "cfnylon") matches too: compare the
    # compact key with single words and with runs of two or three words joined
    runs = {"".join(words[i:j]) for i in range(len(words)) for j in range(i + 1, min(len(words), i + 3) + 1)}
    precomputed = _get_default_keys(defaults)
    hits = [d for nm, compact, d in precomputed
            if nm and (nm in t or compact in runs)]
    return max(hits, key=lambda d: len(_norm(d.material))) if hits else None


def cf_nylon(material: str | None) -> bool:
    return bool(_CF_NYLON.search(_norm(material)))


def axis_vec(axis: str) -> tuple[float, float, float]:
    """'+z' / '-x' / 'y' as a unit vector."""
    a = axis.strip().lower()
    sign = -1.0 if a.startswith("-") else 1.0
    key = a.lstrip("+-")
    if key not in AXIS_VEC:
        raise ValueError(f"Unknown orientation axis: {axis!r}")
    v = AXIS_VEC[key]
    return (sign * v[0], sign * v[1], sign * v[2])


def load_vec(d: str | tuple[float, float, float] | list | None) -> tuple[float, float, float] | None:
    """The load direction as a unit vector (sign does not matter for the layer check), None
    when it is not given or cannot be read."""
    if d is None:
        return None
    if isinstance(d, str):
        a = d.strip().lower()
        return axis_vec(a) if a.lstrip("+-") in AXIS_VEC else None
    try:
        x, y, z = (float(c) for c in d)
    except (TypeError, ValueError):
        return None
    n = math.sqrt(x * x + y * y + z * z)
    return (x / n, y / n, z / n) if n > 0 else None


def load_name(d) -> str:
    if isinstance(d, str):
        return d.strip().upper().lstrip("+")
    v = load_vec(d)
    return "(" + ", ".join(f"{c:.2f}" for c in v) + ")" if v else "?"


def out_of_layer_deg(load, orientation: str) -> float | None:
    """The angle (degrees) between the load and the layer plane: 0 == along the layers,
    90 == straight across them (z-tension)."""
    v = load_vec(load)
    if v is None:
        return None
    u = axis_vec(orientation)
    c = abs(v[0] * u[0] + v[1] * u[1] + v[2] * u[2])
    return math.degrees(math.asin(min(1.0, c)))


#: wall thickness threshold (mm) below which FDM parts print with 100% solid perimeters/walls
THIN_WALL_SOLID_MM = 2.5


def _feature_flat_orientation(geo: PartGeometry) -> str | None:
    """Fallback largest-flat-face build orientation from recognised planar_face features
    when geo.largest_flat_axis was not populated (e.g. legacy or mock PartGeometry)."""
    from mfgr.model import FeatureKind as K

    best_area = 0.0
    best_axis: str | None = None
    for f in geo.features:
        if f.kind != K.planar_face or f.axis is None:
            continue
        area = float(f.params.get("area", 0.0) or 0.0)
        if area <= best_area:
            continue
        vec = (f.axis.x, f.axis.y, f.axis.z)
        k = max(range(3), key=lambda i: abs(vec[i]))
        if abs(vec[k]) < 0.99:
            continue
        # Outward face normal pointing down sits on build plate -> build-up axis is opposite normal
        sgn = "+" if vec[k] < 0 else "-"
        best_area = area
        best_axis = sgn + "xyz"[k]
    return best_axis


def flat_orientation(geo: PartGeometry) -> str:
    """The build orientation a part with none stated is drafted in: prefer placing the
    largest flat mounting/flange face on the build plate (Z = 0); fall back to lying flat
    with the smallest envelope extent up."""
    if geo.largest_flat_axis:
        return geo.largest_flat_axis
    by_feat = _feature_flat_orientation(geo)
    if by_feat:
        return by_feat
    s = geo.bbox.size
    return "+" + "xyz"[min(range(3), key=lambda k: s[k])]


def _effective_wall_mm(geo: PartGeometry) -> float | None:
    """Estimate the characteristic wall thickness of a printed part (mm)."""
    from .geometry import panel_thickness

    if geo.is_planar_constant_thickness:
        return panel_thickness(geo)
    if geo.volume_mm3 > 0 and geo.surface_area_mm2 > 0:
        return 2.0 * geo.volume_mm3 / geo.surface_area_mm2
    t = panel_thickness(geo)
    return t if t > 0 else None


@dataclass
class Resolved:
    spec: PrintSpec
    structural: bool
    why_structural: str
    questions: list[str] = field(default_factory=list)
    confirmations: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    density_g_cm3: float | None = None
    printer: Printer | None = None
    proof_factor: float = 1.5
    sample_every: int = 25


def printing(shop: ShopConfig | None) -> PrintShop:
    return (shop.printing if shop is not None else None) or PrintShop()


def resolve(part: PartInput, geo: PartGeometry, shop: ShopConfig | None,
            slicer_min: float | None = None) -> Resolved:
    """The print spec of ``part`` with each field's source, and what the engineer must
    answer or confirm. ``slicer_min``: an imported slicer time for the part (the part's own
    ``slicer_min`` wins)."""
    ps = printing(shop)
    own = part.print_spec or PrintSpec()
    vals: dict = {}
    src: dict[str, str] = {}
    for f in SETTING_FIELDS:
        v = getattr(own, f)
        if v not in (None, [], ""):
            vals[f] = v
            src[f] = "part"
    material = vals.get("material") or (part.material or "").strip() or None
    if material and "material" not in vals:
        vals["material"] = material
        src["material"] = "part material"
    questions: list[str] = []
    confirmations: list[str] = []
    notes: list[str] = []
    shop_def = match_default(material, ps.defaults)
    builtin = None if shop_def else match_default(material, BUILTIN_DEFAULTS)
    used_builtin: list[str] = []
    for d, label in ((shop_def, "shop default"), (builtin, "built-in default")):
        if d is None:
            continue
        for f in SETTING_FIELDS:
            v = getattr(d.spec, f)
            if f not in vals and v not in (None, [], ""):
                vals[f] = v
                src[f] = f"{label} ({d.material})"
                if label == "built-in default":
                    used_builtin.append(f)
    if used_builtin and builtin is not None:
        confirmations.append(f"Print settings from the built-in starting point for {builtin.material} "
                             f"({', '.join(_LABEL.get(f, f) for f in used_builtin)}): confirm them, or add the "
                             f"shop's own {builtin.material} default on the Shop page")
    if material and shop_def is None and builtin is None:
        notes.append(f"No print default for '{material}': only the settings the part states are on the sheet")
    # printer: stated, else the default's, else the shop's first printer of the process
    printer = None
    if vals.get("printer"):
        printer = next((p for p in ps.printers if p.id == vals["printer"]), None)
    else:
        proc = vals.get("process", "FDM")
        printer = next((p for p in ps.printers if p.process == proc), None)
        if printer is not None:
            vals["printer"] = printer.id
            src["printer"] = "shop printer"
    if printer is not None and "process" not in vals:
        vals["process"] = printer.process
        src["process"] = "shop printer"
    if printer is not None and printer.nozzle_mm and vals.get("process", "FDM") == "FDM" \
            and src.get("nozzle_mm", "").startswith(("shop default", "built-in")) \
            and abs(printer.nozzle_mm - float(vals.get("nozzle_mm") or 0)) > 1e-6:
        vals["nozzle_mm"] = printer.nozzle_mm
        src["nozzle_mm"] = f"printer {printer.id}"
    if vals.get("process") in POWDER_BED_PROCESSES:
        for f in ("nozzle_mm", "walls", "top_layers", "bottom_layers", "infill_pct", "infill_pattern"):
            if src.get(f, "").startswith(("shop default", "built-in")):
                vals.pop(f, None)
                src.pop(f, None)
        if "supports" not in vals:
            vals["supports"] = "none (powder bed)"
            src["supports"] = "process"
    if "orientation" not in vals:
        vals["orientation"] = flat_orientation(geo)
        if geo.largest_flat_axis or _feature_flat_orientation(geo):
            src["orientation"] = "drafted (largest flat mounting face on build plate)"
        else:
            src["orientation"] = "drafted (lies flat, smallest size up)"
    # Shell/wall-aware infill for thin FDM parts (<= 2.5 mm walls/covers): solid perimeters
    # fill the cross-section completely, so arbitrary sparse infill (e.g. 25%) is nonsensical.
    if vals.get("process", "FDM") == "FDM" and src.get("infill_pct") != "part":
        wall_t = _effective_wall_mm(geo)
        if wall_t is not None and 0.0 < wall_t <= THIN_WALL_SOLID_MM + 1e-6:
            vals["infill_pct"] = 100.0
            src["infill_pct"] = f"drafted (thin wall {wall_t:.2f} mm <= {THIN_WALL_SOLID_MM:g} mm: solid perimeters)"
            if src.get("infill_pattern") != "part":
                vals["infill_pattern"] = "solid perimeters"
                src["infill_pattern"] = src["infill_pct"]
    # Overhang-aware supports: when geometry analysis proves zero/negligible overhangs in the
    # drafted build orientation, avoid unnecessary supports and support-removal operations.
    if (vals.get("process", "FDM") == "FDM" and src.get("supports") != "part"
            and geo.needs_supports is False
            and (geo.largest_flat_axis is None or vals.get("orientation") == geo.largest_flat_axis)):
        vals["supports"] = "none"
        src["supports"] = "drafted (no overhangs requiring supports)"
    # Check build plate / height envelope against the chosen printer
    if printer is not None:
        from .geometry import obb_dims

        p_dims = sorted(obb_dims(geo), reverse=True)
        lim = sorted((float(printer.plate_mm[0]), float(printer.plate_mm[1]),
                      float(printer.max_height_mm or max(printer.plate_mm))), reverse=True)
        if any(d > e + 1e-6 for d, e in zip(p_dims, lim)):
            questions.append(
                f"envelope_exceeded: part OBB ({p_dims[0]:.1f} x {p_dims[1]:.1f} x {p_dims[2]:.1f} mm) exceeds "
                f"printer {printer.id} build volume ({printer.plate_mm[0]:.0f} x {printer.plate_mm[1]:.0f} x "
                f"{(printer.max_height_mm or max(printer.plate_mm)):.0f} mm); split part or assign a larger printer."
            )
    # structural: stated, else a carbon-fibre nylon, else a declared load
    if own.structural is not None:
        structural, why = bool(own.structural), "stated on the part"
    elif cf_nylon(material):
        structural, why = True, f"carbon-fibre filled material ({material})"
    elif own.load_n or own.load_direction is not None:
        structural, why = True, "a load is declared"
    else:
        structural, why = False, ""
    if own.load_direction is not None:
        src["load_direction"] = "part"
    if own.load_n:
        src["load_n"] = "part"
    smin = own.slicer_min if own.slicer_min else slicer_min
    if smin:
        src["slicer_min"] = "part" if own.slicer_min else "slicer times file"
    src["structural"] = why or "not structural"
    spec = PrintSpec(**vals, structural=structural, load_direction=own.load_direction, load_n=own.load_n,
                     slicer_min=smin, bed_max_mm=own.bed_max_mm, orientation_note=own.orientation_note,
                     load_axis_label=own.load_axis_label, proof_note=own.proof_note, sources=src)
    if structural:
        orient = spec.orientation or "+z"
        if not src["orientation"] == "part":
            questions.append(f"Structural printed part ({why}): state the build orientation (the model axis that "
                             f"is up on the plate). Drafted {orient.upper()} up, lying flat; a print is weakest "
                             "across its layers, so the orientation is a design decision here.")
        if own.load_direction is None:
            questions.append(f"Structural printed part ({why}): state the main load direction (model axis X, Y "
                             "or Z) so it can be checked against the build orientation.")
        elif load_vec(own.load_direction) is None:
            questions.append(f"Load direction '{own.load_direction}' is not a model axis (X, Y, Z) or a "
                             "direction vector: restate it.")
        else:
            ang = out_of_layer_deg(own.load_direction, orient)
            if ang is None:
                questions.append(f"Load direction '{own.load_direction}' could not be resolved to an angle "
                                 f"against build orientation {orient.upper()}: restate it.")
                ang = -1.0
            lname = load_name(own.load_direction)
            if ang >= Z_TENSION_DEG:
                questions.append(f"Z-tension: the main load ({lname}) runs across the layers ({ang:.0f} deg out of "
                                 f"the layer plane, build {orient.upper()} up). A print is weakest there: re-orient "
                                 "the part so the load runs along the layers, or accept it with the proof-load "
                                 "test as the evidence.")
            elif ang >= ALONG_LAYERS_DEG:
                notes.append(f"Load {lname} is {ang:.0f} deg out of the layer plane (build {orient.upper()} up): "
                             "part of it pulls across the layers")
            else:
                notes.append(f"Load {lname} runs along the layers (build {orient.upper()} up)")
        if not own.load_n:
            questions.append(f"Structural printed part ({why}): state the design load (N) so the first-article "
                             "proof load can be set. Until then the first article gets a coupon test.")
        defaulted = [_LABEL[f] for f in ("walls", "infill_pct", "top_layers") if src.get(f, "part") != "part"
                     and f in vals]
        if defaulted:
            confirmations.append(f"Structural printed part: {', '.join(defaulted)} come from the material default, "
                                 "not the part: confirm they carry the load")
    if printer is None and ps.printers:
        notes.append(f"Printer '{vals.get('printer')}' is not in the shop's printer list")
    bed = own.bed_max_mm
    if bed is None and printer is not None and printer.plate_mm:
        bed = (printer.plate_mm[0], printer.plate_mm[1], printer.max_height_mm or max(printer.plate_mm))
    if bed is not None:
        pdims = sorted(geo.bbox.size, reverse=True)
        bdims = sorted(bed, reverse=True)
        if any(p > b + 0.5 for p, b in zip(pdims, bdims)):
            notes.append(
                f"Oversize for {bed[0]:g}x{bed[1]:g}x{bed[2]:g} mm build volume "
                f"(part {geo.bbox.size[0]:.1f}x{geo.bbox.size[1]:.1f}x{geo.bbox.size[2]:.1f} mm): "
                "requires segmentation with keyed bonded joints before production printing"
            )
    dens = None
    for d in (shop_def, builtin):
        if d is not None and d.density_g_cm3:
            dens = d.density_g_cm3
            break
    return Resolved(spec=spec, structural=structural, why_structural=why, questions=questions,
                    confirmations=confirmations, notes=notes, density_g_cm3=dens, printer=printer,
                    proof_factor=ps.proof_factor, sample_every=max(1, ps.sample_every))


_LABEL = {"printer": "printer", "process": "process", "material": "material", "grade": "grade",
          "nozzle_mm": "nozzle", "layer_mm": "layer height", "walls": "walls", "top_layers": "top layers",
          "bottom_layers": "bottom layers", "infill_pct": "infill", "infill_pattern": "infill pattern",
          "orientation": "build orientation", "supports": "supports", "post": "post-processing"}


def _g(x: float) -> str:
    return f"{x:g}"


def setting_pairs(spec: PrintSpec) -> list[tuple[str, str]]:
    """(label, value) for every setting the spec has, in reading order."""
    out: list[tuple[str, str]] = []
    if spec.printer:
        out.append(("Printer", spec.printer))
    if spec.process:
        out.append(("Process", spec.process))
    if spec.material:
        out.append(("Material", spec.material + (f" ({spec.grade})" if spec.grade else "")))
    if spec.nozzle_mm:
        out.append(("Nozzle", f"{spec.nozzle_mm:.1f} mm"))
    if spec.layer_mm:
        out.append(("Layer height", f"{spec.layer_mm:.2f} mm"))
    if spec.walls:
        out.append(("Walls", str(spec.walls)))
    if spec.top_layers or spec.bottom_layers:
        out.append(("Top / bottom layers", f"{spec.top_layers or '-'} / {spec.bottom_layers or '-'}"))
    if spec.infill_pct is not None and spec.process in (None, "FDM"):
        out.append(("Infill", f"{_g(spec.infill_pct)}%" + (f" {spec.infill_pattern}" if spec.infill_pattern else "")))
    if spec.orientation_note:
        out.append(("Build orientation", spec.orientation_note))
    elif spec.orientation:
        out.append(("Build orientation", f"{spec.orientation.upper()} up"))
    if spec.supports:
        out.append(("Supports", spec.supports))
    if spec.post:
        out.append(("Post-processing", "; ".join(spec.post)))
    return out


def settings_text(spec: PrintSpec) -> str:
    """The settings on one line, for the print operation."""
    parts = []
    if spec.nozzle_mm:
        parts.append(f"{spec.nozzle_mm:.1f} nozzle")
    if spec.layer_mm:
        parts.append(f"{spec.layer_mm:.2f} layer")
    if spec.walls:
        parts.append(f"{spec.walls} walls")
    if spec.top_layers or spec.bottom_layers:
        parts.append(f"{spec.top_layers or '-'} top / {spec.bottom_layers or '-'} bottom")
    if spec.infill_pct is not None and spec.process in (None, "FDM"):
        parts.append(f"{_g(spec.infill_pct)}% {spec.infill_pattern or ''}".strip() + " infill")
    if spec.orientation:
        parts.append(f"{spec.orientation.upper()} up")
    if spec.supports:
        parts.append(f"supports {spec.supports}")
    return ", ".join(parts)


def drawing_note(spec: PrintSpec, structural: bool, proof: str | None = None) -> str:
    """The print-settings block printed in the sheet's notes (one note, one setting a line)."""
    lines = ["PRINT SETTINGS (MAKE TO THESE):"]
    for k, v in setting_pairs(spec):
        lines.append(f"{k.upper()}: {v.upper()}")
    if structural:
        if spec.load_axis_label:
            lines.append(f"STRUCTURAL: {spec.load_axis_label.upper()}")
        elif spec.load_direction is not None:
            lines.append(f"STRUCTURAL: MAIN LOAD ALONG {load_name(spec.load_direction)}")
        else:
            lines.append("STRUCTURAL: LOAD DIRECTION TO BE STATED")
        if proof:
            lines.append(proof.upper())
    return "\n".join(lines)


def proof_load(r: Resolved) -> float | None:
    return round(r.spec.load_n * r.proof_factor, 1) if r.spec.load_n else None


def proof_text(r: Resolved) -> str:
    """What the first-article test does, in one line (the operation and the sheet)."""
    p = proof_load(r)
    if p is not None:
        lname = load_name(r.spec.load_direction) if r.spec.load_direction is not None else "the load direction"
        return (f"First-article proof-load test: {p:g} N along {lname} ({r.proof_factor:g} x the {r.spec.load_n:g} N "
                f"design load), hold 60 s: no cracks, no layer separation, no permanent set; then 1 part in every "
                f"{r.sample_every} of each lot")
    return ("First-article coupon test: a tensile coupon printed on the same plate with the same settings, pulled "
            "across the layers (Z): record the break load; 1 coupon per plate")


def post_words(spec: PrintSpec | None) -> str:
    return " ".join(spec.post if spec else []).lower()


def anneal_text(spec: PrintSpec | None) -> str | None:
    for p in (spec.post if spec else []):
        if "anneal" in p.lower():
            return p
    return None


def proof_op(routing) -> str | None:
    """The routing's first-article test operation text, if it has one."""
    return next((o.description for o in routing.operations if o.description.startswith("First-article")), None)


def print_note(routing) -> str:
    """The sheet's print-settings note for a printed part's routing."""
    sp = routing.print_spec
    op = proof_op(routing) or ""
    m = re.search(r"(\d+(?:\.\d+)?) N along (\S+)", op)
    if m:
        proof = f"Proof load {m.group(1)} N along {m.group(2)}, hold 60 s: no cracks or layer separation"
    elif sp.proof_note:
        proof = sp.proof_note
    elif "coupon" in op:
        proof = "First article: tensile coupon from each plate, pulled across the layers; record the break load"
    else:
        proof = None
    return drawing_note(sp, bool(sp.structural), proof)
