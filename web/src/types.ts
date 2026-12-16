// Mirrors src/mfgr/model.py. Units: mm, minutes.

export interface Vec3 { x: number; y: number; z: number }
export interface BBox { min: Vec3; max: Vec3 }

export type FeatureKind =
  | "through_hole" | "blind_hole" | "threaded_hole" | "counterbore" | "pocket" | "slot"
  | "step" | "planar_face" | "outer_profile" | "turned_diameter" | "chamfer" | "fillet" | "bend" | "gusset" | "weld" | "plate";

export type DimensionUnit = "mm" | "in" | "deg" | "kg" | "ea";
export type ToleranceSource = "pmi" | "drawing" | "default" | "engineer" | "general";

export interface Tolerance { plus: number; minus: number; source: ToleranceSource }

export interface Feature {
  id: string;
  kind: FeatureKind;
  face_ids: number[];
  params: Record<string, number>;
  axis?: Vec3 | null;
  location?: Vec3 | null;
  tolerance?: Tolerance | null;
}

export type StockKind = "plate" | "bar_round" | "bar_rect" | "sheet" | "tube";

export interface PartGeometry {
  source_file: string;
  units: "mm" | "in";
  bbox: BBox;
  volume_mm3: number;
  surface_area_mm2: number;
  face_count: number;
  is_rotational: boolean;
  is_sheet_metal: boolean;
  sheet_thickness_mm?: number | null;
  stock: StockKind;
  stock_size_mm: [number, number, number];
  removed_volume_mm3: number;
  features: Feature[];
  has_pmi: boolean;
  glb_path?: string | null;
}

export interface PrintSpec {
  printer?: string | null;
  process?: "FDM" | "SLS" | "MJF" | string | null;
  material?: string | null;
  grade?: string | null;
  nozzle_mm?: number | null;
  layer_mm?: number | null;
  walls?: number | null;
  top_layers?: number | null;
  bottom_layers?: number | null;
  infill_pct?: number | null;
  infill_pattern?: string | null;
  orientation?: "+x" | "-x" | "+y" | "-y" | "+z" | "-z" | string | null;
  supports?: string | null;
  post?: string[];
  structural?: boolean | null;
  load_direction?: string | [number, number, number] | null;
  load_n?: number | null;
  design_load_n?: number | null;
  slicer_min?: number | null;
  sources?: Record<string, string>;
}

export interface PartInput {
  part_number: string;
  revision: string;
  description: string;
  material?: string | null;
  quantity?: number | null;
  finish?: string | null;
  step_path: string;
  /** print tolerances; characteristics that match one take its limits */
  requirements?: Requirement[];
  /** print notes, datums as "Datum A = ..." */
  notes?: string[];
  /** the shop's own drawing PDF, released in place of the generated sheet (null: the generated one) */
  drawing_pdf?: string | null;
  /** "buy": source-control/envelope drawing; "consumable": spec sheet */
  make_buy?: "make" | "buy" | "consumable";
  supplier?: string | null;
  mpn?: string | null;
  mass_kg?: number | null;
  receiving_checks?: string[];
  /** declared process family (machined, routed_panel, printed, moulded_shell, wound_tube, ...) */
  process_family?: string | null;
  dxf_controlled?: boolean;
  dxf_file?: string | null;
  cut_dxf_path?: string | null;
  shell_thickness_mm?: number | null;
  project?: string | null;
  customer?: string | null;
  variant?: string | null;
  spec?: string | null;
  unit?: string | null;
  cure_min?: number | null;
  shelf_life_days?: number | null;
  storage_temp?: string | null;
  facility?: string | null;
  unit_cost?: number | null;
  currency?: string | null;
  ply_schedule?: string | null;
  cure_cycle?: string | null;
  kit_qty?: number | null;
  serialized?: boolean;
  print_spec?: PrintSpec | null;
}

export interface Requirement {
  feature: string;
  nominal: number;
  plus: number;
  minus: number;
  unit?: DimensionUnit;
  critical?: boolean;
  note?: string | null;
  source?: ToleranceSource;
}

export interface Confidence {
  score: number;
  ready: boolean;
  reasons: string[];
  estimates: Record<string, number>;
  confirmed?: boolean;
  reason_codes?: string[];
}

