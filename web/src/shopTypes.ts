// Mirrors the shop file (src/mfgr/model.py ShopConfig and its shop-file extras) and the
// /shop API in src/mfgr/api/shop.py. Units: mm, minutes, $/h, g/cm3, days.

import type { Draft, Flag, StockKind } from "./types";

export type WcKind = "saw" | "mill_3ax" | "mill_5ax" | "lathe" | "laser" | "brake" | "weld" | "deburr"
  | "finish" | "inspect" | "cmm" | "pack" | "outside" | string;

export interface WorkCenter {
  id: string;
  name: string;
  process_id: string;
  process_name: string;
  kind: WcKind;
  max_envelope_mm: [number, number, number];
  labor_rate_per_hr: number;
  machine_rate_per_hr: number;
  default_setup_min: number;
  physics?: Record<string, number | boolean | Record<string, number> | null> | null;
  rates_include_overhead?: boolean;
  axes?: number | null;
  facility?: string | null;
  cure_batch_capacity?: number | null;
  carbon_id?: string | null;
}

export interface StockForm { form: StockKind; sizes_mm: number[] }

export interface Material {
  code: string;
  name: string;
  density_g_cm3: number;
  machinability: number;
  mrr_cm3_per_min_baseline: number;
  aliases: string[];
  cutting_class?: string | null;
  forms: StockForm[];
  stock_price_per_kg?: number | null;
  stock_price_per_m2?: number | null;
  is_cored?: boolean;
  carbon_item?: string | null;
}

export interface Process { id: string; name: string; carbon_id?: string | null }

export type CostBasis = "per_part" | "per_lot" | "per_kg" | "per_m2";
export interface Finish {
  id: string;
  name: string;
  keywords: string[];
  work_center_id: string;
  supplier?: string | null;
  lead_days?: number | null;
  cost_basis: CostBasis;
  unit_cost?: number | null;
  minimum_cost?: number | null;
  carbon_supplier_process_id?: string | null;
}

/** A cutting tool the shop keeps; ``carbon_item`` is its Tool item in Carbon (readable id). */
export interface ShopTool {
  id: string;
  name: string;
  kind: string;
  diameter_mm?: number | null;
  carbon_item?: string | null;
}

export interface ToleranceStep { up_to_mm: number | null; plus_minus: number }
export interface DraftingProfile {
  standard: string;
  units: "mm" | "in";
  projection: "third" | "first";
  linear: ToleranceStep[];
  edges: ToleranceStep[];
  angles: ToleranceStep[];
  bend_deg: number;
  edge_break: string;
  notes: string[];
}

export interface ShopConfig {
  name: string;
  /** ISO-4217 shop currency code (e.g. "AUD", "USD", "EUR") */
  currency?: string | null;
  /** display name for the connected ERP / release target (e.g. "ERP") */
  erp_label?: string | null;
  /** max hole diameter (mm) eligible for potted inserts/bushes */
  insert_hole_max_mm?: number;
  /** shop-declared work-center kinds and process families (see mfgr.families) */
  work_center_kinds?: unknown[];
  process_families?: unknown[];
  receiving_checks?: string[] | null;
  receiving_mass_tol_pct?: number;
  title_block?: Record<string, unknown> | null;
  printing?: Record<string, unknown> | null;  // printers, plates and per-material print defaults (mfgr.families.printing)
  work_centers: WorkCenter[];
  materials: Material[];
  rules: string[];
  /** labor and machine rates are fully burdened (plant overhead included): no separate overhead rate */
  rates_include_overhead?: boolean;
  processes: Process[];
  finishes: Finish[];
  tools: ShopTool[];
  drafting: DraftingProfile | null;
  /** shop-level auto-resolve rules (mfgr.api.decisions) */
  review_rules?: ReviewRule[];
  /** the shop's fixture defaults for flips on a machined profile and 3+2 setups */
  workholding?: WorkholdingRule[];
  /** per-process-pack assembly gate overrides (ASM-08..12, mfgr.model.AssemblyGatePolicy) */
  assembly_gates?: AssemblyGatePolicy[];
}

/** "Always accept this kind": one kind of review decision accepted on every draft. */
export interface ReviewRule {
  id: string;
  name: string;
  cause: "general_tolerance" | "no_history" | "estimate_gap";
  max_gap_pct?: number | null;
  created_by: string;
  created_at: string;
  reason?: string | null;
}

export interface WorkholdingRule {
  setup: "flip" | "five_axis";
  fixture: string;
  work_center_id: string | null;
  max_part_mm: number | null;
}

