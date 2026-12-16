"""Canonical data model. Every module reads and writes these types; nothing else
crosses module boundaries. Units: mm, minutes, kg. IDs are stable strings so a
characteristic keeps the same id on the drawing, the inspection plan and in Carbon.
"""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field, model_validator


# ---------- geometry ----------

class Vec3(BaseModel):
    x: float
    y: float
    z: float


class BBox(BaseModel):
    min: Vec3
    max: Vec3

    @property
    def size(self) -> tuple[float, float, float]:
        return (self.max.x - self.min.x, self.max.y - self.min.y, self.max.z - self.min.z)


class FeatureKind(str, Enum):
    through_hole = "through_hole"
    blind_hole = "blind_hole"
    threaded_hole = "threaded_hole"
    counterbore = "counterbore"
    pocket = "pocket"
    slot = "slot"
    step = "step"
    planar_face = "planar_face"
    outer_profile = "outer_profile"
    turned_diameter = "turned_diameter"
    chamfer = "chamfer"
    fillet = "fillet"
    bend = "bend"
    gusset = "gusset"  # a thin plate with a slanted edge between two plates (weldment), not a machined step
    weld = "weld"  # a fillet weld bead modelled in a fused weldment: a joint between two plates
    plate = "plate"  # an upright plate member of a fused weldment (a lug), welded to another on both faces


class Tolerance(BaseModel):
    plus: float = Field(ge=0, allow_inf_nan=False)
    minus: float = Field(ge=0, allow_inf_nan=False)  # positive number, applied as nominal - minus
    # "general": the shop's general tolerance block (title block / ISO 2768 / default table)
    source: Literal["pmi", "drawing", "default", "engineer", "general"] = "default"


class Feature(BaseModel):
    id: str  # "F001"
    kind: FeatureKind
    face_ids: list[int] = Field(default_factory=list)  # B-rep face indices, shared with the viewer
    params: dict[str, float] = Field(default_factory=dict)  # diameter, depth, width, length, radius, angle...
    axis: Vec3 | None = None  # access direction (for holes/pockets) — drives setups
    location: Vec3 | None = None
    tolerance: Tolerance | None = None


class PmiAnnotation(BaseModel):
    """One semantic PMI entity read from the model (AP242 / XCAF): a dimension, a
    geometric tolerance or a datum. Values in mm or degrees."""

    kind: Literal["dimension", "geometric_tolerance", "datum"]
    type: str = ""  # XCAF type without prefix: "Size_Diameter", "Location_LinearDistance", "Position", ...
    name: str = ""  # datum letter, or the PMI label name
    value: float | None = None  # nominal (dimension) or tolerance zone (geometric tolerance)
    plus: float | None = Field(default=None, ge=0, allow_inf_nan=False)  # dimension upper deviation (positive)
    minus: float | None = Field(default=None, ge=0, allow_inf_nan=False)  # dimension lower deviation (positive, applied as value - minus)
    unit: Literal["mm", "deg"] = "mm"
    zone: str | None = None  # "diameter" for a cylindrical tolerance zone
    datums: list[str] = Field(default_factory=list)  # datum letters a geometric tolerance refers to
    face_ids: list[int] = Field(default_factory=list)
    feature_ids: list[str] = Field(default_factory=list)  # features whose faces the PMI references


class StockKind(str, Enum):
    plate = "plate"
    bar_round = "bar_round"
    bar_rect = "bar_rect"
    sheet = "sheet"
    tube = "tube"


class Member(BaseModel):
    """One solid body of a multi-body model (a weldment member or an assembly part)."""

    index: int
    kind: Literal["plate", "bar", "tube", "other", "hardware"]  # hardware: a small body beside a dominant one
    bbox: BBox
    volume_mm3: float
    thickness_mm: float  # smallest envelope dimension (plate thickness, bar size)


class PartGeometry(BaseModel):
    source_file: str
    units: Literal["mm"] = "mm"
    bbox: BBox
    volume_mm3: float
    surface_area_mm2: float
    face_count: int
    is_rotational: bool
    is_sheet_metal: bool
    sheet_thickness_mm: float | None = None
    stock: StockKind
    stock_size_mm: tuple[float, float, float]
    removed_volume_mm3: float
    features: list[Feature]
    has_pmi: bool = False
    glb_path: str | None = None  # tessellation for the viewer
    pmi: list[PmiAnnotation] = Field(default_factory=list)  # semantic PMI, when the model carries it
    bodies: int = 1  # solid bodies in the file (more than one: a weldment or an assembly)
    members: list[Member] = Field(default_factory=list)  # the bodies when there is more than one
    warnings: list[str] = Field(default_factory=list)  # geometry problems every downstream line must flag
    obb_size_mm: tuple[float, float, float] | None = None  # sorted (L, W, T) true oriented bounding box
    prismatic_polygonal: bool = False  # constant-thickness 2.5D extrusion with polygonalized contour
    arc_sweep_deg: float | None = None  # dominant cylindrical sweep angle (0..360 deg), when cylindrical
    is_planar_constant_thickness: bool | None = None  # True when opposing parallel planar caps bound thickness
    largest_flat_axis: Literal["+x", "-x", "+y", "-y", "+z", "-z"] | None = None  # build-up axis for largest flat face
    needs_supports: bool | None = None  # whether overhangs in build orientation exceed support threshold


