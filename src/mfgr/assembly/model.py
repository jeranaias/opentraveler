"""The assembly data model. Units: mm, minutes, kg. Part numbers are the item keys; BOM
line ids (``L001``) and question ids (``<code>:<ref>``) are stable, so a line keeps its id
from the EBOM import through the MBOM edits, the routing, the kits and the ERP release.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Literal

from pydantic import BaseModel, Field, field_validator


def _validate_mat4(v: list[float] | None, label: str = "placement") -> list[float] | None:
    if v is None:
        return None
    if len(v) != 16:
        raise ValueError(f"{label} must have 16 floats (4x4 row-major), got {len(v)}")
    out: list[float] = []
    for x in v:
        fx = float(x)
        if not math.isfinite(fx):
            raise ValueError(f"{label} contains non-finite value: {x!r}")
        out.append(fx)
    return out


def _validate_vec3(v: tuple[float, float, float] | None, label: str, *, positive: bool = False) -> tuple[float, float, float] | None:
    if v is None:
        return None
    if len(v) != 3:
        raise ValueError(f"{label} must have 3 floats, got {len(v)}")
    out: list[float] = []
    for x in v:
        fx = float(x)
        if not math.isfinite(fx):
            raise ValueError(f"{label} contains non-finite value: {x!r}")
        if positive and fx <= 0.0:
            raise ValueError(f"{label} entries must be > 0, got {fx}")
        out.append(fx)
    return (out[0], out[1], out[2])


_COUNT_UNIT_FACTORS: dict[str, float] = {
    "ea": 1.0,
    "each": 1.0,
    "pc": 1.0,
    "pcs": 1.0,
    "piece": 1.0,
    "pieces": 1.0,
    "unit": 1.0,
    "units": 1.0,
    "kit": 1.0,
    "set": 1.0,
    "pair": 2.0,
    "pairs": 2.0,
    "pr": 2.0,
    "dozen": 12.0,
    "doz": 12.0,
}

_TOLERANCE_KEYS_POSITIVE = frozenset({
    "path_step_mm",
    "min_path_mm",
    "collide_workers",
    "max_workers",
    "tool_diameter_mm",
    "tool_reach_mm",
    "hand_clearance_mm",
})
_TOLERANCE_KEYS_NONNEG = frozenset({
    "interference_mm",
    "path_clearance_mm",
    "decimate_error_mm",
})

#: what an item is in an assembly
ItemKind = Literal["assembly", "part", "buy", "consumable", "fixture"]

#: how a consumable is kitted (and counted in the ERP)
ConsumableBasis = Literal["each", "weight", "length", "volume", "area"]

#: units a BOM line may be counted in, by basis
UNITS: dict[str, tuple[str, ...]] = {
    "each": ("ea",),
    "weight": ("g", "kg"),
    "length": ("mm", "m"),
    "volume": ("ml", "l"),
    "area": ("m2",),
}

ASSEMBLY_FAMILY = "assembly"


class AsmItem(BaseModel):
    """An item of the product: an assembly, a made part, a bought item, a consumable or a
    fixture. An assembly has no STEP of its own: its geometry is its children, placed."""

    part_number: str
    revision: str = "A"
    description: str = ""
    kind: ItemKind = "part"
    make_buy: Literal["make", "buy"] = "make"
    family: str | None = None  # "assembly", a process family, or None
    unit: str = "ea"  # how the item is counted (consumables: g, kg, m, ml ...)
    consumable_basis: ConsumableBasis | None = None  # consumables: kitted by weight, length ...
    mass_kg: float | None = None  # per unit (per ea, per kg of a consumable == 1)
    cg_mm: tuple[float, float, float] | None = None  # in the item's own frame
    mesh: str | None = None  # file name of the item's mesh (glb) in the assembly's folder
    supplier: str | None = None
    mpn: str | None = None
    unit_cost: float | None = None  # per unit, shop currency
    lead_days: float | None = None  # bought items: supplier lead; made parts: make lead
    draft_id: str | None = None  # the part's own OpenTraveler draft, when it has one
    partner: str | None = None  # who builds or fits it (a partner shop, a cell)
    location: str | None = None  # stores location for the pick list
    cure_min: float | None = None  # adhesives and sealants: cure / dwell time
    torque_nm: float | None = None  # fasteners: the installation torque
    fixture_for: list[str] = Field(default_factory=list)  # fixtures: the assemblies built on it
    #: fixtures and build surfaces: where it stands, fixture frame -> product frame (4x4 row-major, mm),
    #: and its size when it has no mesh (a block centred in x and y, from z = 0 up)
    placement: list[float] | None = None
    box_mm: tuple[float, float, float] | None = None
    tags: list[str] = Field(default_factory=list)  # structure, skin, inner, outer, bonded, mechanical ...
    notes: str | None = None
    origin: Literal["ebom", "mbom"] = "ebom"  # mbom: added for the build (a build sub-assembly, a fixture)

    @field_validator("placement")
    @classmethod
    def _validate_item_placement(cls, v: list[float] | None) -> list[float] | None:
        return _validate_mat4(v, "item placement")

    @field_validator("box_mm")
    @classmethod
    def _validate_box_mm(cls, v: tuple[float, float, float] | None) -> tuple[float, float, float] | None:
        return _validate_vec3(v, "box_mm", positive=True)

    @field_validator("cg_mm")
    @classmethod
    def _validate_cg_mm(cls, v: tuple[float, float, float] | None) -> tuple[float, float, float] | None:
        return _validate_vec3(v, "cg_mm", positive=False)


class BomLine(BaseModel):
    """One parent -> child line of the indented BOM."""

    id: str  # "L001": stable across EBOM, MBOM, routing and release
    parent: str
    child: str
    find: int  # find number on the parent's parts list and balloons
    qty: float = 1.0
    unit: str = "ea"
    placement: list[float] | None = None  # 4x4 row-major transform, child frame -> parent frame, mm
    ref_des: str | None = None
    notes: str | None = None
    phantom: bool = False  # MBOM: the child is not built on its own; its children go into the parent
    origin: Literal["ebom", "mbom"] = "ebom"

    @field_validator("placement")
    @classmethod
    def _validate_line_placement(cls, v: list[float] | None) -> list[float] | None:
        return _validate_mat4(v, "line placement")


class Bom(BaseModel):
    root: str
    items: dict[str, AsmItem]
    lines: list[BomLine] = Field(default_factory=list)
    next_line_seq: int = 0

    def model_post_init(self, __context: object) -> None:
        live_max = max((int(ln.id[1:]) for ln in self.lines if ln.id[1:].isdigit()), default=0)
        if self.next_line_seq < live_max:
            self.next_line_seq = live_max

    # ---- navigation ----
    def children(self, parent: str) -> list[BomLine]:
        return sorted((ln for ln in self.lines if ln.parent == parent), key=lambda ln: (ln.find, ln.id))

    def line(self, line_id: str) -> BomLine | None:
        return next((ln for ln in self.lines if ln.id == line_id), None)

    def parents_of(self, child: str) -> list[BomLine]:
        return [ln for ln in self.lines if ln.child == child]

    def is_assembly(self, pn: str) -> bool:
        it = self.items.get(pn)
        return bool(it and it.kind == "assembly")

    def assemblies(self) -> list[str]:
        """Every assembly reachable from the root, deepest first (build order)."""
        depth: dict[str, int] = {}

        def walk(pn: str, d: int, seen: tuple[str, ...]) -> None:
            if pn in seen:
                return
            if self.is_assembly(pn):
                depth[pn] = max(depth.get(pn, 0), d)
                for ln in self.children(pn):
                    walk(ln.child, d + 1, seen + (pn,))

        walk(self.root, 0, ())
        return sorted(depth, key=lambda p: (-depth[p], p))

    def built_assemblies(self) -> list[str]:
        """Assemblies that are built on their own (not phantom anywhere), deepest first."""
        phantom = {ln.child for ln in self.lines if ln.phantom}
        return [a for a in self.assemblies() if a == self.root or a not in phantom]

    def consumable_lines(self) -> list[BomLine]:
        """The lines an assembly op consumes: every line under a built assembly, with a phantom
        line replaced by its children's lines (recursively)."""
        out: list[BomLine] = []
        for a in self.built_assemblies():
            out += self.direct_lines(a)
        return out

    def direct_lines(self, assembly: str) -> list[BomLine]:
        """The lines consumed into ``assembly`` itself: its children, phantoms expanded."""
        out: list[BomLine] = []

        def walk(pn: str, seen: tuple[str, ...]) -> None:
            for ln in self.children(pn):
                if ln.phantom and self.is_assembly(ln.child) and ln.child not in seen:
                    walk(ln.child, seen + (ln.child,))
                else:
                    out.append(ln)

        walk(assembly, (assembly,))
        return out

    def owner(self, line: BomLine) -> str:
        """The built assembly a line is consumed into (its parent, or the nearest non-phantom
        ancestor when the parent is phantom)."""
        from .bom_io import BomError

        pn = line.parent
        seen: set[str] = set()
        while pn != self.root:
            if pn in seen:
                raise BomError(f"BOM ownership cycle detected at {pn!r}")
            seen.add(pn)
            up = self.parents_of(pn)
            if not up:
                return pn
            ph = [u for u in up if u.phantom]
            if not ph:
                if len(up) > 1:
                    parents = sorted({u.parent for u in up})
                    if len(parents) > 1:
                        return pn
                return pn
            parents = sorted({u.parent for u in ph})
            if len(parents) > 1:
                raise BomError(f"phantom sub-assembly {pn!r} has multiple phantom parents: {parents}")
            pn = ph[0].parent
        return pn

    def units(self, pn: str, _seen: tuple[str, ...] = ()) -> float:
        """How many of ``pn`` one product holds (line quantities multiplied down the tree)."""
        from .bom_io import BomError

        memo: dict[str, float] = {self.root: 1.0}

        def _calc(node: str, path: tuple[str, ...]) -> float:
            if node in path:
                raise BomError(f"BOM cycle detected while expanding units at {node!r}")
            if node in memo:
                return memo[node]
            next_path = path + (node,)
            total = sum(ln.qty * _calc(ln.parent, next_path) for ln in self.parents_of(node))
            memo[node] = total
            return total

        if pn in _seen:
            raise BomError(f"BOM cycle detected while expanding units at {pn!r}")
        return _calc(pn, _seen)

    def next_find(self, parent: str) -> int:
        return max((ln.find for ln in self.children(parent)), default=0) + 1

    def next_line_id(self) -> str:
        live_max = max((int(ln.id[1:]) for ln in self.lines if ln.id[1:].isdigit()), default=0)
        n = max(live_max, self.next_line_seq) + 1
        self.next_line_seq = n
        return f"L{n:03d}"