export interface AssemblyGatePolicy {
  process_pack: string;
  gates: Record<string, "block" | "warn">;
  hand_envelope_mm?: [number, number, number] | null;
  tool_diameter_mm?: number | null;
  tool_reach_mm?: number | null;
}

export type Section = "work_centers" | "materials" | "processes" | "finishes" | "tools" | "drafting" | "general";
export type PageSection = "work_centers" | "materials" | "finishes" | "tools" | "drafting" | "time_history" | "review_rules" | "history";

export interface Problem { section: string; row: string | null; field: string | null; message: string }

export interface ShopMeta {
  kinds: string[];
  /** the process families the shop can route (built-in and declared) */
  families?: { id: string; name: string; machined?: boolean }[];
  stock_forms: StockKind[];
  cutting_classes: { code: string; group: string }[];
  cost_bases: CostBasis[];
  physics: { key: string; default: number | boolean | null; type: "number" | "bool" | "map" }[];
  min_rows_wc: number;
  min_rows_model: number;
  sections: string[];
  tool_kinds?: string[];
}

export interface ShopView {
  shop: ShopConfig;
  version: string;
  file: string;
  problems: Problem[];
  carbon: boolean;
  meta: ShopMeta;
}

export interface Affected { draft_id: string; part_number: string; revision: string; project?: string | null; status: string; fixes: string[] }

export interface SectionDiff {
  added: string[];
  removed: string[];
  changed: Record<string, Record<string, { old: unknown; new: unknown }>>;
  reordered?: boolean;
}

export interface SaveResult {
  version: string;
  changed: boolean;
  diff: Record<string, SectionDiff>;
  warnings: Problem[];
  affected: Affected[];
  shop?: ShopConfig;
}

export interface ShopAuditRow {
  seq: number;
  at: string;
  actor: string;
  action: string;
  field: string | null;
  old: unknown;
  new: { version?: string; diff?: SectionDiff; rows?: number; work_centers?: string[]; skipped?: number } | null;
  reason: string | null;
}

export interface TimeHistoryRow {
  work_center_id: string;
  name: string | null;
  kind: string | null;
  actual: number;
  engineer_edit: number;
  rows: number;
  calibrated: boolean;
  unknown?: boolean;
}
export interface TimeHistory {
  file: string;
  total: number;
  used: number;
  edits_used: boolean;
  min_rows_wc: number;
  min_rows_model: number;
  model: boolean;
  first_date: string | null;
  last_date: string | null;
  work_centers: TimeHistoryRow[];
}

export interface HistoryImport { summary: string; imported: number; skipped: string[]; dry_run: boolean; affected: Affected[] }

export interface RedraftResult { draft_id: string; flags_before: number; flags_after: number; cleared: string[] }

/** A shop fix on a flag or finding (src/mfgr/shopconf/links.py). */
export interface ShopFix {
  section: "work_centers" | "materials" | "processes" | "finishes" | "drafting" | "time_history";
  row: string | null;
  action: "add" | "edit" | "import";
  field: string | null;
  label: string;
  href: string;
  prefill: Record<string, unknown> | null;
  reason?: string;
}

type FlagWithFix = Flag & { shop_fix?: ShopFix; shop_fixes?: ShopFix[] };
export interface ShopFinding { message: string; fix: ShopFix }

/** The shop fixes the API put on a draft's flag (by ref), if any. */
export function flagFixes(d: Draft, ref: string): ShopFix[] {
  const f = (d.flags as FlagWithFix[] | undefined)?.find((x) => x.ref === ref);
  return f?.shop_fixes ?? (f?.shop_fix ? [f.shop_fix] : []);
}

/** The shop fix for a question, matched by its text. */
export function questionFix(d: Draft, q: string): ShopFix | null {
  const f = (d.flags as FlagWithFix[] | undefined)?.find((x) => x.kind === "question" && x.label === q);
  return f?.shop_fix ?? null;
}

export function shopFindings(d: Draft): ShopFinding[] {
  return ((d as unknown as { shop_findings?: ShopFinding[] }).shop_findings) ?? [];
}

export const SECTION_LABEL: Record<PageSection | "processes", string> = {
  work_centers: "Work centers",
  materials: "Materials",
  processes: "Processes",
  finishes: "Processes & finishes",
  tools: "Tools",
  drafting: "Drafting profile",
  time_history: "Time history",
  review_rules: "Review rules",
  history: "Change history",
};
