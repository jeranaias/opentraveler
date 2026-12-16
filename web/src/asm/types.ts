// Shapes of the assembly API (src/mfgr/api/assembly.py, src/mfgr/assembly/model.py).

export type AsmKind = "assembly" | "part" | "buy" | "consumable" | "fixture";
export type AsmStatus = "drafted" | "in_review" | "approved" | "releasing" | "released" | "failed";

export interface AsmItem {
  part_number: string;
  revision: string;
  description: string;
  kind: AsmKind;
  make_buy: "make" | "buy";
  unit: string;
  consumable_basis?: string | null;
  mass_kg?: number | null;
  cg_mm?: number[] | null;
  mesh?: string | null;
  supplier?: string | null;
  unit_cost?: number | null;
  lead_days?: number | null;
  partner?: string | null;
  location?: string | null;
  cure_min?: number | null;
  torque_nm?: number | null;
  fixture_for?: string[];
  origin?: string;
}

export interface BomLine {
  id: string;
  parent: string;
  child: string;
  find: number;
  qty: number;
  unit: string;
  placement?: number[] | null;
  ref_des?: string | null;
  notes?: string | null;
  phantom: boolean;
  origin?: string;
}

export interface Bom { root: string; items: Record<string, AsmItem>; lines: BomLine[] }

export interface InspectionPoint {
  id: string;
  characteristic: string;
  kind: string;
  method?: string | null;
  nominal?: number | null;
  plus?: number | null;
  minus?: number | null;
  unit?: string | null;
  limit_text?: string | null;
}

export interface AsmOp {
  seq: number;
  title: string;
  text: string;
  kind: string;
  work_center_id: string;
  consumes: { line: string; qty: number }[];
  works_on: string[];
  fixtures: string[];
  freehand: boolean;
  fit_min_per_part: number;
  fixed_min: number;
  setup_min: number;
  labour_share: number;
  inspection: InspectionPoint[];
  partner?: string | null;
  callouts: string[];
  approach: Record<string, number[]>;
  /** how the work sits for the op (upright, inverted, x_up ...); null keeps the previous op's */
  orientation?: string | null;
  /** line ids a person confirmed are held (clamp, hand) until fixed */
  held?: string[];
  /** line id -> insertion path, world-frame offsets (mm) from the final position, staging first (ASM-10) */
  paths?: Record<string, number[][]>;
  /** line id -> how the builder locates it (ASM-11) */
  /** line id -> the line it moves in with (one move, as one piece) */
  move_with?: Record<string, string>;
  locate?: Record<string, { method: string; features: string; by: string[]; at_mm: number[][]; text: string }>;
  /** optional explicit owning sub-assembly override for 0-part setup ops */
  assembly?: string | null;
  /** fixtures added only after insertion (e.g. clamping/curing jigs) */
  fixtures_after_insert?: string[];
  /** line ids formed/wrapped/laid-up in place (ASM-13) */
  formed_in_place?: string[];
  /** unattended oven/ambient cure minutes separated from attended touch labour */
  unattended_cure_min?: number;
  source: string;
  reasons: string[];
}

export interface AsmQuestion {
  id: string;
  code: string;
  ref: string;
  text: string;
  hint?: string | null;
  answer_kind: string;
  options: string[];
  status: "open" | "proposed" | "answered";
  proposal?: { value: Record<string, unknown>; by: string; at: string; reason?: string | null } | null;
  answer?: { value: Record<string, unknown>; by: string; at: string; reason?: string | null } | null;
}

export interface CheckResult {
  id: string;
  name: string;
  ok: boolean;
  severity: "critical" | "major" | "minor" | "info";
  findings: string[];
  refs: string[];
  mode?: "block" | "warn";
  waived?: boolean;
  waivers?: string[];
}

export interface Suggestion {
  id: string;
  kind: "sequence" | "orientation" | "path" | "locate" | "method";
  op?: number | null;
  line?: string | null;
  summary: string;
  value: Record<string, unknown>;
  reason: string;
  confidence: "high" | "medium" | "low";
  status: "suggested" | "confirmed" | "rejected";
  confirmed_by?: string | null;
  confirmed_at?: string | null;
}

export interface AccessResult {
  op: number;
  line: string;
  kind: "fastener" | "bond" | "hand";
  ok: boolean;
  target_mm: number[];
  direction?: number[] | null;
  blocked_by: string[];
  detail: string;
}

