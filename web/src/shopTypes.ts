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
  work_center_kinds?: (string | { id: string; name?: string })[];
  process_families?: (string | { id: string; name?: string; machined?: boolean })[];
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
  /** per-process-pack assembly gate overrides (ASM-08..13, mfgr.model.AssemblyGatePolicy) */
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

export type AssemblyGateId = "ASM-08" | "ASM-09" | "ASM-10" | "ASM-11" | "ASM-12" | "ASM-13" | string;
export interface AssemblyGatePolicy {
  process_pack: string;
  gates: Record<AssemblyGateId, "block" | "warn" | "waive" | "off">;
  hand_envelope_mm?: [number, number, number] | null;
  tool_diameter_mm?: number | null;
  tool_reach_mm?: number | null;
}

export type ShopSection = "work_centers" | "materials" | "processes" | "finishes" | "tools" | "drafting" | "general" | "time_history" | "review_rules" | "history";
export type Section = Extract<ShopSection, "work_centers" | "materials" | "processes" | "finishes" | "tools" | "drafting" | "general">;
export type PageSection = Extract<ShopSection, "work_centers" | "materials" | "finishes" | "tools" | "drafting" | "time_history" | "review_rules" | "history">;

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

type FlagWithFix = Flag & { shop_fix?: ShopFix; shop_fixes?: ShopFix[]; question_id?: string };
export interface ShopFinding { message: string; fix: ShopFix }

const SAFE_HASH_ROUTE = /^#\/(?:shop|drafts|assemblies|decisions|releases|settings|compare)(?:[/?#].*)?$/;
const UNSAFE_KEYS = new Set(["__proto__", "constructor", "prototype"]);

export function safeShopFixHref(href: string | null | undefined): string {
  const s = (href ?? "").trim();
  return SAFE_HASH_ROUTE.test(s) ? s : "#/shop";
}

function sanitizePrefill(raw: Record<string, unknown> | null | undefined): Record<string, unknown> | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const out: Record<string, unknown> = {};
  for (const k of Object.keys(raw)) {
    if (!UNSAFE_KEYS.has(k)) out[k] = raw[k];
  }
  return Object.keys(out).length ? out : null;
}

function normalizeShopFix(raw: unknown): ShopFix | null {
  if (!raw || typeof raw !== "object") return null;
  const f = raw as Partial<ShopFix>;
  if (typeof f.label !== "string" || typeof f.section !== "string") return null;
  return {
    section: f.section,
    row: typeof f.row === "string" ? f.row : null,
    action: f.action === "add" || f.action === "import" ? f.action : "edit",
    field: typeof f.field === "string" ? f.field : null,
    label: f.label,
    href: safeShopFixHref(f.href),
    prefill: sanitizePrefill(f.prefill),
    ...(typeof f.reason === "string" ? { reason: f.reason } : {}),
  };
}

/** The shop fixes the API put on a draft's flag (by ref), if any. */
export function flagFixes(d: Draft, ref: string): ShopFix[] {
  const flags = Array.isArray(d.flags) ? (d.flags as FlagWithFix[]) : [];
  const f = flags.find((x) => x && x.ref === ref);
  if (!f) return [];
  const rawList = Array.isArray(f.shop_fixes) ? f.shop_fixes : (f.shop_fix ? [f.shop_fix] : []);
  return rawList.map(normalizeShopFix).filter((x): x is ShopFix => x !== null);
}

/** The shop fix for a question, matched by stable question ref/id first, falling back to label text. */
export function questionFix(d: Draft, q: string, index?: number): ShopFix | null {
  const flags = Array.isArray(d.flags) ? (d.flags as FlagWithFix[]) : [];
  const f = (typeof index === "number" ? flags.find((x) => x && x.kind === "question" && x.ref === `question:${index}`) : undefined)
    ?? flags.find((x) => x && x.kind === "question" && x.label === q);
  if (!f) return null;
  if (f.shop_fix) return normalizeShopFix(f.shop_fix);
  if (Array.isArray(f.shop_fixes) && f.shop_fixes.length) return normalizeShopFix(f.shop_fixes[0]);
  return null;
}

export function shopFindings(d: Draft): ShopFinding[] {
  if (!Array.isArray(d.shop_findings)) return [];
  const out: ShopFinding[] = [];
  for (const item of d.shop_findings) {
    if (!item || typeof item.message !== "string") continue;
    const fix = normalizeShopFix(item.fix);
    if (fix) out.push({ message: item.message, fix });
  }
  return out;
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
