"""Process families: how a part is made when it is not machined from stock.

The machining rules (mfgr.routing) route milled, turned, sheet-metal and welded parts:
that is the ``machined`` family. Composite and printed parts are made another way, and
routing them as machined parts gives nonsense (sawing and facing a cored sandwich
panel, a weld cell for a laminate). A family names the routing template, the time model
of each step and the process-specific inspection characteristics.

Built-in families (the shop may override any of them, or add its own, in
``ShopConfig.process_families``):

* ``machined``: the machining rules (the default; envelope limits apply);
* ``routed_panel``: cut from a qualified sheet per DXF, seal edges, pot inserts, inspect.
  A multi-body sandwich (skin / core / skin) is one panel;
* ``printed``: print (FDM, SLS or MJF) to a stated print spec, support removal, annealing and
  inserts when the spec asks, a proof-load test for a structural part, inspect
  (mfgr.families.printing);
* ``moulded_shell``: lay-up, cure, trim, inspect, with wall-thickness and tap-test checks;
  a shell modelled as a surface is accepted with a declared thickness;
* ``wound_tube``: filament winding on a mandrel, cure, cut to length, inspect.

``buy`` is a make/buy decision: a bought item gets a receiving-inspection plan and a
source-control / envelope drawing (mfgr.families.plans + mfgr.drawing.special).
``consumable`` gets a lot-traceability receiving plan and a consumable specification sheet.

Entry points: :func:`resolve_family`, :func:`catalogue`, :func:`kinds`.
"""

from __future__ import annotations

import re
from pathlib import Path

from mfgr.model import (BUILTIN_WC_KINDS, FamilyCheck, FamilyStep, Material, PartGeometry, PartInput, ProcessFamily,
                        ShopConfig, WorkCenterKind)

MACHINED = "machined"
BUY = "buy"
CONSUMABLE = "consumable"

# ---------------------------------------------------------------- work-center kinds

#: default time models of the family kinds; a shop's WorkCenterKind of the same id replaces one
BUILTIN_KINDS: dict[str, WorkCenterKind] = {k.id: k for k in (
    WorkCenterKind(id="router", name="CNC router", time_model="per_length", base_min=3.0, rate=1.2, setup_min=15.0,
                   labour_share=0.3),
    WorkCenterKind(id="edge_seal", name="Edge sealing", time_model="per_length", base_min=2.0, rate=1.5,
                   setup_min=5.0),
    WorkCenterKind(id="pot", name="Insert potting", time_model="per_count", base_min=2.0, rate=3.0, setup_min=5.0),
    WorkCenterKind(id="layup", name="Lay-up", time_model="per_area", base_min=10.0, rate=60.0, setup_min=20.0),
    WorkCenterKind(id="cure", name="Cure", time_model="fixed", base_min=240.0, setup_min=10.0, labour_share=0.0,
                   batch_mode=True, cure_batch_capacity=10),
    WorkCenterKind(id="trim", name="Trim and drill", time_model="per_length", base_min=3.0, rate=2.0,
                   setup_min=10.0),
    WorkCenterKind(id="print_fdm", name="FDM printing", time_model="per_mass", base_min=10.0, rate=1500.0,
                   setup_min=10.0, labour_share=0.05),
    WorkCenterKind(id="wind", name="Filament winding", time_model="per_area", base_min=15.0, rate=30.0,
                   setup_min=30.0, labour_share=0.5),
    WorkCenterKind(id="bench", name="Bench work", time_model="fixed", base_min=5.0, setup_min=0.0),
    WorkCenterKind(id="anneal", name="Annealing", time_model="fixed", base_min=120.0, setup_min=10.0,
                   labour_share=0.05, batch_mode=True, cure_batch_capacity=20),
    WorkCenterKind(id="insert", name="Insert fitting", time_model="per_count", base_min=1.0, rate=1.5,
                   setup_min=5.0),
    WorkCenterKind(id="proof_test", name="Proof-load test", time_model="fixed", base_min=20.0, setup_min=15.0),
    WorkCenterKind(id="bond", name="Bonding", time_model="fixed", base_min=10.0, setup_min=5.0),
    WorkCenterKind(id="paint", name="Paint", time_model="per_area", base_min=5.0, rate=20.0, setup_min=10.0),
    WorkCenterKind(id="kit_out", name="Kit out", time_model="fixed", base_min=5.0, setup_min=0.0),
    WorkCenterKind(id="test", name="Test", time_model="fixed", base_min=10.0, setup_min=5.0),
)}