# ---------- part / shop ----------

class Requirement(BaseModel):
    """A print / engineer requirement on the part (from the part's meta, a drawing or an
    engineer): it drives the inspection plan, and the drawing reads its limits from the
    plan characteristic that carries it."""

    feature: str  # what it constrains, as the print words it: "Bearing seat dia (6204)"
    nominal: float
    plus: float = Field(ge=0, allow_inf_nan=False)  # upper deviation (positive)
    minus: float = Field(ge=0, allow_inf_nan=False)  # lower deviation (positive, applied as nominal - minus)
    unit: Literal["mm", "deg", "kg", "ea"] = "mm"
    critical: bool = False
    note: str | None = None  # fit class or remark: "H7"
    source: Literal["engineer", "drawing", "pmi"] = "engineer"


class PrintSpec(BaseModel):
    """How a printed part is made (mfgr.families.printing). Every field is optional: on a
    part's input it is what the engineer states; on a routing it is the resolved spec, each
    field's origin in ``sources`` (part, shop default, built-in default or drafted)."""

    printer: str | None = None  # printer id or class ("P-1", "large-format FDM")
    process: Literal["FDM", "SLS", "MJF"] | None = None
    material: str | None = None  # print material ("PETG", "PA12-CF"); None == the part's material
    grade: str | None = None  # material grade or brand line
    nozzle_mm: float | None = None  # FDM only
    layer_mm: float | None = None
    walls: int | None = None  # perimeters (FDM)
    top_layers: int | None = None
    bottom_layers: int | None = None
    infill_pct: float | None = None
    infill_pattern: str | None = None  # gyroid, grid, rectilinear ...
    # build orientation: the model axis that points up on the plate ("+z", "-x", ...)
    orientation: Literal["+x", "-x", "+y", "-y", "+z", "-z"] | None = None
    supports: str | None = None  # "none", "build plate only", "everywhere", "tree"
    post: list[str] = Field(default_factory=list)  # post-processing: "anneal 80 C 2 h", "heat-set inserts"
    structural: bool | None = None  # None == inferred (material, declared load)
    # the main load: a model axis ("x", "-z") or a direction vector, and its size in newtons
    load_direction: str | tuple[float, float, float] | None = None
    load_n: float | None = None
    slicer_min: float | None = None  # slicer-reported print time per part, minutes
    bed_max_mm: tuple[float, float, float] | None = None  # printer build volume (X, Y, Z) for envelope check
    orientation_note: str | None = None  # explicit build-plate orientation caption for drawing triad/notes
    load_axis_label: str | None = None  # explicit structural load-path description (replaces generic placeholder)
    proof_note: str | None = None  # explicit structural proof-load / acceptance note when load_n is pending
    sources: dict[str, str] = Field(default_factory=dict)  # resolved spec: field -> where it came from


class Printer(BaseModel):
    """A printer (or printer class) the shop runs: its process and build plate."""

    id: str
    name: str = ""
    process: Literal["FDM", "SLS", "MJF"] = "FDM"
    plate_mm: tuple[float, float] = (250.0, 250.0)  # usable build plate, x by y
    max_height_mm: float | None = None
    nozzle_mm: float | None = None  # the nozzle fitted (FDM)


class PrintDefault(BaseModel):
    """The shop's print settings for a material: used for every field a part leaves out."""

    material: str  # the word the part's material names ("PETG", "PA12-CF")
    density_g_cm3: float | None = None  # for mass-based print times when the material is not in the shop list
    spec: PrintSpec = Field(default_factory=PrintSpec)


class PrintShop(BaseModel):
    """The shop's printing setup: printers and plates, per-material defaults, and the
    structural test rules (proof factor, lot sampling)."""

    printers: list[Printer] = Field(default_factory=list)
    defaults: list[PrintDefault] = Field(default_factory=list)
    plate_spacing_mm: float = 5.0  # gap between parts nested on one plate
    proof_factor: float = 1.5  # proof load = factor x the declared design load
    sample_every: int = Field(default=25, ge=1)  # structural parts: one proof test per this many parts of a lot (plus the first)