class MbomChange(BaseModel):
    """One logged MBOM edit: what changed and why."""

    seq: int
    at: str
    by: str
    action: Literal["regroup", "phantom", "unphantom", "add", "remove", "qty", "move", "item"]
    target: str  # line id or part number
    before: dict | None = None
    after: dict | None = None
    reason: str


class Consume(BaseModel):
    line: str  # MBOM line id
    qty: float


class InspectionPoint(BaseModel):
    """A characteristic checked at an assembly step; it feeds the traveler sign-off."""

    id: str  # "IP030-1"
    characteristic: str  # "Bond-line thickness, spar to rib"
    kind: Literal["bond_line", "torque", "alignment", "mass_cg", "function", "visual", "dimension", "other"] = "other"
    method: str | None = None  # gauge or procedure
    nominal: float | None = None
    plus: float | None = None
    minus: float | None = None
    unit: str | None = None  # mm, N.m, kg, deg ...
    limit_text: str | None = None  # an attribute limit: "no voids", "moves freely"

    def has_limit(self) -> bool:
        return bool(self.limit_text) or (self.nominal is not None and self.plus is not None
                                         and self.minus is not None)

    def limit_label(self) -> str:
        if self.nominal is not None and self.plus is not None and self.minus is not None:
            u = f" {self.unit}" if self.unit else ""
            if abs(self.plus - self.minus) < 1e-12:
                return f"{self.nominal:g} ± {self.plus:g}{u}"
            return f"{self.nominal:g} +{self.plus:g} / -{self.minus:g}{u}"
        return self.limit_text or ""

    def within(self, value: str) -> bool | None:
        """None: an attribute (a person judges it); else whether the value is inside the limits."""
        if self.nominal is None or self.plus is None or self.minus is None:
            return None
        try:
            v = float(str(value).strip())
        except ValueError:
            return False
        return self.nominal - self.minus - 1e-9 <= v <= self.nominal + self.plus + 1e-9