#: a family kind with no work center of its own may run at one of these (in order); an
#: ``outside`` work center only when its name says the process
FALLBACK: dict[str, tuple[str, ...]] = {
    "router": ("mill_3ax",),
    "edge_seal": ("bench", "deburr"),
    "pot": ("bench", "press", "deburr"),
    "trim": ("router", "bench", "deburr"),
    "bench": ("deburr",),
    "layup": ("outside",),
    "cure": ("outside",),
    "print_fdm": ("outside",),
    "wind": ("outside",),
    "anneal": ("cure", "outside"),
    "insert": ("pot", "bench", "press"),
    "proof_test": ("inspect", "bench", "outside"),
}
_OUTSIDE_WORDS = {"layup": ("lay-up", "layup", "laminat", "composite"), "cure": ("cure", "oven", "autoclave"),
                  "print_fdm": ("print", "fdm", "additive"), "wind": ("wind", "filament"),
                  "anneal": ("anneal", "oven", "heat treat"), "proof_test": ("test", "lab")}

# ---------------------------------------------------------------- families

_INSPECT = FamilyStep(kind="inspect", description="Final inspection")
_PACK = FamilyStep(kind="pack", description="Pack")
_TAP = FamilyCheck(description="Tap test: no dry spots, voids or delamination", gauge="tap hammer",
                   what="attribute")

BUILTIN_FAMILIES: dict[str, ProcessFamily] = {f.id: f for f in (
    ProcessFamily(id=MACHINED, name="Machined / fabricated (milled, turned, sheet metal, weldment)", steps=[],
                  machined=True),
    ProcessFamily(
        id="routed_panel", name="Routed panel (cut from a qualified sheet)",
        steps=[FamilyStep(kind="router", description="Route from the qualified sheet{sheet}{per_dxf}: outline, "
                                                     "holes and cut-outs; no facing", makes="all"),
               FamilyStep(kind="edge_seal", description="Seal the cut edges{core}", when="cored"),
               FamilyStep(kind="pot", description="Pot inserts in {inserts} hole(s)", makes="none", when="inserts"),
               _INSPECT, _PACK],
        checks=[FamilyCheck(description="Panel thickness at 4 points", gauge="micrometer", what="thickness",
                            points=4)],
        material_keywords=["sandwich", "core", "gfrp", "cfrp", "g10", "fr4", "fr-4", "skin", "honeycomb",
                           "pvc foam", "laminate sheet"]),
    ProcessFamily(
        id="cored_control_surface", name="Cored control surface (foam-cored composite skin)",
        steps=[FamilyStep(kind="layup", description="Shape foam core and lay up {thickness}composite skins ({area})"),
               FamilyStep(kind="cure", description="Vacuum-bag cure per the laminate specification"),
               FamilyStep(kind="trim", description="Trim edges, seal exposed core and drill hinge/horn bores",
                          makes="all"),
               _INSPECT, _PACK],
        checks=[FamilyCheck(description="Skin thickness at 6 points", gauge="ultrasonic thickness gauge",
                            what="thickness", points=6), _TAP],
        material_keywords=["cored control", "foam-cored", "foam cored", "cored airfoil", "cored wedge",
                           "gfrp-cored", "cfrp-cored", "control surface"]),
    ProcessFamily(
        id="printed", name="3D printed (FDM, SLS, MJF)",
        steps=[FamilyStep(kind="print_fdm", description="Print ({process}){material}{mass}{settings}", makes="all"),
               FamilyStep(kind="bench", description="{cleanup}", when="supports"),
               FamilyStep(kind="anneal", description="{anneal}", when="anneal"),
               FamilyStep(kind="insert", description="Fit inserts in {inserts} hole(s)", when="inserts"),
               FamilyStep(kind="proof_test", description="{proof}", when="structural"),
               _INSPECT, _PACK],
        material_keywords=["fdm", "printed", "petg", "pla", "asa", "abs", "pa12", "pa-12", "nylon", "pa6-cf",
                           "tpu"]),
    ProcessFamily(
        id="moulded_shell", name="Moulded shell (laminated in a mould)",
        steps=[FamilyStep(kind="layup", description="Lay up the {thickness}laminate in the mould ({area})"),
               FamilyStep(kind="cure", description="Cure per the laminate specification"),
               FamilyStep(kind="trim", description="Demould, trim the edges and drill the holes", makes="all"),
               _INSPECT, _PACK],
        checks=[FamilyCheck(description="Wall thickness at 6 points", gauge="ultrasonic thickness gauge",
                            what="thickness", points=6), _TAP],
        material_keywords=["wet lay-up", "lay-up", "layup", "moulded", "molded", "mould", "mold", "prepreg",
                           "solid laminate"]),
    ProcessFamily(
        id="wound_tube", name="Filament-wound tube",
        steps=[FamilyStep(kind="wind", description="Wind the {thickness}tube on the mandrel ({area})"),
               FamilyStep(kind="cure", description="Cure per the laminate specification"),
               FamilyStep(kind="trim", description="Extract the mandrel, cut to length, cut the openings and drill "
                                                   "the holes", makes="all"),
               _INSPECT, _PACK],
        checks=[FamilyCheck(description="Wall thickness at 6 points", gauge="ultrasonic thickness gauge",
                            what="thickness", points=6), _TAP],
        material_keywords=["filament-wound", "filament wound", "wound"]),
)}