class PartInput(BaseModel):
    part_number: str
    revision: str = "A"
    description: str = ""
    material: str | None = None  # None -> the draft must ask
    quantity: int | None = None  # typical lot size; None -> ask
    finish: str | None = None
    step_path: str = ""
    requirements: list[Requirement] = Field(default_factory=list)  # print tolerances (optional)
    notes: list[str] = Field(default_factory=list)  # print notes ("weld all around", "break edges ...")
    # the shop's own drawing PDF, attached by the engineer: it is released in place of the
    # generated sheet (path on this machine; None == the generated drawing)
    drawing_pdf: str | None = None
    # make, buy, or consumable:
    # - make: full manufacturing routing, inspection plan and orthographic drawing
    # - buy: receiving inspection plan and source-control / envelope drawing
    # - consumable: receiving / lot-control inspection plan and consumable specification sheet
    make_buy: Literal["make", "buy", "consumable"] = "make"
    supplier: str | None = None  # bought / consumable items: who supplies it (optional)
    mpn: str | None = None  # bought / consumable items: the manufacturer part number (optional)
    mass_kg: float | None = None  # the declared (datasheet / design) mass, checked on receipt
    receiving_checks: list[str] = Field(default_factory=list)  # extra receiving checks for this item
    # consumable / procurement specification fields (optional)
    spec: str | None = None  # governing material or process specification (e.g. MIL / ASTM / shop spec)
    unit: str | None = None  # unit of measure for consumables (e.g. "g", "mL", "m", "ea")
    cure_min: float | None = None  # cure duration in minutes (adhesives, coatings, potting)
    shelf_life_days: int | None = None  # shelf life in days for lot/expiry receiving check
    storage_temp: str | None = None  # storage requirement (e.g. "15-25 C, dry")
    # the process family the engineer declares (mfgr.families): machined, routed_panel, printed,
    # moulded_shell, wound_tube or a shop-declared one. None == detected from geometry + material
    process_family: str | None = None
    # the in-plane outline is controlled by the cut file (DXF/SVG): outline dims are reference,
    # only overall size, holes and thickness are toleranced
    dxf_controlled: bool = False
    dxf_file: str | None = None  # the controlling cut file's name, printed in the outline note
    cad_controlled: bool = False  # Mode 2 ASME Y14.41: 3D STEP model governs untoleranced lofted/curved surfaces
    cad_profile_tol_mm: float | None = None  # general surface profile / trim tolerance (+/- mm) for CAD-mastered parts
    shell_thickness_mm: float | None = None  # moulded shell surface or flat profile thickness (mm)
    shell_thickness_tol_mm: float | None = None  # explicit +/- tolerance on shell_thickness_mm (mm)
    mass_tol_pct: float | None = None  # per-part mass inspection tolerance (+/- %), overriding shop receiving default
    mass_is_estimate: bool = False  # label pre-build design/CAD mass as EST / ESTIMATE on sheet
    ply_schedule: str | list[dict] = ""  # composite layup summary string or ASME Y14.37 ply schedule table rows
    warp_direction: str | None = None  # 0-deg fiber/warp reference axis & label (e.g. "+X FUSELAGE AXIS")
    revisions: list[dict] = Field(default_factory=list)  # ASME Y14.35 revision history rows
    general_tol_note: str | None = None  # optional override for Note 2 general tolerance block
    project: str | None = None  # the project / programme the part belongs to
    customer: str | None = None  # the customer or owner of the part
    variant: str | None = None  # configuration / variant, printed in the title block when the shop asks
    print_spec: PrintSpec | None = None  # printed parts: the print settings the engineer states
    #: strict release order (opt-in): part numbers released before this one (e.g. its fixtures)
    release_after: list[str] = Field(default_factory=list)
    # optional procurement, facility, composite, cut-profile & traceability fields
    facility: str = ""
    unit_cost: float | None = None
    currency: str = ""
    cure_cycle: str = ""
    kit_qty: int | None = None
    cut_dxf_path: str = ""
    serialized: bool = False
    critical: bool = False
    flight_critical: bool = False


class WorkCenter(BaseModel):
    id: str  # Carbon workCenter id or our code
    name: str
    process_id: str  # Carbon process id
    process_name: str
    # a built-in kind (BUILTIN_WC_KINDS) or one the shop declares in ShopConfig.work_center_kinds
    kind: str
    max_envelope_mm: tuple[float, float, float]
    labor_rate_per_hr: float
    machine_rate_per_hr: float
    default_setup_min: float
    # optional per-machine time-model data Carbon does not hold (spindle_kw, rapid_mm_min,
    # tool_change_min, load_unload_min, fixture_min, tool_load_min, prove_out_min,
    # mrr_factor, max_sheet_mm, overhead_rate_per_hr). Set by mfgr.shopio from the shop's
    # CSV; None = the routing module's defaults for the work center's kind.
    physics: dict | None = None
    # shop-file extras (mfgr.shopconf); all optional, so a plain ShopConfig JSON still loads
    rates_include_overhead: bool = False  # labor/machine rates are fully burdened: no separate overhead
    axes: int | None = None  # machine axes (capability, shown on the Shop page)
    carbon_id: str | None = None  # the Carbon workCenter this one stands for (overrides the mapping file)
    facility: str = ""  # facility/site tag for work-center affinity routing
    cure_batch_capacity: int | None = None  # parts per thermal/cure oven batch (overrides kind default)


#: the work-center kinds the machining rules know; a shop may declare more (WorkCenterKind)
BUILTIN_WC_KINDS = ("saw", "mill_3ax", "mill_5ax", "lathe", "laser", "brake", "weld", "deburr", "finish", "inspect",
                    "cmm", "pack", "outside", "press", "receiving", "proof_test", "ndt", "paint")


class WorkCenterKind(BaseModel):
    """A work-center kind the shop declares (lay-up, cure, print, router ...) and how its
    run time is estimated: ``base_min`` per part plus ``rate`` per unit of the measure the
    time model names (min per m2 of lay-up area, per kg or per cm3 printed, per m of cut
    or edge, per insert), or a fixed cycle (``fixed``: base_min per part, e.g. a cure)."""

    id: str
    name: str = ""
    time_model: Literal["fixed", "per_area", "per_mass", "per_volume", "per_length", "per_count"] = "fixed"
    base_min: float = 0.0  # minutes per part, always added (load, handling, fixed cycle)
    rate: float = 0.0  # minutes per unit: m2 (area), kg (mass), cm3 (volume), m (length), each (count)
    setup_min: float = 0.0  # setup per lot
    labour_share: float = 1.0  # share of the run time a person attends (0 == unattended, e.g. a cure)
    batch_mode: bool = False  # True for batch thermal/cure steps: lot cycle scales by ceil(qty / cure_batch_capacity)
    cure_batch_capacity: int | None = None  # default parts per batch when batch_mode is True
    load_unload_min_per_part: float = 0.0  # attended per-part load/unload time added to a batch step


