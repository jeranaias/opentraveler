// In-memory Shop API for VITE_MOCK=1: the seeded shop, section saves with the main
// server checks (unique ids, plausible numbers, references that exist), a change history
// and an empty time history. Re-drafting settles the outside-processing flags the shop's
// finishes now answer (supplier and lead time set); the rest of the sample drafts is fixed.

import { ApiError, getUser } from "../api";
import type { ShopApi } from "../shopApi";
import type {
  Problem, SaveResult, Section, SectionDiff, ShopAuditRow, ShopConfig, ShopView, TimeHistory,
} from "../shopTypes";
import { SHOP_META, SHOP_SEED } from "./shopSeed";
import { mockAffected, mockShopRedraft, mockShopUsage } from "./mockApi";

const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));
const clone = <T,>(x: T): T => JSON.parse(JSON.stringify(x)) as T;

let shop: ShopConfig = clone(SHOP_SEED);
let ver = 1;
const audit: ShopAuditRow[] = [];
const MAX_AUDIT = 500;
const KEY: Record<string, string> = { work_centers: "id", materials: "code", processes: "id", finishes: "id", tools: "id" };
const VALID_SECTIONS = new Set<Section>(["work_centers", "materials", "processes", "finishes", "tools", "drafting", "general"]);
const version = () => `mock${String(ver).padStart(12, "0")}`;

function get(s: ShopConfig, section: Section): unknown {
  if (section === "general") return { name: s.name, rules: s.rules };
  if (!VALID_SECTIONS.has(section)) throw new ApiError(400, `400: unsupported shop section '${section}'`);
  return (s as unknown as Record<string, unknown>)[section];
}

function diff(a: unknown, b: unknown, key?: string): SectionDiff {
  const out: SectionDiff = { added: [], removed: [], changed: {} };
  if (!key) {
    const x = (a && typeof a === "object" ? a : {}) as Record<string, unknown>;
    const y = (b && typeof b === "object" ? b : {}) as Record<string, unknown>;
    const ch: Record<string, { old: unknown; new: unknown }> = {};
    for (const f of new Set([...Object.keys(x), ...Object.keys(y)]))
      if (JSON.stringify(x[f]) !== JSON.stringify(y[f])) ch[f] = { old: x[f], new: y[f] };
    if (Object.keys(ch).length) out.changed[""] = ch;
    return out;
  }
  if (!Array.isArray(a) || !Array.isArray(b)) return out;
  const ra = new Map((a as Record<string, unknown>[]).map((r) => [String(r[key]), r]));
  const rb = new Map((b as Record<string, unknown>[]).map((r) => [String(r[key]), r]));
  for (const k of rb.keys()) if (!ra.has(k)) out.added.push(k);
  for (const k of ra.keys()) if (!rb.has(k)) out.removed.push(k);
  for (const [k, r] of rb) {
    const o = ra.get(k);
    if (!o || JSON.stringify(o) === JSON.stringify(r)) continue;
    const ch: Record<string, { old: unknown; new: unknown }> = {};
    for (const f of new Set([...Object.keys(o), ...Object.keys(r)]))
      if (JSON.stringify(o[f]) !== JSON.stringify(r[f])) ch[f] = { old: o[f], new: r[f] };
    out.changed[k] = ch;
  }
  return out;
}