#: how the builder knows where a part goes (ASM-11)
LOCATE_METHODS = ("slot", "notch", "pin", "hole", "scribe", "mark", "jig_stop", "template", "datum_measure", "mate")
LOCATE_LABEL = {"slot": "slot", "notch": "notches", "pin": "pins", "hole": "matched holes", "scribe": "scribed line",
                "mark": "mark", "jig_stop": "jig stop", "template": "template", "datum_measure": "measured from a datum",
                "mate": "mates against fitted parts"}


class Locate(BaseModel):
    """How the builder finds a part's place: the feature, what carries it, the final action."""

    method: str  # one of LOCATE_METHODS
    features: str = ""  # "3 notches in ribs R2-R4"
    by: list[str] = Field(default_factory=list)  # line ids / "fx:<pn>" that carry the feature (highlighted)
    at_mm: list[list[float]] = Field(default_factory=list)  # feature points, product frame
    text: str = ""  # "push down until it seats on the notch floor"
    datum: str | None = None
    distance_mm: float | None = None

    def sentence(self) -> str:
        what = self.features or LOCATE_LABEL.get(self.method, self.method)
        s = f"Located by: {what}"
        if self.method == "datum_measure" and (self.datum or self.distance_mm is not None):
            s += f" ({self.distance_mm:g} mm from {self.datum or 'the datum'})" if self.distance_mm is not None \
                else f" (from {self.datum})"
        return s + (f"; {self.text}" if self.text else "")