class FamilyStep(BaseModel):
    """One operation of a process family's routing template."""

    kind: str  # the work-center kind that runs it
    description: str
    # which recognised features the step makes: all of them, the holes only, or none
    makes: Literal["all", "holes", "none"] = "none"
    # holes: only when the part has holes; inserts: only when the print calls for inserts
    # anneal: the print spec asks for annealing; structural: a load-bearing printed part
    # cored: only when the material is a cored sandwich; supports: only when supports/depowdering are needed
    when: Literal["always", "holes", "inserts", "dxf", "anneal", "structural", "cored", "supports"] = "always"


class FamilyCheck(BaseModel):
    """A process-specific inspection characteristic the family adds (wall thickness, tap test)."""

    description: str
    gauge: str = "visual"
    what: Literal["thickness", "attribute", "mass", "count"] = "attribute"
    points: int | None = None  # measured at this many points (thickness)


class ProcessFamily(BaseModel):
    """A process family: how a non-machined part is made and inspected. Built-in families
    live in mfgr.families; a shop may declare its own (or override a built-in by id)."""

    id: str
    name: str
    steps: list[FamilyStep]
    checks: list[FamilyCheck] = Field(default_factory=list)
    # auto-detection: material words that mark the family (e.g. "PETG", "GFRP")
    material_keywords: list[str] = Field(default_factory=list)
    machined: bool = False  # True: the machining rules route it (envelope limits apply)


class TitleBlockOptions(BaseModel):
    """Extra title-block fields and output metadata the shop wants on every sheet."""

    owner: str | None = None  # owner / IP holder printed on the sheet
    show_mass: bool = False  # print the part mass (model volume x material density)
    show_variant: bool = False  # print PartInput.variant
    show_project: bool = False  # print PartInput.project
    draft_watermark: bool = True  # a DRAFT-stamped review copy is served until the draft is approved
    pdf_creator: str | None = None  # neutral PDF creator; None == the generator's own name
    pdf_producer: str | None = None  # neutral PDF producer
    pdf_author: str | None = None
    drawn_by: str | None = None  # populates DRAWN cell in title block
    iso_sheets_only: bool = False  # keep sheet selection strictly on ISO A4/A3/A2 (never ANSI C)
    mass_is_estimate: bool = False  # label pre-build mass values as EST / ESTIMATE


class StockForm(BaseModel):
    """A form the shop stocks a material in, with the sizes it keeps (plate / sheet
    thickness, round bar diameter, rectangular bar smaller side), in mm."""

    form: StockKind
    sizes_mm: list[float] = Field(default_factory=list)


class Material(BaseModel):
    code: str
    name: str
    density_g_cm3: float = Field(gt=0, allow_inf_nan=False)
    machinability: float = Field(gt=0, allow_inf_nan=False)  # 1.0 = 6061-T6 baseline; lower = harder
    mrr_cm3_per_min_baseline: float = Field(default=30.0, gt=0, allow_inf_nan=False)
    # shop-file extras (mfgr.shopconf)
    aliases: list[str] = Field(default_factory=list)  # other names prints use for it
    cutting_class: str | None = None  # whose cutting data to use (a code in mfgr.routing.shop.CUTTING_DATA)
    forms: list[StockForm] = Field(default_factory=list)  # empty = any form
    carbon_item: str | None = None  # readable id of the Carbon Material item (overrides the mapping file)
    stock_price_per_kg: float | None = None  # optional stock material price per kg
    stock_price_per_m2: float | None = None  # optional sheet/laminate stock price per m2
    is_cored: bool = False  # True for foam/honeycomb cored sandwich laminates requiring edge sealing


class Process(BaseModel):
    id: str
    name: str
    carbon_id: str | None = None  # the Carbon process (overrides the mapping file)


class Finish(BaseModel):
    """A finish or process the shop routes from the part's finish text, in house or
    outside. ``keywords`` match a clause of the finish text the built-in rules do not
    already route."""

    id: str
    name: str
    keywords: list[str] = Field(default_factory=list)
    work_center_id: str
    supplier: str | None = None
    lead_days: float | None = None
    cost_basis: Literal["per_part", "per_lot", "per_kg", "per_m2"] = "per_part"
    unit_cost: float | None = None
    minimum_cost: float | None = None
    carbon_supplier_process_id: str | None = None


class WorkholdingRule(BaseModel):
    """How the shop holds a part for a setup the drafter cannot see the fixture of:
    ``flip`` (op 2 on a machined profile with no parallel flats) or ``five_axis`` (the
    3+2 setup). Applies to parts whose largest size is at most ``max_part_mm``."""

    setup: Literal["flip", "five_axis"]
    fixture: str  # what the routing says: "soft jaws", "pin fixture", "dovetail fixture plate"
    work_center_id: str | None = None  # None: any work center of the setup's kind
    max_part_mm: float | None = None  # None: any size