export interface GateWaiver {
  id: string;
  gate: string;
  ref?: string | null;
  op?: number | null;
  op_seq?: number | null;
  part_ref?: string | null;
  role?: string | null;
  reason: string;
  by: string;
  actor_kind?: "human" | "agent" | "service";
  actor_id?: string | null;
  at: string;
}

export interface ReleaseGateStatus {
  id: string;
  name: string;
  status: "passed" | "waived" | "warn" | "blocked";
  mode: "block" | "warn";
  severity: string;
  findings_count: number;
  waivers: Omit<GateWaiver, "gate">[];
  waived_by: string[];
}

export interface ReleaseSummary {
  process_pack: string;
  ready: boolean;
  gates: ReleaseGateStatus[];
  gates_passed: string[];
  gates_waived: string[];
  gates_warned: string[];
  gates_blocked: string[];
  waivers: GateWaiver[];
}

export type DfaCategory = "overlap" | "blocked_path" | "no_access" | "no_locator" | "no_fixture_hold";

export interface DfaFix {
  kind: string;
  label: string;
  action: string;
  cost_impact: "none" | "low" | "medium";
  cost_note: string;
}

export interface DfaFinding {
  id: string;
  category: DfaCategory;
  severity: "critical" | "major" | "minor";
  gate: string;
  op: number;
  line?: string | null;
  part_number?: string | null;
  part_description: string;
  other_part?: string | null;
  title: string;
  detail: string;
  location_mm?: number[] | null;
  suggested_fixes: DfaFix[];
}

export interface DfaReport {
  schema_version: string;
  assembly_id: string;
  root: string;
  revision: string;
  process_pack: string;
  counts: Record<string, number>;
  findings: DfaFinding[];
}

export interface WcHours { setup_min: number; run_min: number; labour_min: number; cure_min?: number; ops: number[]; kind: string; name: string; hours: number; labour_hours: number; cure_hours?: number }

export interface Rollup {
  hours: Record<string, WcHours>;
  total_hours: number;
  labour_hours: number;
  cure_hours?: number;
  unattended_cure_hours?: number;
  cost: { parts: number; labour: number; consumables: number; total: number; unpriced: string[]; currency?: string | null };
  lead: { material_days: number; material_item?: string | null; build_hours: number; critical_path: string[]; total_days: number };
  mass: { kg: number; cg_mm: number[] | null; missing: string[]; unpositioned_mass_kg?: number };
  counts: { items: number; lines: number; ops: number; sub_assemblies: number };
}

export interface KitRow { line: string; find: number; part_number: string; revision: string; description: string; qty: number; unit: string; kind: string; location: string; basis?: string | null; mesh?: boolean }
export interface Kit { seq: number; title: string; kind: string; work_center_id: string; partner?: string | null; rows: KitRow[]; fixtures: { part_number: string; description: string }[] }

export interface DiffRow { change: "added" | "removed" | "changed" | "item"; line?: string; parent?: string; child?: string; qty?: number; unit?: string; reason: string; before?: unknown; after?: unknown; part_number?: string }

export interface BomRow { level: number; find: number | ""; part_number: string; description: string; qty: number; unit: string; kind: AsmKind; line: string; phantom?: boolean; origin?: string }

export interface OpSignoff { status: "open" | "done" | "ncr"; by?: string | null; at?: string | null; actual_min?: number | null; values: Record<string, string>; out_of_limit: string[]; ncr?: string | null; note?: string | null }
export interface SerialUnit { serial: string; mbom_sha256: string; created_at: string; created_by: string; ops: Record<string, OpSignoff> }

export interface MbomChange { seq: number; at: string; by: string; action: string; target: string; before?: unknown; after?: unknown; reason: string }