class MethodStatement(BaseModel):
    """The method statement of an op: printed in the work instructions and shown in the player."""

    tools: list[str] = Field(default_factory=list)
    fixture: str = ""
    locate: str = ""
    hold: str = ""
    bond: dict[str, str | float | int | None] = Field(default_factory=dict)  # adhesive, bead, open_time_min, mix, note
    cure: dict[str, str | float | int | None] = Field(default_factory=dict)  # min, temp_c, note
    inspect: str = ""
    safety: str = ""
    notes: str = ""

    def rows(self) -> list[tuple[str, str]]:
        """(label, text) in build order, only what is given."""
        out: list[tuple[str, str]] = []
        if self.tools:
            out.append(("Tools", ", ".join(self.tools)))
        for k, label in (("fixture", "Fixture"), ("locate", "Locate"), ("hold", "Hold / clamp")):
            if getattr(self, k):
                out.append((label, getattr(self, k)))
        if self.bond:
            b = self.bond
            bits = [str(b[k]) for k in ("adhesive", "mix", "bead") if b.get(k)]
            if b.get("open_time_min") is not None:
                bits.append(f"open time {float(b['open_time_min']):g} min")
            if b.get("note"):
                bits.append(str(b["note"]))
            out.append(("Bond", "; ".join(bits)))
        if self.cure:
            c = self.cure
            bits = []
            if c.get("min") is not None:
                bits.append(f"{float(c['min']):g} min")
            if c.get("temp_c") is not None:
                bits.append(f"at {float(c['temp_c']):g} \u00b0C")
            if c.get("note"):
                bits.append(str(c["note"]))
            out.append(("Cure", " ".join(bits[:2]) + ("; " + bits[2] if len(bits) > 2 else "")))
        for k, label in (("inspect", "Inspect"), ("safety", "Safety"), ("notes", "Notes")):
            if getattr(self, k):
                out.append((label, getattr(self, k)))
        return out


class AsmOp(BaseModel):
    """An assembly operation: which children go in, where, with what, how long."""

    seq: int
    title: str
    text: str = ""
    kind: str = "bench"  # work-centre kind: bench, bond, cure, paint, kit_out, test, inspect
    work_center_id: str = ""
    consumes: list[Consume] = Field(default_factory=list)
    works_on: list[str] = Field(default_factory=list)  # line ids already in, worked on again (bend, trim)
    fixtures: list[str] = Field(default_factory=list)  # fixture item part numbers
    freehand: bool = False  # the reviewer confirmed no fixture is needed
    fit_min_per_part: float = 0.0
    fixed_min: float = 0.0  # cure / dwell / test cycle, per assembly
    setup_min: float = 0.0
    labour_share: float = 1.0  # share of the fixed time a person attends
    inspection: list[InspectionPoint] = Field(default_factory=list)
    partner: str | None = None
    callouts: list[str] = Field(default_factory=list)  # torque, cure, sealant notes
    approach: dict[str, list[float]] = Field(default_factory=dict)  # line id -> explode offset (mm)
    #: how the assembly sits for this op (support is judged against gravity in it): upright,
    #: inverted, x_up, -x_up, y_up, -y_up; None keeps the previous op's
    orientation: str | None = None
    held: list[str] = Field(default_factory=list)  # line ids a person confirmed are held (clamp, hand) until fixed
    #: line id -> the line it is fixed to by hardware the model does not show (standoffs, a
    #: bracket, rails, hook-and-loop): support by declaration, still checked for order and distance
    mounts: dict[str, str] = Field(default_factory=dict)
    #: line id -> insertion path: offsets (mm, world frame = the product turned by the op's
    #: orientation, +Z up) from the final position, staging
    #: first, ending at [0, 0, 0] (ASM-10). Lines with none are lowered straight down.
    paths: dict[str, list[list[float]]] = Field(default_factory=dict)  # world frame: the op's orientation
    locate: dict[str, Locate] = Field(default_factory=dict)  # line id -> how it is located (ASM-11)
    method: MethodStatement | None = None  # the op's method statement (ASM-12)
    camera: dict[str, list[float] | str] | None = None  # {"from": [x, y, z], "up": [...]} or {"side": "front"}
    move_with: dict[str, str] = Field(default_factory=dict)  # line id -> the line it moves in with (one path)
    #: explicit built-assembly owner override (when unset, inferred by support.op_owners)
    assembly: str = ""
    #: fixtures installed/clamped AFTER the op's parts have seated (excluded during insertion sweep)
    fixtures_after_insert: tuple[str, ...] = ()
    #: line ids formed/wrapped/laid-up in place (exempt from rigid-body transit sweep, still checked for protruding-solid traps)
    formed_in_place: list[str] = Field(default_factory=list)
    #: unattended cure / dwell minutes (schedule/lead time only; 0.0 attended technician labour)
    unattended_cure_min: float = 0.0
    source: Literal["sequence", "proposed", "engineer"] = "proposed"
    reasons: list[str] = Field(default_factory=list)  # why the drafter chose what it did

    @field_validator("paths")
    @classmethod
    def _validate_paths(cls, v: dict[str, list[list[float]]]) -> dict[str, list[list[float]]]:
        for lid, wps in v.items():
            if not wps:
                raise ValueError(f"path for {lid!r} must contain at least one waypoint ending at [0, 0, 0]")
            for idx, wp in enumerate(wps):
                if len(wp) != 3 or not all(math.isfinite(float(x)) for x in wp):
                    raise ValueError(f"path {lid!r} waypoint {idx} must be 3 finite floats")
            if max(abs(float(x)) for x in wps[-1]) > 1e-6:
                raise ValueError(f"path for {lid!r} must terminate at [0, 0, 0], got {wps[-1]}")
        return v

    def parts_count(self, bom: Bom) -> float:
        """Pieces fitted (consumables do not count toward fit time)."""
        from .bom_io import BomError

        n = 0.0
        for c in self.consumes:
            ln = bom.line(c.line)
            it = bom.items.get(ln.child) if ln else None
            if it is None or it.kind == "consumable":
                continue
            item_u = (it.unit or "").strip().lower()
            line_u = (ln.unit or "").strip().lower() if ln else ""
            if item_u and item_u not in _COUNT_UNIT_FACTORS:
                raise BomError(f"line {c.line} ({it.part_number}): unsupported piece unit {it.unit!r}")
            if line_u and line_u not in _COUNT_UNIT_FACTORS:
                raise BomError(f"line {c.line} ({it.part_number}): unsupported line unit {ln.unit!r}")
            eff_u = item_u if (item_u and item_u != "ea") else (line_u or item_u or "ea")
            if item_u and line_u and item_u != "ea" and line_u != "ea":
                if _COUNT_UNIT_FACTORS[item_u] != _COUNT_UNIT_FACTORS[line_u]:
                    raise BomError(
                        f"line {c.line} ({it.part_number}): incompatible item unit {it.unit!r} and line unit {ln.unit!r}"
                    )
            n += c.qty * _COUNT_UNIT_FACTORS[eff_u]
        return n

    def run_min(self, bom: Bom) -> float:
        return self.fit_min_per_part * self.parts_count(bom) + self.fixed_min + self.unattended_cure_min

    def labour_min(self, bom: Bom) -> float:
        return self.fit_min_per_part * self.parts_count(bom) + self.fixed_min * self.labour_share