ToolKind = Literal["spot", "drill", "tap", "cbore", "em", "rough_em", "finish_em", "face_mill", "chamfer_mill",
                   "ball_em", "turn_rough", "turn_finish"]


class ShopTool(BaseModel):
    """A cutting tool the shop keeps, and the Carbon tool item it stands for. The routing
    names the tools an operation needs by kind and size (``mfgr.routing.physics``); a need
    matches a row of the same kind whose diameter agrees (kinds without a size match a row
    with no diameter)."""

    id: str
    name: str = ""
    kind: ToolKind
    diameter_mm: float | None = None
    carbon_item: str | None = None  # readable id of the Carbon item of type Tool


class ToleranceStep(BaseModel):
    up_to_mm: float | None  # None: and above
    plus_minus: float = Field(ge=0, allow_inf_nan=False)


class DraftingProfile(BaseModel):
    """The shop's drafting defaults: the title-block general tolerance table and notes."""

    standard: str = "ASME Y14.5-2018"
    units: Literal["mm", "in"] = "mm"
    projection: Literal["third", "first"] = "third"
    linear: list[ToleranceStep] = Field(default_factory=list)
    edges: list[ToleranceStep] = Field(default_factory=list)  # radii and chamfers
    angles: list[ToleranceStep] = Field(default_factory=list)  # by shorter leg length, +/- degrees
    bend_deg: float = 1.0
    edge_break: str = "0.1-0.3"
    notes: list[str] = Field(default_factory=list)


class ReviewRule(BaseModel):
    """A shop-level review rule: one kind of decision accepted as drafted on every draft
    (mfgr.api.decisions). Never covers failed checks, missing print data, the drawing gate or
    approval; who set it and when travel with it."""
    id: str
    name: str
    # general_tolerance: the draft's general tolerance block confirmation
    # no_history: time estimates with no similar past part / no history at the work center
    # estimate_gap: time estimates whose sources disagree by at most max_gap_pct
    cause: Literal["general_tolerance", "no_history", "estimate_gap"]
    max_gap_pct: float | None = Field(default=None, gt=0, le=100, allow_inf_nan=False)
    created_by: str
    created_at: str
    reason: str | None = None

    @model_validator(mode="after")
    def _validate_cause_gap(self) -> "ReviewRule":
        if self.cause == "estimate_gap":
            if self.max_gap_pct is None or not (0.0 < self.max_gap_pct <= 100.0):
                raise ValueError("estimate_gap rule requires max_gap_pct in (0, 100]")
        elif self.max_gap_pct is not None:
            raise ValueError(f"{self.cause} rule must not define max_gap_pct")
        return self


#: assembly release gates (ASM-08..ASM-13) configurable per process pack (block by default)
ASSEMBLY_GATES = ("ASM-08", "ASM-09", "ASM-10", "ASM-11", "ASM-12", "ASM-13")
GateMode = Literal["block", "warn"]


class AssemblyGatePolicy(BaseModel):
    """Per-process-pack assembly gate overrides and access envelope settings.
    Any gate not listed stays ``block`` (blocking for release unless waived)."""

    process_pack: str = "default"
    gates: dict[str, GateMode] = Field(default_factory=dict)
    hand_envelope_mm: tuple[float, float, float] | None = None
    tool_diameter_mm: float | None = None
    tool_reach_mm: float | None = None


class ShopConfig(BaseModel):
    """The shop: work centers, materials, rules and drafting defaults. Every work center's
    kind must be a built-in kind, a declared WorkCenterKind or a built-in family kind."""

    name: str
    work_centers: list[WorkCenter]
    materials: list[Material]
    rules: list[str] = Field(default_factory=list)  # ids of enabled shop rules
    # True: labor and machine rates are fully burdened (plant overhead included), so no
    # separate overhead rate is needed. False/unset: overhead comes per work center
    # (physics.overhead_rate_per_hr) or a release warns that it is unmapped.
    rates_include_overhead: bool = False
    processes: list[Process] = Field(default_factory=list)
    finishes: list[Finish] = Field(default_factory=list)
    drafting: DraftingProfile | None = None
    review_rules: list[ReviewRule] = Field(default_factory=list)
    workholding: list[WorkholdingRule] = Field(default_factory=list)  # the shop's fixture defaults
    tools: list[ShopTool] = Field(default_factory=list)  # cutting tools mapped to Carbon tool items
    # shop-declared work-center kinds (with their time models) and process families
    work_center_kinds: list[WorkCenterKind] = Field(default_factory=list)
    process_families: list[ProcessFamily] = Field(default_factory=list)
    # receiving checks every bought item gets; None == mfgr.families.receiving.DEFAULT_CHECKS
    receiving_checks: list[str] | None = None
    receiving_mass_tol_pct: float = 5.0  # mass check band on bought items, +/- percent
    title_block: TitleBlockOptions | None = None
    printing: PrintShop | None = None  # printers, plates and per-material print defaults
    assembly_gates: list[AssemblyGatePolicy] = Field(default_factory=list)  # ASM-08..13 per process pack
    insert_hole_max_mm: float = 40.0  # max hole diameter (mm) eligible for potted inserts/bushes
    currency: str = "USD"  # ISO-4217 currency code for quotes & traveler costing
    erp_label: str = "ERP"  # display name for the connected ERP / release target