function problems(s: ShopConfig): Problem[] {
  const P = (section: string, row: string | null, field: string | null, message: string): Problem => ({ section, row, field, message });
  const out: Problem[] = [];
  if (!String(s.name ?? "").trim()) out.push(P("general", null, "name", "shop name is required"));
  if (!Array.isArray(s.rules) || s.rules.some((r) => typeof r !== "string")) {
    out.push(P("general", null, "rules", "rules must be an array of text entries"));
  }
  const dup = (section: string, field: string, ids: string[]) => {
    const seen = new Set<string>();
    for (const i of ids) {
      if (!i.trim()) out.push(P(section, i, field, `${field} is empty`));
      else if (seen.has(i)) out.push(P(section, i, field, `duplicate ${field} '${i}'`));
      seen.add(i);
    }
  };
  dup("work_centers", "id", s.work_centers.map((w) => w.id));
  const procs = new Set(s.processes.map((p) => p.id));
  for (const w of s.work_centers) {
    for (const f of ["labor_rate_per_hr", "machine_rate_per_hr"] as const) {
      const v = w[f];
      if (!(typeof v === "number" && v >= 0) || (v === 0 && w.kind !== "outside"))
        out.push(P("work_centers", w.id, f, `${f === "labor_rate_per_hr" ? "labor" : "machine"} rate must be > 0 $/h`));
    }
    if (w.max_envelope_mm.some((v) => !(v > 0))) out.push(P("work_centers", w.id, "max_envelope_mm", "envelope X, Y, Z must each be > 0 mm"));
    if (!(w.default_setup_min >= 0)) out.push(P("work_centers", w.id, "default_setup_min", "default setup must be >= 0 min"));
    if (procs.size && !procs.has(w.process_id)) out.push(P("work_centers", w.id, "process_id", `process '${w.process_id}' is not in the process list`));
    const oh = w.physics?.overhead_rate_per_hr;
    if (w.rates_include_overhead && typeof oh === "number" && oh > 0)
      out.push(P("work_centers", w.id, "physics.overhead_rate_per_hr", "the rates include overhead: clear the overhead rate or untick 'rates include overhead'"));
    if (["mill_3ax", "mill_5ax", "lathe"].includes(w.kind) && !(Number(w.physics?.spindle_kw) > 0))
      out.push(P("work_centers", w.id, "physics.spindle_kw", "a cutting machine needs its spindle power (kW > 0)"));
  }
  dup("materials", "code", s.materials.map((m) => m.code));
  const owner = new Map<string, string>();
  for (const m of s.materials) {
    for (const t of [m.code, m.name, ...m.aliases]) {
      const n = t.toUpperCase().replace(/[^A-Z0-9]/g, "");
      if (n && owner.has(n) && owner.get(n) !== m.code) out.push(P("materials", m.code, "aliases", `'${t}' also names ${owner.get(n)}`));
      if (!owner.has(n)) owner.set(n, m.code);
    }
    if (!(m.density_g_cm3 >= 0.5 && m.density_g_cm3 <= 25)) out.push(P("materials", m.code, "density_g_cm3", `density ${m.density_g_cm3} g/cm3 is not plausible (0.5-25); is it in lb/in3 or kg/m3?`));
    if (!(m.machinability > 0) || m.machinability > 5) out.push(P("materials", m.code, "machinability", "machinability is a ratio to 6061-T6 (1.0), > 0 and at most 5"));
    if (m.cutting_class && !SHOP_META.cutting_classes.some((c) => c.code === m.cutting_class))
      out.push(P("materials", m.code, "cutting_class", `cutting-data class '${m.cutting_class}' is not known`));
  }
  dup("finishes", "id", s.finishes.map((f) => f.id));
  const wcs = new Set(s.work_centers.map((w) => w.id));
  for (const f of s.finishes) {
    if (!wcs.has(f.work_center_id)) out.push(P("finishes", f.id, "work_center_id", `work center '${f.work_center_id}' is not in the shop`));
    if (f.lead_days != null && !(f.lead_days >= 0)) out.push(P("finishes", f.id, "lead_days", "lead days must be >= 0"));
  }
  const tools = s.tools ?? [];
  dup("tools", "id", tools.map((t) => t.id));
  for (const t of tools) {
    if (t.diameter_mm != null && !(t.diameter_mm > 0)) out.push(P("tools", t.id, "diameter_mm", "diameter must be > 0 mm"));
    if (["drill", "tap", "cbore", "em"].includes(t.kind) && t.diameter_mm == null)
      out.push(P("tools", t.id, "diameter_mm", `a ${t.kind} needs its diameter (the planner picks it by size)`));
  }
  if (s.drafting) {
    for (const name of ["linear", "edges", "angles"] as const) {
      const steps = s.drafting[name];
      let last = 0;
      steps.forEach((st, i) => {
        if (!(st.plus_minus > 0)) out.push(P("drafting", null, `${name}[${i}]`, `row ${i + 1}: +/- must be > 0`));
        if (st.up_to_mm == null) { if (i !== steps.length - 1) out.push(P("drafting", null, `${name}[${i}]`, `row ${i + 1}: only the last row is open-ended`)); }
        else if (!(st.up_to_mm > last)) out.push(P("drafting", null, `${name}[${i}]`, `row ${i + 1}: sizes must increase`));
        else last = st.up_to_mm;
      });
      if (steps.length && steps[steps.length - 1].up_to_mm != null)
        out.push(P("drafting", null, name, `${name}: the last row must cover every larger size (leave 'up to' empty)`));
    }
  }
  return out;
}