class Decision(BaseModel):
    """A person's answer to a question (or an agent's proposal awaiting one)."""

    value: dict
    by: str
    at: str
    reason: str | None = None


class AsmQuestion(BaseModel):
    id: str  # "<code>:<ref>", stable across re-drafts
    code: str
    ref: str  # "op:30", "line:L012", "item:PN", "kind:bond", "asm:PN"
    text: str
    hint: str = ""
    answer_kind: str = "confirm"  # what an answer carries: fixture | cure_min | op | work_center | limit | confirm
    options: list[str] = Field(default_factory=list)
    status: Literal["open", "proposed", "answered"] = "open"
    proposal: Decision | None = None
    answer: Decision | None = None


class Contact(BaseModel):
    """Two bodies that touch (within the tolerance), from the placed meshes. Bodies: an
    instance id ("L001/L004") or a fixture ("fx:<part number>"). Face normals distinguish
    "touches" from "rests on" under gravity and seed insertion-path / locator search."""

    a: str
    b: str
    gap_mm: float
    patch: tuple[tuple[float, float, float], tuple[float, float, float]]  # box of the touching points, product frame
    #: distinct outward unit normals (product frame) of a's touching faces and b's touching faces
    normals_a: list[tuple[float, float, float]] = Field(default_factory=list)
    normals_b: list[tuple[float, float, float]] = Field(default_factory=list)


class Contacts(BaseModel):
    """What touches what, for the support check (ASM-08), the proposed order and the step
    player. Derived from the meshes and placements; ``key`` says which."""

    key: str
    tol_mm: float
    boxes: dict[str, tuple[tuple[float, float, float], tuple[float, float, float]]] = Field(default_factory=dict)
    pairs: list[Contact] = Field(default_factory=list)


class Clash(BaseModel):
    """Two solids that overlap (ASM-09) or a part whose insertion path is blocked (ASM-10)."""

    kind: Literal["interference", "path"]
    op: int
    a: str  # the line (instance key) that goes in / is installed
    b: str  # what it overlaps / hits: a line or "fx:<pn>"
    depth_mm: float
    at: tuple[float, float, float] | None = None  # where (product frame)
    fraction: float | None = None  # path: share of the move done when it hits (0..1)
    default_path: bool = False  # path: the importer's straight-down default, not a given one
    allowed: str | None = None  # interference: the allow_overlap reason


class Collisions(BaseModel):
    """Interference and insertion-path results for every op, from the real meshes."""

    key: str
    tol_mm: float
    step_mm: float
    clashes: list[Clash] = Field(default_factory=list)
    unchecked: list[str] = Field(default_factory=list)  # lines with no mesh
    paths: dict[str, dict[str, list[list[float]]]] = Field(default_factory=dict)  # op -> line -> path used
    #: maximum conservative-envelope Hausdorff error bound (mm) across decimated bodies (0.0 = exact meshes)
    decimation_error_mm: float | None = None
    #: per-body conservative-envelope Hausdorff error bounds (mm) for decimated bodies
    decimation_errors: dict[str, float] = Field(default_factory=dict)