# ---------- drafts ----------

class Confidence(BaseModel):
    score: float  # 0..1, calibrated
    ready: bool  # score above the proven threshold AND all checks passed
    reasons: list[str] = Field(default_factory=list)  # why flagged, human readable
    estimates: dict[str, float] = Field(default_factory=dict)  # e.g. physics/model/nearest times


class Operation(BaseModel):
    seq: int  # 10, 20, 30 ...
    work_center_id: str
    process_id: str
    description: str
    setup_min: float
    run_min_per_part: float  # labor-run per part
    machine_min_per_part: float
    feature_ids: list[str] = Field(default_factory=list)
    inspection_characteristic_ids: list[str] = Field(default_factory=list)
    confidence: Confidence


class RoutingAlternative(BaseModel):
    """A setup plan the draft priced and did not choose (e.g. 3-axis op1/op2/side setups
    vs one 5-axis clamping), so the engineer sees the runner-up and why."""

    label: str
    operations: list[str]  # "work center: description" per machining op
    setups: int
    machine_min_per_part: float
    cost_per_part: float  # (setup cost / lot + run cost), shop rates
    lot_quantity: int
    chosen: bool = False


class Routing(BaseModel):
    part_number: str
    revision: str
    # the process family the draft was routed as (mfgr.families); None == machined (older drafts)
    family: str | None = None
    operations: list[Operation]
    questions: list[str] = Field(default_factory=list)  # missing info the engineer must answer
    # draft-level decisions the approver confirms once (no shop history behind the times)
    confirmations: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)  # draft-level facts, no decision
    alternatives: list[RoutingAlternative] = Field(default_factory=list)  # setup plans priced (chosen first)
    print_spec: PrintSpec | None = None  # printed parts: the resolved print settings, with their sources


class SamplingRule(BaseModel):
    kind: Literal["all", "first_last", "every_n", "aql"]
    n: int | None = Field(default=None, ge=1)
    aql: float | None = Field(default=None, gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _validate_rule_params(self) -> "SamplingRule":
        if self.kind == "every_n" and self.n is None:
            raise ValueError("every_n sampling rule requires n >= 1")
        if self.kind == "aql" and self.aql is None:
            raise ValueError("aql sampling rule requires aql > 0")
        return self


class BasicLocation(BaseModel):
    feature_id: str
    x: float
    y: float
    z: float


class Measure(BaseModel):
    """What a plan row measures, as data (the drawing places one dimension per Measure
    and never reads the description). Filled by the inspection plan for every row."""

    quantity: Literal["size", "location", "pitch", "angle", "thread", "form", "orientation", "position", "runout",
                      "surface", "weld", "count"]
    # size / pitch / location: diameter | width | length | depth | thickness | height | radius | chamfer |
    # across_flats | overall | pcd | pitch | distance | offset; a geometric control: its name (flatness, ...)
    what: str | None = None
    feature_ids: list[str] = Field(default_factory=list)  # every feature covered (all n of a pattern)
    from_ref: str | None = None  # datum letter ("C") or feature id ("F006") the value runs from
    # when from_ref is None: the part's envelope face it runs from ("from the left end face" = "-x")
    from_face: Literal["-x", "+x", "-y", "+y", "-z", "+z"] | None = None
    # model axes; "axial" = along the feature's own axis (a depth); None for a diameter
    direction: Literal["x", "y", "z", "axial", "radial"] | tuple[float, float, float] | None = None
    scope: Literal["individual", "pattern"] = "individual"
    n: int | None = None  # pattern size when scope == "pattern"
    datums: list[str] = Field(default_factory=list)  # the frame as cited (common datums "A-B"), = datum_refs


class Characteristic(BaseModel):
    id: str  # "C001" — same id on drawing balloon, plan row, Carbon characteristic
    feature_id: str | None = None
    description: str  # "Hole dia 10.00"
    nominal: float
    plus: float = Field(ge=0, allow_inf_nan=False)
    minus: float = Field(ge=0, allow_inf_nan=False)
    unit: Literal["mm", "deg", "kg", "ea"] = "mm"
    gauge: str  # "caliper", "pin gauge", "bore gauge", "CMM", "height gauge", "thread gauge"
    sampling: SamplingRule
    operation_seq: int | None = None
    critical: bool = False
    confidence: Confidence
    feature_ids: list[str] = Field(default_factory=list)  # every feature it covers (a 4X pattern lists all 4)
    # where the tolerance came from; "general" = the shop's general tolerance block
    source: Literal["pmi", "drawing", "default", "engineer", "general"] | None = None
    count: int | None = None  # pattern size: one characteristic, one (range) balloon, n features
    kind: str | None = None  # gauge class: hole_diameter, position, profile, ... (drawing symbol choice)
    zone: Literal["diameter"] | None = None  # geometric tolerance with a cylindrical zone
    datum_refs: list[str] = Field(default_factory=list)  # DRF letters a geometric tolerance refers to
    datum: str | None = None  # this row's feature is that print datum (its size row carries the datum symbol)
    basic: list[BasicLocation] = Field(default_factory=list)  # true-position basic dims from the DRF origin
    requirement: str | None = None  # the Requirement.feature it carries (print requirement)
    pattern: dict[str, float | None] | None = None  # bolt circle basics: pcd, start_angle_deg, pitch_angle_deg
    # what a reviewer reads: no feature ids (they are in feature_ids), no model-axis words,
    # always the value; a geometric tolerance reads "Flatness 0.05", never +/-. The
    # description keeps the drafting detail the drawing matches on.
    label: str | None = None
    measure: Measure | None = None  # what the row measures, structured (absent in older plans)


class Datum(BaseModel):
    """One datum of the plan's datum reference frame. Positions are basic dimensions
    from the DRF origin (A plane height, B axis / plane, C clocking) in part axes."""

    letter: str  # "A", "B", "C"
    kind: Literal["plane", "axis"]
    feature_id: str | None = None
    origin: Vec3 | None = None  # a point on the plane / axis
    direction: Vec3 | None = None  # plane normal or axis direction
    source: Literal["pmi", "engineer", "draft"] = "draft"  # draft = chosen by the drafter, to confirm
    note: str = ""
    clocking: bool = False  # an axis that only stops rotation about the previous axis datum (pattern mate)


class InspectionPlan(BaseModel):
    part_number: str
    revision: str
    kind: Literal["first_article", "receiving"] | None = None  # receiving: a bought item's plan
    characteristics: list[Characteristic]
    datums: list[Datum] = Field(default_factory=list)  # datum reference frame (A, B, C)
    # draft-level decisions the approver confirms once (not one flag per line)
    confirmations: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)  # draft-level facts, no decision (no PMI in the model)