export interface Operation {
  seq: number;
  work_center_id: string;
  process_id: string;
  description: string;
  setup_min: number;
  run_min_per_part: number;
  machine_min_per_part: number;
  feature_ids: string[];
  inspection_characteristic_ids: string[];
  confidence: Confidence;
}

export interface Routing {
  part_number: string;
  revision: string;
  /** the process family it was routed as; "buy" for a bought item; null = machined */
  family?: string | null;
  print_spec?: PrintSpec | null;
  operations: Operation[];
  questions: string[];
  /** draft-level decisions confirmed once (no shop history behind the times) */
  confirmations?: string[];
  notes?: string[];
}

export interface SamplingRule { kind: "all" | "first_last" | "every_n" | "aql"; n?: number | null; aql?: number | null }

export interface Characteristic {
  id: string;
  feature_id?: string | null;
  description: string;
  nominal: number;
  plus: number;
  minus: number;
  unit: DimensionUnit;
  gauge: string;
  sampling: SamplingRule;
  operation_seq?: number | null;
  critical: boolean;
  confidence: Confidence;
  /** the reviewer's text: no feature ids, no model-axis words; falls back to description */
  label?: string | null;
  /** where the tolerance came from; "general" = the shop's general tolerance block */
  source?: ToleranceSource | null;
}

export interface InspectionPlan {
  part_number: string;
  revision: string;
  /** "receiving": a bought item's receiving inspection */
  kind?: "first_article" | "receiving" | null;
  characteristics: Characteristic[];
  /** draft-level decisions confirmed once (general tolerance block, +/- locations, sampling) */
  confirmations?: string[];
  /** draft-level facts, no decision (no PMI in the model) */
  notes?: string[];
}

export interface DrawingDimension { characteristic_id: string | null; view: string; text: string; balloon?: number | null }

export interface Drawing {
  part_number: string;
  revision: string;
  sheet: "A3" | "A4" | "A2" | "B" | "C";
  waivers?: string[];
  views: string[];
  dimensions: DrawingDimension[];
  svg_path: string;
  pdf_path: string;
  dxf_path: string;
  checks: Record<string, boolean>;
  confidence: Confidence;
  /** false: no drawing is needed (a bought item) */
  required?: boolean;
}

export interface EditEntry {
  kind?: string;
  at?: string;
  timestamp?: string;
  time?: string;
  by?: string;
  action?: string;
  field?: string | null;
  old?: unknown;
  new?: unknown;
  text?: string;
  reason?: string;
  rule?: string;
  index?: number;
  ref?: string;
  resolved?: boolean;
  [k: string]: unknown;
}

export type DraftStatus = "drafted" | "in_review" | "approved" | "releasing" | "released" | "failed" | "withdrawn";

export interface Draft {
  id: string;
  part: PartInput;
  geometry: PartGeometry;
  routing: Routing;
  inspection: InspectionPlan;
  drawing: Drawing;
  status: DraftStatus;
  approved_by?: string | null;
  approved_at?: string | null;
  edits: EditEntry[];
  /** From the API view: what needs the engineer, open re-draft merges, the signed approval. */
  flags?: Flag[];
  merges?: Merge[];
  shop_findings?: { message: string; fix: { section: string; row: string | null; action: string; field: string | null; label: string; href: string; prefill: Record<string, unknown> | null; reason?: string } }[];
  /** MFGR_INDEPENDENT_APPROVAL: nobody who edited, confirmed or answered in this revision may approve it */
  independent_approval?: boolean;
  /** who edited, confirmed or answered in this revision (filled when independent approval is on) */
  authors?: string[];
  /** distinct decisions left (questions, unexplained flagged lines, confirmations) */
  decisions?: Decisions;
  approval?: { approved_by: string; approved_at: string; content_sha256: string; accepted: (AcceptedLine | string)[] } | null;
  /** what stands between the drawing and approval (service.drawing_gate) */
  drawing_gate?: DrawingGate;
  /** the checker verdict recorded with the sample data (hero_mock.py) */
  drawing_checker?: CheckerVerdict;
  /** an approval that no longer holds: the draft or its drawing changed after it */
  approval_void?: ApprovalVoid | null;
  /** approved as "release without drawing": the release carries the STEP only */
  release_without_drawing?: boolean;
  /** processes open questions ask for that the routing has no operation for */
  missing_operations?: string[];
  /** content-addressed files (immutable): URLs like /blobs/<sha256>.<ext>, already prefixed with the API root */
  assets?: DraftAssets;
  /** the last successful release: the target system's ids */
  release?: ReleaseRecord | null;
}