FeasibilityKind = Literal[
    "path_through_solid",
    "threading_blocked",
    "trapped_staging",
    "degenerate_path",
]


class FeasibilityFinding(BaseModel):
    """One physical assembly feasibility violation (ASM-13): swept path through a placed solid /
    target mate, topological threading blocked, staging trapped inside a closed cavity, or
    degenerate zero-move path without formed_in_place."""

    kind: FeasibilityKind
    op: int
    a: str  # lead line / body key being placed
    b: str = ""  # obstacle / enclosed-or-enclosing body key
    detail: str
    depth_mm: float = 0.0
    fraction: float | None = None
    at: tuple[float, float, float] | None = None
    axis: tuple[float, float, float] | None = None
    enclosure_deg: float | None = None


class FeasibilityReport(BaseModel):
    """Strict swept-path & topological threading feasibility results (ASM-13), from real meshes."""

    key: str
    tol_mm: float
    step_mm: float
    findings: list[FeasibilityFinding] = Field(default_factory=list)
    unchecked: list[str] = Field(default_factory=list)


class AccessResult(BaseModel):
    """Whether a configurable hand and tool envelope reaches a bond or fastener area along a clear line."""

    op: int
    line: str
    kind: Literal["fastener", "bond", "hand"]
    ok: bool
    target_mm: tuple[float, float, float]
    direction: tuple[float, float, float] | None = None  # clear access unit vector (product frame)
    blocked_by: list[str] = Field(default_factory=list)
    detail: str = ""


class Suggestion(BaseModel):
    """Something the deterministic proposer guessed (sequence, orientation, path, locator, method).
    Shown clearly as a suggestion; a person confirms or rejects it before release."""

    id: str
    kind: Literal["sequence", "orientation", "path", "locate", "method"]
    op: int | None = None
    line: str | None = None
    summary: str
    value: dict = Field(default_factory=dict)
    reason: str = ""
    confidence: Literal["high", "medium", "low"] = "medium"
    status: Literal["suggested", "confirmed", "rejected"] = "suggested"
    confirmed_by: str | None = None
    confirmed_at: str | None = None


class CheckResult(BaseModel):
    id: str  # "ASM-01"
    name: str
    ok: bool
    severity: Literal["critical", "major", "minor", "info"] = "major"
    findings: list[str] = Field(default_factory=list)
    refs: list[str] = Field(default_factory=list)
    mode: Literal["block", "warn"] = "block"  # effective shop policy for this gate
    waived: bool = False  # True when all failing findings are covered by a named waiver
    waivers: list[str] = Field(default_factory=list)  # waiver ids on this gate
    allowed: list[str] = Field(default_factory=list)  # justified informational entries (e.g. allow_overlap)


class GateWaiver(BaseModel):
    """A named, reasoned waiver of a release gate (ASM-08..ASM-13), audited and printed on the
    traveler and work instructions for the affected step."""

    id: str  # "W001"
    gate: str  # "ASM-08" .. "ASM-13"
    ref: str | None = None  # optional scope: "op:20", "op:20:L004", or None (whole gate)
    op: int | None = None  # op seq this waiver applies to (None = assembly-wide)
    op_seq: int | None = None  # explicit targeted op seq (mirrors op for targeted waivers)
    part_ref: str = ""  # optional targeted line id or part number
    reason: str
    by: str
    role: str = ""  # approver / quality role (e.g. "QA Lead", "Chief Engineer")
    at: str

    @field_validator("by")
    @classmethod
    def _validate_by(cls, v: str) -> str:
        """REM-OT-0376: a waiver must name a person, never a script or a path — the same
        identity guard approvals carry via ``mfgr.model.approver_problem``."""
        from mfgr.model import approver_problem

        bad = approver_problem(v)
        if bad:
            raise ValueError(f"waiver {bad}")
        return v

    @field_validator("role")
    @classmethod
    def _validate_role(cls, v: str) -> str:
        """REM-OT-0376: ``role`` is optional, but when given it must name a human role,
        not a script or a path."""
        if not v.strip():
            return v
        from mfgr.model import approver_problem

        bad = approver_problem(v)
        if bad:
            raise ValueError(f"waiver role {bad}")
        return v