def catalogue(shop: ShopConfig | None) -> dict[str, ProcessFamily]:
    """Built-in families, with the shop's own families added (a shop family of the same id
    replaces the built-in one)."""
    out = dict(BUILTIN_FAMILIES)
    for f in (shop.process_families if shop else []):
        out[f.id] = f
    return out


def kinds(shop: ShopConfig | None) -> dict[str, WorkCenterKind]:
    """Every non-machining work-center kind with its time model: built-in family kinds,
    overridden or extended by the shop's declared kinds."""
    out = dict(BUILTIN_KINDS)
    for k in (shop.work_center_kinds if shop else []):
        out[k.id] = k
    return out


#: assembly work-center kinds (mfgr.assembly.draft.ASSEMBLY_KINDS holds their time models)
ASSEMBLY_KIND_IDS = ("bench", "bond", "cure", "paint", "kit_out", "test", "inspect")


def all_kind_ids(shop: ShopConfig | None) -> list[str]:
    """Every work-center kind a shop may use: the machining kinds, the family kinds, then the
    assembly kinds."""
    return list(dict.fromkeys([*BUILTIN_WC_KINDS, *kinds(shop), *ASSEMBLY_KIND_IDS]))


# ---------------------------------------------------------------- detection

def stacked_bodies(geo: PartGeometry) -> bool:
    """The model's bodies form a face-to-face stack of plates with one outline: a sandwich
    panel (skin / core / skin) or a laminate modelled ply by ply, not a weldment."""
    ms = [m for m in geo.members if m.kind != "hardware"]
    if len(ms) < 2 or len(ms) != len(geo.members):
        return False
    sizes = [(m.bbox.max.x - m.bbox.min.x, m.bbox.max.y - m.bbox.min.y, m.bbox.max.z - m.bbox.min.z) for m in ms]
    # the stack axis: the one along which every body is thin
    for ax in range(3):
        if not all(s[ax] <= 0.4 * min(s[k] for k in range(3) if k != ax) for s in sizes):
            continue
        others = [k for k in range(3) if k != ax]
        ref = max(ms, key=lambda m: m.volume_mm3)
        lo = (ref.bbox.min.x, ref.bbox.min.y, ref.bbox.min.z)
        hi = (ref.bbox.max.x, ref.bbox.max.y, ref.bbox.max.z)
        same = True
        for m in ms:
            mlo = (m.bbox.min.x, m.bbox.min.y, m.bbox.min.z)
            mhi = (m.bbox.max.x, m.bbox.max.y, m.bbox.max.z)
            for k in others:  # the same outline in plan (a skin may be a little smaller)
                tol = max(1.0, 0.03 * (hi[k] - lo[k]))
                if abs(mlo[k] - lo[k]) > tol or abs(mhi[k] - hi[k]) > tol:
                    same = False
        if not same:
            continue
        # contiguous along the stack axis: each body starts where another ends
        spans = sorted(((m.bbox.min.x, m.bbox.min.y, m.bbox.min.z)[ax], (m.bbox.max.x, m.bbox.max.y,
                                                                         m.bbox.max.z)[ax]) for m in ms)
        if all(abs(spans[i + 1][0] - spans[i][1]) <= 0.05 for i in range(len(spans) - 1)):
            return True
    return False