function normalize(s: ShopConfig): ShopConfig {
  s.work_centers = Array.isArray(s.work_centers) ? s.work_centers : [];
  s.materials = Array.isArray(s.materials) ? s.materials : [];
  s.processes = Array.isArray(s.processes) ? s.processes : [];
  s.finishes = Array.isArray(s.finishes) ? s.finishes : [];
  s.tools = Array.isArray(s.tools) ? s.tools : [];
  s.rules = Array.isArray(s.rules) ? s.rules : [];
  const have = new Set(s.processes.map((p) => p.id));
  for (const w of s.work_centers) if (!have.has(w.process_id)) { s.processes.push({ id: w.process_id, name: w.process_name || w.process_id, carbon_id: null }); have.add(w.process_id); }
  const names = new Map(s.processes.map((p) => [p.id, p.name]));
  for (const w of s.work_centers) w.process_name = names.get(w.process_id) ?? w.process_name;
  return s;
}

const probKey = (p: Problem) => `${p.section}\0${p.row ?? ""}\0${p.field ?? ""}\0${p.message}`;

export const shopMock: ShopApi = {
  async get(): Promise<ShopView> {
    await wait(220);
    return { shop: clone(shop), version: version(), file: "shop.json", problems: problems(shop), carbon: false, meta: clone(SHOP_META) };
  },
  async saveSection(section, value, baseVersion, reason): Promise<SaveResult> {
    await wait(260);
    if (!VALID_SECTIONS.has(section)) throw new ApiError(400, `400: unsupported shop section '${section}'`);
    if (baseVersion !== version()) throw new ApiError(409, "409: the shop changed since this page loaded it; reload, then save again");
    const next = normalize(clone(shop));
    if (section === "general") {
      if (!value || typeof value !== "object" || Array.isArray(value)) throw new ApiError(422, "422: general section must be an object");
      const g = value as { name?: unknown; rules?: unknown };
      next.name = typeof g.name === "string" ? g.name : "";
      next.rules = Array.isArray(g.rules) ? (g.rules as string[]) : [];
    } else if (section === "drafting") {
      if (value !== null && (typeof value !== "object" || Array.isArray(value))) throw new ApiError(422, "422: drafting section must be an object or null");
      next.drafting = clone(value) as ShopConfig["drafting"];
    } else {
      if (!Array.isArray(value) || value.some((item) => !item || typeof item !== "object")) {
        throw new ApiError(422, `422: ${section} payload must be an array of objects`);
      }
      (next as unknown as Record<string, unknown>)[section] = clone(value);
    }
    const beforeCounts = new Map<string, number>();
    for (const p of problems(shop)) beforeCounts.set(probKey(p), (beforeCounts.get(probKey(p)) ?? 0) + 1);
    const seenNew = new Map<string, number>();
    const blocking: Problem[] = [];
    for (const p of problems(next)) {
      const k = probKey(p);
      const n = (seenNew.get(k) ?? 0) + 1;
      seenNew.set(k, n);
      if (n > (beforeCounts.get(k) ?? 0)) blocking.push(p);
    }
    if (blocking.length) {
      const message = `${blocking.length} problem(s) in the shop; nothing was saved`;
      throw new ApiError(422, `422: ${message}`, { message, problems: blocking });
    }
    const out: SaveResult = { version: version(), changed: false, diff: {}, warnings: [], affected: [] };
    for (const s of ["work_centers", "materials", "processes", "finishes", "tools", "drafting", "general"] as Section[]) {
      const d = diff(get(shop, s), get(next, s), KEY[s]);
      if (d.added.length || d.removed.length || Object.keys(d.changed).length) out.diff[s] = d;
    }
    if (!Object.keys(out.diff).length) return out;
    const at = new Date().toISOString();
    const old = version();
    shop = next; ver += 1;
    for (const [s, d] of Object.entries(out.diff)) {
      audit.push({ seq: audit.length + 1, at, actor: getUser() || "engineer", action: "shop_edit", field: s, old: { version: old },
        new: { version: version(), diff: d }, reason: reason ?? null });
    }
    if (audit.length > MAX_AUDIT) audit.splice(0, audit.length - MAX_AUDIT);
    return { ...out, version: version(), changed: true, shop: clone(shop), affected: out.diff.finishes ? mockAffected(shop) : [] };
  },
  async history(section) { await wait(80); return clone(audit.filter((r) => !section || r.field === section)); },
  async exportCsv(sheet) {
    await wait(80);
    const quote = (v: unknown) => {
      const s = v == null ? "" : String(v);
      return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
    };
    if (sheet === "materials") {
      return "code,name,density_g_cm3,machinability,mrr_cm3_per_min_baseline,aliases,cutting_class,forms,carbon_item\n"
        + shop.materials.map((m) => [m.code, m.name, m.density_g_cm3, m.machinability, m.mrr_cm3_per_min_baseline,
          m.aliases.join(";"), m.cutting_class ?? "", m.forms.map((f) => `${f.form}:${f.sizes_mm.join(";")}`).join("|"), m.carbon_item ?? ""]
          .map(quote).join(",")).join("\n") + "\n";
    }
    if (sheet === "work_centers") {
      return "id,name,kind,process_id,process_name,env_x_mm,env_y_mm,env_z_mm,labor_rate_per_hr,machine_rate_per_hr,default_setup_min\n"
        + shop.work_centers.map((w) => [w.id, w.name, w.kind, w.process_id, w.process_name, ...w.max_envelope_mm, w.labor_rate_per_hr,
          w.machine_rate_per_hr, w.default_setup_min].map(quote).join(",")).join("\n") + "\n";
    }
    throw new ApiError(400, `400: unsupported CSV export sheet '${String(sheet)}'`);
  },
  async importCsv() { await wait(200); throw new ApiError(501, "501: CSV import needs the server (sample data mode)"); },
  async timeHistory(): Promise<TimeHistory> {
    await wait(150);
    return { file: "history.jsonl", total: 0, used: 0, edits_used: false, min_rows_wc: SHOP_META.min_rows_wc,
      min_rows_model: SHOP_META.min_rows_model, model: false, first_date: null, last_date: null,
      work_centers: shop.work_centers.map((w) => ({ work_center_id: w.id, name: w.name, kind: w.kind, actual: 0, engineer_edit: 0, rows: 0, calibrated: false })) };
  },
  async importHistory() { await wait(200); throw new ApiError(501, "501: history import needs the server (sample data mode)"); },
  async affected(_section, _rows, project) { await wait(80); return mockAffected(shop, project); },
  async usage(project) { await wait(60); return mockShopUsage(project); },
  async redraft(draftId) { await wait(400); return { draft_id: draftId, ...mockShopRedraft(draftId, shop) }; },
};