class OpSignoff(BaseModel):
    status: Literal["open", "done", "ncr"] = "open"
    by: str | None = None
    at: str | None = None
    actual_min: float | None = None  # shop-floor actual time recorded for this op (minutes)
    values: dict[str, str] = Field(default_factory=dict)  # inspection point id -> measured value
    out_of_limit: list[str] = Field(default_factory=list)
    ncr: str | None = None  # nonconformance report reference
    note: str | None = None
    # structured build traceability fields (all optional with backward-compatible defaults)
    part_serial_lots: dict[str, str] = Field(default_factory=dict)  # part_number / line_id -> serial or lot
    adhesive_batch: str | None = None
    adhesive_expiry: str | None = None  # ISO date YYYY-MM-DD
    ambient_temp_c: float | None = None
    ambient_rh_pct: float | None = None
    cure_log: str | None = None
    witness_coupon_id: str | None = None
    calibrated_tool_ids: list[str] = Field(default_factory=list)
    tech_signoff: str | None = None
    qa_signoff: str | None = None


class SerialUnit(BaseModel):
    serial: str
    mbom_sha256: str  # the approved content the unit is built to
    created_at: str
    created_by: str
    ops: dict[str, OpSignoff] = Field(default_factory=dict)  # str(seq) -> sign-off
    # optional unit-level traceability ledger and final dual sign-offs
    part_serial_lots: dict[str, str] = Field(default_factory=dict)
    calibrated_tool_ids: list[str] = Field(default_factory=list)
    tech_signoff: str | None = None
    qa_signoff: str | None = None

    def done(self) -> int:
        return sum(1 for s in self.ops.values() if s.status == "done")


AsmStatus = Literal["drafted", "in_review", "approved", "releasing", "released", "failed"]


class AssemblyDraft(BaseModel):
    id: str
    root: str
    revision: str = "A"
    project: str | None = None
    ebom: Bom
    mbom: Bom
    changes: list[MbomChange] = Field(default_factory=list)
    operations: list[AsmOp] = Field(default_factory=list)
    questions: list[AsmQuestion] = Field(default_factory=list)
    decisions: dict[str, Decision] = Field(default_factory=dict)  # question id -> the person's answer
    proposals: dict[str, Decision] = Field(default_factory=dict)  # question id -> an agent's proposal
    checks: list[CheckResult] = Field(default_factory=list)
    rollup: dict = Field(default_factory=dict)
    sequence_source: Literal["imported", "proposed"] = "proposed"
    placements_source: Literal["bom", "step", "none"] = "none"
    declared_mass_kg: float | None = None
    declared_cg_mm: tuple[float, float, float] | None = None
    mass_tol_pct: float = 3.0
    cg_tol_mm: float = 10.0
    status: AsmStatus = "drafted"
    approved_by: str | None = None
    approved_at: str | None = None
    approval_sha256: str | None = None
    serials: list[SerialUnit] = Field(default_factory=list)
    created_at: str = ""
    notes: list[str] = Field(default_factory=list)
    contacts: Contacts | None = None  # derived from the meshes: see mfgr.assembly.support
    collisions: Collisions | None = None  # derived from the meshes: see mfgr.assembly.collide
    feasibility: FeasibilityReport | None = None  # derived from the meshes: see mfgr.assembly.feasibility
    #: interference_mm (ASM-09), path_step_mm and path_clearance_mm (ASM-10), min_path_mm (ASM-13)
    tolerances: dict[str, float] = Field(default_factory=dict)
    #: known, intended overlaps: [{"a": ref, "b": ref, "reason": ...}] (each shown to the reviewer)
    allow_overlap: list[dict[str, str]] = Field(default_factory=list)
    #: "opentraveler.sequence/3" when the sequence gives paths, locating and method statements
    sequence_schema: str | None = None
    #: strict release order (opt-in): part numbers that must be released in the parts store first,
    #: e.g. the fixtures the routing uses
    release_after: list[str] = Field(default_factory=list)
    #: process pack id for shop gate overrides and access defaults (e.g. flat_cut_composite, sheet_metal)
    process_pack: str | None = None
    #: named, reasoned waivers on ASM-08..ASM-13 (audited, signed, printed on traveler & work instructions)
    waivers: list[GateWaiver] = Field(default_factory=list)
    #: deterministic proposer guesses awaiting human confirmation
    suggestions: list[Suggestion] = Field(default_factory=list)
    #: hand & tool access envelope checks for bond and fastener areas
    access_checks: list[AccessResult] = Field(default_factory=list)

    @field_validator("declared_cg_mm")
    @classmethod
    def _validate_declared_cg_mm(cls, v: tuple[float, float, float] | None) -> tuple[float, float, float] | None:
        return _validate_vec3(v, "declared_cg_mm", positive=False)

    @field_validator("tolerances")
    @classmethod
    def _validate_tolerances(cls, v: dict[str, float]) -> dict[str, float]:
        allowed = _TOLERANCE_KEYS_POSITIVE | _TOLERANCE_KEYS_NONNEG
        out: dict[str, float] = {}
        for k, raw in v.items():
            if k not in allowed:
                raise ValueError(f"unknown tolerance key {k!r}")
            val = float(raw)
            if not math.isfinite(val):
                raise ValueError(f"tolerance {k!r} must be finite, got {raw!r}")
            if k in _TOLERANCE_KEYS_POSITIVE and val <= 0.0:
                raise ValueError(f"tolerance {k!r} must be > 0, got {val}")
            if k in _TOLERANCE_KEYS_NONNEG and val < 0.0:
                raise ValueError(f"tolerance {k!r} must be >= 0, got {val}")
            out[k] = val
        return out

    def op(self, seq: int) -> AsmOp | None:
        return next((o for o in self.operations if o.seq == seq), None)

    def ordered_ops(self) -> list[AsmOp]:
        return sorted(self.operations, key=lambda o: o.seq)

    def open_questions(self) -> list[AsmQuestion]:
        return [q for q in self.questions if q.status != "answered"]