export interface AssemblyView {
  id: string;
  root: string;
  revision: string;
  project?: string | null;
  currency?: string | null;
  ebom: Bom;
  mbom: Bom;
  changes: MbomChange[];
  operations: AsmOp[];
  questions: AsmQuestion[];
  checks: CheckResult[];
  rollup: Rollup;
  sequence_source: string;
  placements_source: string;
  declared_mass_kg?: number | null;
  declared_cg_mm?: number[] | null;
  mass_tol_pct: number;
  cg_tol_mm: number;
  status: AsmStatus;
  approved_by?: string | null;
  approved_at?: string | null;
  approval_sha256?: string | null;
  serials: SerialUnit[];
  created_at: string;
  notes: string[];
  bom_rows: { ebom: BomRow[]; mbom: BomRow[] };
  diff: DiffRow[];
  kits: Kit[];
  approval_valid: boolean;
  process_pack?: string | null;
  waivers?: GateWaiver[];
  suggestions?: Suggestion[];
  access_checks?: AccessResult[];
  release_summary?: ReleaseSummary;
  dfa?: DfaReport;
  release?: { backend: string; by: string; at: string; sha256?: string | null; mbom_sha256?: string | null; result?: Record<string, unknown> | null } | null;
  shop_work_centers: { id: string; name: string; kind: string }[];
}

export interface AsmCheckSummary { id: string; name: string; ok: boolean; waived?: boolean; severity: string; findings: number }

export interface AsmSummary { id: string; root: string; revision: string; description: string; status: AsmStatus; ops: number; parts: number; serials: number; open_questions: number; checks_failed: number; checks_total?: number; checks_passed?: number; checks_waived?: number; checks?: AsmCheckSummary[]; updated_at: string; project?: string | null; sequence_source: string }

export interface SceneInstance {
  id: string;
  item: string;
  line: string;
  matrix: number[];
  step: number | null;
  approach: number[];
  mesh: boolean;
  kind: string;
  partner?: string | null;
  label: string;
  find: number;
}

export interface SceneFixture {
  mesh: boolean;
  label: string;
  /** where it stands, fixture frame -> product frame (4x4 row-major); null: not placed */
  matrix?: number[] | null;
  /** a block this size (centred in x and y, from z = 0 up) when it has no mesh */
  box_mm?: number[] | null;
  /** a build surface (floor, bench top, board) rather than a jig */
  surface?: boolean;
}

export interface SupportOp {
  context: string;
  orientation: string;
  orientation_label: string;
  /** product frame -> shop frame rotation, 3 x 3 row-major (gravity is shop -Z) */
  rotation: number[];
  /** active fixtures after the op: listed on the op, or carried from the op before */
  fixtures: string[];
  /** fixtures present while parts fly in (excludes fixtures_after_insert) */
  fixtures_during_insert?: string[];
  /** post-insertion clamps/cauls/push-rods revealed only after parts finish seating */
  fixtures_after_insert?: string[];
  supported_by: Record<string, string[]>;
  unsupported: Record<string, string>;
  resting: boolean;
  rests_on: string[];
}

export interface SceneClash {
  kind: "interference" | "path";
  /** path: the line moving in; interference: an instance id */
  a: string;
  /** what it hits / overlaps: an instance id or "fx:<pn>" */
  b: string;
  depth_mm: number;
  fraction?: number | null;
  at?: number[] | null;
  allowed?: string | null;
  text: string;
}

/** Per op, for the player: insertion paths, locating, the method statement, the camera, clashes. */
export interface SceneStep {
  /** line id -> path (world frame, mm offsets from the final position, staging first) */
  paths: Record<string, number[][]>;
  /** lines whose path the sequence gives (the rest are lowered straight down) */
  given: string[];
  /** lines whose path or locating method is an unconfirmed proposer suggestion */
  suggested_paths?: string[];
  suggested_locates?: string[];
  locate: Record<string, { method: string; text: string; by: string[]; at_mm: number[][] }>;
  /** method statement rows: [label, text] */
  method: [string, string][];
  /** view direction from the work (world frame), or null for the default */
  camera: number[] | null;
  clashes: SceneClash[];
}

export interface Scene {
  size_mm: number;
  box: [number[], number[]];
  instances: SceneInstance[];
  fixtures: Record<string, SceneFixture>;
  /** physical support per op (ASM-08): orientation, active fixtures, what holds each new part */
  support?: { checked: boolean; ops: Record<string, SupportOp> };
  /** part number -> immutable mesh URL under /blobs (servers with the asset store) */
  blobs?: Record<string, string>;
  /** per op: paths, locating, method statement, camera and clashes (ASM-09 .. 13) */
  steps?: Record<string, SceneStep>;
  ops: { seq: number; title: string; kind: string; fixtures: string[]; fixtures_after_insert?: string[]; works_on: string[]; partner?: string | null }[];
}

export interface HistoryRow { seq: number; at: string; actor: string; action: string; field?: string | null; old?: unknown; new?: unknown; reason?: string | null }