class DrawingDimension(BaseModel):
    characteristic_id: str | None
    view: str
    text: str
    balloon: int | None = None


class Drawing(BaseModel):
    part_number: str
    revision: str
    sheet: Literal["A3", "A4", "A2", "B", "C"] = "A3"
    views: list[str]  # "front", "top", "right", "iso", "section_A"
    dimensions: list[DrawingDimension]
    svg_path: str
    pdf_path: str
    dxf_path: str
    checks: dict[str, bool] = Field(default_factory=dict)  # e.g. all_characteristics_dimensioned
    confidence: Confidence = Field(default_factory=lambda: Confidence(score=0.0, ready=False))
    # False: no drawing is needed (a bought item); the drawing gate does not apply
    required: bool = True
    # checker rules the drafter could not meet with a meaningful view, with the reason
    # ("LAY-07: plain plate, no feature group worth a detail"); shown, never silent
    waivers: list[str] = Field(default_factory=list)


class DraftStatus(str, Enum):
    drafted = "drafted"
    in_review = "in_review"
    approved = "approved"
    releasing = "releasing"
    released = "released"
    failed = "failed"
    withdrawn = "withdrawn"  # an unreleased draft taken out of review (audited); never a released one


class Draft(BaseModel):
    id: str
    part: PartInput
    geometry: PartGeometry
    routing: Routing
    inspection: InspectionPlan
    drawing: Drawing
    status: DraftStatus = DraftStatus.drafted
    approved_by: str | None = None
    approved_at: str | None = None
    approval_sha256: str | None = None  # approval_hash() of the content the approver signed
    edits: list[dict] = Field(default_factory=list)  # every reviewer edit, kept as training data


def answered_questions(d: Draft) -> dict[str, dict]:
    """Routing questions a reviewer answered with a reason, by their text: {text: {by, at, reason}}.
    Kept in the edits by text, so a re-draft that asks the same question keeps the answer and a
    changed question is asked again."""
    return {e["text"]: e for e in d.edits if e.get("kind") == "question_answer" and e.get("text")}


def open_questions(d: Draft) -> list[str]:
    """Routing questions not yet answered with a reason (a part-field answer re-drafts them away)."""
    done = answered_questions(d)
    return [q for q in d.routing.questions if q not in done]


APPROVAL_FIELDS = {"status", "approved_by", "approved_at", "approval_sha256"}

#: derived or host-local path fields that must not invalidate approval on harmless regeneration
ARTIFACT_PATH_FIELDS: dict[str, set[str]] = {
    "part": {"step_path", "cut_dxf_path", "drawing_pdf", "dxf_file"},
    "geometry": {"source_file", "glb_path"},
    "drawing": {"svg_path", "pdf_path", "dxf_path"},
}

#: fields added after drafts were first signed, with their defaults: left out of the hash
#: while at the default so an existing approval keeps its signature
_LATER_DEFAULTS = {
    "part": {"drawing_pdf": None, "make_buy": "make", "supplier": None, "mpn": None, "mass_kg": None,
             "receiving_checks": [], "process_family": None, "dxf_controlled": False, "dxf_file": None,
             "cad_controlled": False, "cad_profile_tol_mm": None,
             "shell_thickness_mm": None, "shell_thickness_tol_mm": None,
             "mass_tol_pct": None, "mass_is_estimate": False,
             "warp_direction": None, "revisions": [], "general_tol_note": None,
             "project": None, "customer": None, "variant": None,
             "print_spec": None, "release_after": [], "spec": None, "unit": None,
             "cure_min": None, "shelf_life_days": None, "storage_temp": None,
             "facility": "", "unit_cost": None, "currency": "", "ply_schedule": "", "cure_cycle": "",
             "kit_qty": None, "cut_dxf_path": "", "serialized": False, "critical": False,
             "flight_critical": False},
    "geometry": {"obb_size_mm": None, "prismatic_polygonal": False, "arc_sweep_deg": None,
                 "is_planar_constant_thickness": None, "largest_flat_axis": None, "needs_supports": None},
    "routing": {"family": None, "print_spec": None},
    "inspection": {"kind": None},
    "drawing": {"required": True},
}