_CORED_RE = re.compile(
    r"\b(?:sandwich|foam|pvc|honeycomb|balsa|nomex|divinycell|airex|rohacell|cored|core)\b", re.I
)
_SOLID_LAMI_RE = re.compile(r"\b(?:solid\s+(?:laminate|skin|sheet|gfrp|cfrp)|g10|g-10|fr4|fr-4)\b", re.I)


def is_cored_material(part: PartInput, geo: PartGeometry | None = None, mat: Material | None = None) -> bool:
    """True when the part uses a foam/honeycomb cored sandwich laminate (not a solid skin or G10)."""
    if mat is not None and mat.is_cored:
        return True
    if geo is not None and len(geo.members) >= 2 and stacked_bodies(geo):
        return True
    text = " ".join(x for x in (part.material, mat.name if mat else None,
                                *([*mat.aliases] if mat else [])) if x)
    if not text.strip():
        return False
    if _CORED_RE.search(text):
        return True
    if _SOLID_LAMI_RE.search(text):
        return False
    return False


def _words(text: str) -> str:
    return " " + re.sub(r"[^a-z0-9+./-]+", " ", (text or "").lower()) + " "


def _resolve_shop_material(part: PartInput, shop: ShopConfig | None) -> Material | None:
    if shop is None or not (part.material or "").strip():
        return None
    from mfgr.routing.shop import resolve_material

    return resolve_material(part.material, shop)


def _material_family(part: PartInput, cat: dict[str, ProcessFamily],
                     mat: Material | None = None) -> str | None:
    """A family whose material words the part's material (or resolved shop material name) names."""
    combined = " ".join(x for x in (part.material, mat.name if mat else None,
                                    *([*mat.aliases] if mat else [])) if x)
    t = _words(combined)
    for fid in (*[k for k in cat if k not in BUILTIN_FAMILIES],
                "wound_tube", "printed", "cored_control_surface", "moulded_shell", "routed_panel"):
        fam = cat.get(fid)
        if fam is None or fam.machined:
            continue
        if any(f" {w} " in t for w in fam.material_keywords):
            return fid
    return None


def resolve_family(part: PartInput, geo: PartGeometry | None, shop: ShopConfig | None) -> tuple[str, str]:
    """(family id, why). The engineer's ``process_family`` wins; else a material that names
    a family (with a planarity guard preventing 3D curved/tapered parts from falling into
    flat 2D ``routed_panel``), else a stacked-body sandwich (routed panel), else a 2D
    flat-cut profile (DXF/SVG), else machined."""
    if part.make_buy == "buy":
        return BUY, "bought item"
    if part.make_buy == "consumable":
        return CONSUMABLE, "consumable item"
    cat = catalogue(shop)
    mat = _resolve_shop_material(part, shop)
    hint = (part.process_family or "").strip()
    if hint:
        if hint in cat:
            return hint, "declared on submission"
        return MACHINED, f"declared family '{hint}' is not known to this shop; routed as machined"
    if Path(part.step_path or "").suffix.lower() in (".dxf", ".svg"):
        return "routed_panel", "2D flat-cut profile (DXF/SVG)"
    if part.shell_thickness_mm is not None and part.shell_thickness_mm > 0:
        return "moulded_shell", "a shell thickness was declared"
    by_mat = _material_family(part, cat, mat)
    if by_mat == "routed_panel" and geo is not None and geo.is_planar_constant_thickness is not True \
            and not stacked_bodies(geo):
        if is_cored_material(part, geo, mat):
            return ("cored_control_surface",
                    f"material '{part.material}' is cored and geometry is 3D non-planar/tapered (not a flat sheet)")
        return ("moulded_shell",
                f"material '{part.material}' on 3D non-planar/curved geometry (planarity guard: not a flat sheet)")
    if by_mat is not None:
        return by_mat, f"material '{part.material}' names it"
    if geo is not None and stacked_bodies(geo):
        return "routed_panel", f"{len(geo.members)} bodies stacked face to face with one outline (sandwich)"
    return MACHINED, "default"


def is_machined(family: str | None, shop: ShopConfig | None = None) -> bool:
    if family in (None, MACHINED):
        return True
    if family in (BUY, CONSUMABLE):
        return False
    f = catalogue(shop).get(family)
    if f is None:
        return True  # unknown family id: match resolve_family's MACHINED fallback
    return bool(f.machined)