/** The checker gate on a drawing sheet: 0 critical, 0 major, at most 2 minor. ok null: not checked. */
export interface CheckerVerdict { ok: boolean | null; critical?: number; major?: number; minor?: number; error?: string;
  /** the sheet checker has not answered yet (the verdict is coming, not a failure) */
  pending?: boolean; note?: string }

export interface DraftAssets { glb?: string; glb_lod?: string; thumb_light?: string; thumb_dark?: string; svg?: string; svg_draft?: string; pdf?: string; pdf_draft?: string; dxf?: string }

export interface DrawingGate {
  /** the generated sheet's own checks that failed (the generator's problem: release without it) */
  checks_failed: string[];
  checker: CheckerVerdict;
  /** file name of the shop's own drawing PDF, released in place of the generated sheet */
  attached?: string | null;
}

export interface ApprovalVoid {
  approved_by: string | null;
  approved_at: string | null;
  reason: string;
  voided_at?: string;
  voided_by?: string;
}

export interface ReleaseRecord {
  backend: string;
  requested_by: string;
  at: string;
  carbon_item_id: string | null;
  carbon_make_method_id: string | null;
  carbon_operation_ids: string[];
  carbon_inspection_plan_id: string | null;
  warnings: string[];
  /** link to the part in the Carbon web app, when CARBON_APP_URL is set */
  part_url: string | null;
}

/** Distinct decisions left on a draft (the API's `decisions`, open_decisions in service.py). */
export interface Decisions {
  questions: { index: number; text: string; clears: string[]; touches: string[] }[];
  /** flagged lines (and the drawing) no open question explains, in review order */
  lines: string[];
  confirmations: number;
  /** every line that needs a decision, explained by a question or not */
  flagged: number;
  /** 1 while the drawing's checks fail or it has not passed the checker gate */
  drawing?: number;
  count: number;
}

/** One entry of GET /drafts/{id}/flags. */
export interface Flag {
  ref: string;
  kind: "question" | "confirmation" | "operation" | "characteristic" | "drawing";
  label: string;
  reasons: string[];
  score?: number;
  /** false for questions and lines with an open merge: they cannot be accepted as drafted */
  acceptable: boolean;
  /** critical or print-required lines and the drawing: own confirmation and own reason */
  confirm_each: boolean;
  merge?: { field: string; before: unknown; engineer: unknown; redrafted: unknown }[];
  critical?: boolean;
}

/** A re-draft changed a value the engineer edited; resolved by keeping one value. */
export interface Merge {
  kind: "merge";
  id?: string;
  ref: string;
  path?: string;
  field: string;
  before: unknown;
  engineer: unknown;
  redrafted: unknown;
  at: string;
  by: string;
  resolved: null | { at: string; by: string; value: unknown; choice: string };
}

export interface AcceptItem { ref: string; reason?: string | null; confirm?: boolean }
export interface AcceptedLine { ref: string; reason: string; confirmed: boolean }

/** GET /me */
export interface Me {
  user: string | null;
  roles: ("reviewer" | "approver")[];
  mode: "local" | "proxy" | "custom";
  label: string | null;
}

export interface ReleaseResult {
  draft_id: string;
  ok: boolean;
  carbon_item_id?: string | null;
  carbon_make_method_id?: string | null;
  carbon_operation_ids: string[];
  carbon_inspection_plan_id?: string | null;
  calls: number;
  error?: string | null;
  readback_diff: string[];
  warnings?: string[];
}

/** GET /health */
export interface HealthInfo {
  ok: boolean;
  auth_mode: "local" | "proxy" | "custom" | string;
  erp_label: string;
  independent_approval: boolean;
  carbon?: { backend?: string; label?: string | null; is_mock?: boolean } | null;
}