def approval_hash(draft: Draft) -> str:
    """sha256 of what an approver signs: content plus edit log, excluding derived artifact paths."""
    import hashlib
    import json

    body = draft.model_dump(mode="json", exclude=APPROVAL_FIELDS)
    for sec, path_fields in ARTIFACT_PATH_FIELDS.items():
        got = body.get(sec)
        if isinstance(got, dict):
            for f in path_fields:
                got.pop(f, None)
    for sec, defaults in _LATER_DEFAULTS.items():  # drafts signed before a field keep their hash
        got = body.get(sec)
        if isinstance(got, dict):
            for k, v in defaults.items():
                if k in got and got[k] == v:
                    got.pop(k)
    if not body.get("edits"):
        body.pop("edits", None)
    else:
        body["edits"] = hashlib.sha256(
            json.dumps(body["edits"], sort_keys=True, default=str).encode()
        ).hexdigest()
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


#: what approval_hash left out before the edit log was signed and artifact paths were dropped
LEGACY_APPROVAL_FIELDS = APPROVAL_FIELDS | {"edits"}


def legacy_approval_hash(draft: Draft) -> str:
    """The hash approvals were signed with before the edit log joined it: the whole draft except
    status, approval and edit log, artifact paths included. Kept so those approvals still verify."""
    import hashlib
    import json

    body = draft.model_dump(mode="json", exclude=LEGACY_APPROVAL_FIELDS)
    for sec, defaults in _LATER_DEFAULTS.items():
        got = body.get(sec)
        if isinstance(got, dict):
            for k, v in defaults.items():
                if k in got and got[k] == v:
                    got.pop(k)
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def approval_hash_matches(draft: Draft, signed: str | None) -> bool:
    """True when ``signed`` is the draft's content hash under the current rule or the legacy one
    (approvals stored before the edit log was signed)."""
    if not signed:
        return False
    s = signed.strip().lower()
    return s == approval_hash(draft) or s == legacy_approval_hash(draft)


#: identities the app itself writes for events no person performed (audit rows, unsigned
#: local mode). Matched exactly: names are never guessed from a prefix ("System Safety
#: Engineer" and "Botha" are people); a machine actor is told apart by the directory's
#: explicit ``kind`` instead.
RESERVED_ACTORS = frozenset({"system", "anonymous", "unknown", "unnamed", "unnamed (local mode)"})


def approver_problem(name: str | None, directory: list[dict] | None = None) -> str | None:
    """Why ``name`` cannot sign an approval (None == it can): it must name a person, not a
    script, a path or one of the app's own placeholder identities. With a ``directory`` the
    name must resolve to an entry whose ``kind`` is "human"."""
    who = (name or "").strip()
    if not who:
        return "no named approver"
    if "/" in who or "\\" in who or who.lower().endswith(".py"):
        return f"approver {who!r} is a script or path, not a person"
    low = who.lower()
    if low in RESERVED_ACTORS:
        return f"approver {who!r} is a placeholder identity, not a person"
    if directory is not None:
        resolved = False
        for entry in directory:
            if entry.get("name", "").lower() == low:
                resolved = True
                if entry.get("kind") != "human":
                    return f"approver {who!r} is not a human identity"
                break
        if not resolved:
            return f"approver {who!r} does not resolve to a known human"
    return None


_RELEASABLE_STATUSES = frozenset({
    DraftStatus.approved, DraftStatus.releasing, DraftStatus.released,
})


def approval_problems(draft: Draft) -> list[str]:
    """Why ``draft`` does not carry a real approval (empty == it does): a named approver, an
    approval time, a signed hash that still matches the content, and a releasable status.
    Every release path refuses a draft with problems here, whatever the backend."""
    from datetime import datetime

    out: list[str] = []
    bad = approver_problem(draft.approved_by)
    if bad:
        out.append(bad)
    try:
        datetime.fromisoformat(str(draft.approved_at or "").replace("Z", "+00:00"))
    except ValueError:
        out.append("no approval time")
    if not draft.approval_sha256:
        out.append("no signed content hash")
    elif not approval_hash_matches(draft, draft.approval_sha256):
        out.append("content changed after it was approved (signed hash does not match); approve again")
    status = draft.status
    if status not in _RELEASABLE_STATUSES:
        out.append(f"draft status {status!r} not releasable")
    return out


class ReleaseResult(BaseModel):
    draft_id: str
    ok: bool
    carbon_item_id: str | None = None
    carbon_make_method_id: str | None = None
    carbon_operation_ids: list[str] = Field(default_factory=list)
    carbon_inspection_plan_id: str | None = None
    calls: int = 0
    error: str | None = None
    readback_diff: list[str] = Field(default_factory=list)  # empty == Carbon matches the draft exactly
    # Carbon master-data differences (never written) and release flags left for people
    # (e.g. outside processing with no supplier, unmapped stock material).
    warnings: list[str] = Field(default_factory=list)
    # files Carbon was asked to hold for the item (published name -> bytes); None when the
    # backend has no attach step or the release stopped before it
    documents: dict[str, int] | None = None