#: what an approver signs: the build content (MBOM, routing, declared values); not the status,
#: approval, serials, derived roll-ups or the question list (decisions are in it)
_SIGNED = ("root", "revision", "mbom", "operations", "decisions", "declared_mass_kg", "declared_cg_mm",
           "allow_overlap", "tolerances", "waivers", "process_pack", "suggestions")
#: fields added after assemblies were first signed: left out of the hash while at their default,
#: so an existing approval keeps its signature
_LATER_OP = {
    "paths": {},
    "locate": {},
    "method": None,
    "camera": None,
    "move_with": {},
    "assembly": "",
    "fixtures_after_insert": [],
    "formed_in_place": [],
    "unattended_cure_min": 0.0,
}
_LATER_WAIVER = {"op_seq": None, "part_ref": "", "role": ""}
_LATER_TOP = {"allow_overlap": [], "tolerances": {}, "waivers": [], "process_pack": None, "suggestions": []}


def _signed_body(d: AssemblyDraft, *, legacy: bool) -> dict:
    body = d.model_dump(mode="json", include=set(_SIGNED))
    if isinstance(body.get("mbom"), dict):
        body["mbom"].pop("next_line_seq", None)
    for k, v in _LATER_TOP.items():
        if body.get(k) == v:
            body.pop(k, None)
    if not legacy:
        for s in body.get("suggestions", []):
            if isinstance(s, dict):
                s.pop("status", None)
                s.pop("confirmed_by", None)
                s.pop("confirmed_at", None)
    for op in body.get("operations", []):
        for k, v in _LATER_OP.items():
            if op.get(k) == v:
                op.pop(k, None)
    for w in body.get("waivers", []):
        for k, v in _LATER_WAIVER.items():
            if w.get(k) == v:
                w.pop(k, None)
    return body


def approval_hash(d: AssemblyDraft) -> str:
    return hashlib.sha256(json.dumps(_signed_body(d, legacy=False), sort_keys=True).encode()).hexdigest()


def legacy_approval_hash(d: AssemblyDraft) -> str:
    """The hash assembly approvals were signed with before suggestion confirmations left it
    (suggestion status, confirmed_by and confirmed_at were signed). Kept so they still verify."""
    return hashlib.sha256(json.dumps(_signed_body(d, legacy=True), sort_keys=True).encode()).hexdigest()


def approval_hash_matches(d: AssemblyDraft, signed: str | None) -> bool:
    """True when ``signed`` is the assembly's content hash under the current or the legacy rule."""
    if not signed:
        return False
    s = signed.strip().lower()
    return s == approval_hash(d) or s == legacy_approval_hash(d)


def approval_problems(d: AssemblyDraft) -> list[str]:
    from mfgr.model import approver_problem

    out: list[str] = []
    bad = approver_problem(d.approved_by)
    if bad:
        out.append(bad)
    if not d.approved_at:
        out.append("no approval time")
    if not d.approval_sha256:
        out.append("no signed content hash")
    elif not approval_hash_matches(d, d.approval_sha256):
        out.append("content changed after it was approved (signed hash does not match); approve again")
    return out


def mat4_identity() -> list[float]:
    return [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0]


def mat4_mul(a: list[float], b: list[float]) -> list[float]:
    if len(a) != 16 or len(b) != 16:
        raise ValueError(f"mat4_mul expects 16-element 4x4 matrices, got {len(a)} and {len(b)}")
    return [sum(a[r * 4 + k] * b[k * 4 + c] for k in range(4)) for r in range(4) for c in range(4)]


def mat4_apply(m: list[float], p: tuple[float, float, float]) -> tuple[float, float, float]:
    if len(m) != 16:
        raise ValueError(f"mat4_apply expects a 16-element 4x4 matrix, got {len(m)}")
    if len(p) != 3:
        raise ValueError(f"mat4_apply expects a 3-element point, got {len(p)}")
    x, y, z = p
    return (m[0] * x + m[1] * y + m[2] * z + m[3], m[4] * x + m[5] * y + m[6] * z + m[7],
            m[8] * x + m[9] * y + m[10] * z + m[11])


def mat4_translate(x: float, y: float, z: float) -> list[float]:
    return [1.0, 0, 0, x, 0, 1.0, 0, y, 0, 0, 1.0, z, 0, 0, 0, 1.0]