/** GET /api/compare */
export interface ComparePartDiff {
  part_number: string;
  change: "added" | "removed" | "changed";
  base_revision?: string | null;
  target_revision?: string | null;
  base_family?: string | null;
  target_family?: string | null;
  base_mass_kg?: number | null;
  target_mass_kg?: number | null;
  mass_delta_kg?: number | null;
  base_cost?: number | null;
  target_cost?: number | null;
  cost_delta?: number | null;
  base_drawing_ok?: boolean | null;
  target_drawing_ok?: boolean | null;
  fields_changed?: string[];
}

export interface CompareAssemblyDelta {
  root?: string | null;
  base_mass_kg?: number | null;
  target_mass_kg?: number | null;
  mass_delta_kg?: number | null;
  base_cg_mm?: number[] | null;
  target_cg_mm?: number[] | null;
  gates_changed?: { gate: string; base: string; target: string }[];
  clash_delta?: number | null;
  path_delta?: number | null;
  dfa_delta?: number | null;
}

export interface CompareResult {
  base_label: string;
  target_label: string;
  summary: {
    added: number;
    removed: number;
    changed: number;
    unchanged: number;
    mass_delta_kg?: number | null;
    cost_delta?: number | null;
  };
  parts: ComparePartDiff[];
  assembly?: CompareAssemblyDelta | null;
}

/** Row in the parts list. GET /drafts may return full drafts or summaries; api.ts normalises. */
export interface DraftSummary {
  id: string;
  part_number: string;
  revision: string;
  description: string;
  status: DraftStatus;
  /** null when the list endpoint does not report it */
  flags: number | null;
  /** distinct decisions left (a question that clears 8 lines is 1); null when not reported */
  decisions?: number | null;
  questions: number | null;
  /** the drawing's own checks that failed (includes checker critical + major when reported) */
  drawing_checks_failed?: number | null;
  drawing_checks_critical?: number | null;
  drawing_checks_major?: number | null;
  updated_at: string | null;
  /** set for an upload that is still being drafted (or failed drafting) */
  pending: { state: string; error: string | null; filename?: string | null; stage?: string | null } | null;
  /** the sheet checker verdict is not in yet */
  gate_pending?: boolean;
  /** the low-detail model (one mesh) shown while the full model loads */
  glb_lod?: string | null;
  project?: string | null;
  make_buy?: "make" | "buy" | "consumable" | null;
  family?: string | null;
  /** Optional facts, filled when the list endpoint returns full drafts. */
  material?: string | null;
  quantity?: number | null;
  ops?: number | null;
  chars?: number | null;
  features?: number | null;
  faces?: number | null;
  setup_min?: number | null;
  run_min?: number | null;
  machine_min?: number | null;
  /** thumbnail image URLs; when absent the card renders the draft's model.glb */
  thumb?: { light: string; dark: string } | null;
}

/** Row of GET /drafts/{id}/audit (append-only). */
export interface AuditRow {
  seq?: number;
  at: string;
  actor?: string;
  by?: string;
  action: string;
  field?: string | null;
  old?: unknown;
  new?: unknown;
  detail?: unknown;
  reason?: string | null;
  auth?: { mode?: string; roles?: string[] } | null;
}

export function auditActor(r: AuditRow): string | null {
  const a = (r.actor ?? r.by ?? "").trim();
  return a || null;
}

/** Normalised view of GET /jobs/{id}. */
export interface JobState {
  id: string;
  state: "queued" | "running" | "done" | "failed";
  step: number;
  total: number;
  label: string;
  steps: string[] | null;
  result: ReleaseResult | null;
  error: string | null;
}

export type OperationPatch = Partial<Pick<Operation,
  "work_center_id" | "process_id" | "description" | "setup_min" | "run_min_per_part" | "machine_min_per_part">> & { reason?: string };

export type CharacteristicPatch = Partial<Pick<Characteristic,
  "description" | "nominal" | "plus" | "minus" | "unit" | "gauge" | "sampling" | "operation_seq" | "critical" | "feature_id">> & { reason?: string };
