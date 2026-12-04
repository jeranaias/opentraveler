// Client for the Shop page API (src/mfgr/api/shop.py). Writes send the acting name
// (X-User and `user`) like the rest of the app; saves send the version the page loaded
// so a stale page gets 409 instead of overwriting a newer shop.

import { ApiError, BASE, MOCK, getUser } from "./api";
import type { ShopUsage } from "./projects";
import type {
  HistoryImport, Problem, RedraftResult, SaveResult, Section, ShopAuditRow, ShopView, TimeHistory, Affected,
} from "./shopTypes";

export interface ShopApi {
  get(): Promise<ShopView>;
  saveSection(section: Section, value: unknown, baseVersion: string, reason?: string): Promise<SaveResult>;
  history(section?: string): Promise<ShopAuditRow[]>;
  exportCsv(sheet: "work_centers" | "materials"): Promise<string>;
  importCsv(sheet: "work_centers" | "materials", csv: string, mode: "merge" | "replace", dryRun: boolean,
    baseVersion: string): Promise<SaveResult>;
  timeHistory(): Promise<TimeHistory>;
  importHistory(csv: string, dryRun: boolean): Promise<HistoryImport>;
  affected(section: string, rows: string[], project?: string): Promise<Affected[]>;
  usage(project?: string): Promise<ShopUsage>;
  redraft(draftId: string): Promise<RedraftResult>;
}

/** A 422 from a save: the problems, each on its section, row and field. */
export function problemsOf(e: unknown): Problem[] {
  if (e instanceof ApiError && e.detail && typeof e.detail === "object" && "problems" in e.detail)
    return ((e.detail as { problems: Problem[] }).problems) ?? [];
  return [];
}

async function call(path: string, init?: RequestInit): Promise<unknown> {
  const headers = new Headers(init?.headers);
  headers.set("X-User", getUser());
  const r = await fetch(BASE + path, { ...init, headers });
  const text = await r.text();
  let body: unknown = text;
  try { body = text ? JSON.parse(text) : null; } catch { /* plain text (CSV) */ }
  if (!r.ok) {
    const detail = body && typeof body === "object" && "detail" in body ? (body as { detail: unknown }).detail : text;
    const msg = typeof detail === "string" ? detail
      : detail && typeof detail === "object" && "message" in detail ? String((detail as { message: unknown }).message)
        : JSON.stringify(detail);
    throw new ApiError(r.status, `${r.status}: ${msg}`, detail);
  }
  return body;
}

const send = (method: string, body: Record<string, unknown>): RequestInit => ({
  method, headers: { "Content-Type": "application/json" }, body: JSON.stringify({ user: getUser(), ...body }),
});
const enc = encodeURIComponent;

const http: ShopApi = {
  async get() { return (await call("/shop")) as ShopView; },
  async saveSection(section, value, baseVersion, reason) {
    return (await call(`/shop/${section}`, send("PUT", { value, base_version: baseVersion, ...(reason ? { reason } : {}) }))) as SaveResult;
  },
  async history(section) {
    const b = (await call(`/shop/history${section ? `?section=${enc(section)}` : ""}`)) as { history: ShopAuditRow[] };
    return b.history ?? [];
  },
  async exportCsv(sheet) { return String(await call(`/shop/export/${sheet}.csv`)); },
  async importCsv(sheet, csv, mode, dryRun, baseVersion) {
    return (await call(`/shop/import/${sheet}`, send("POST", { csv, mode, dry_run: dryRun, base_version: baseVersion }))) as SaveResult;
  },
  async timeHistory() { return (await call("/shop/time-history")) as TimeHistory; },
  async importHistory(csv, dryRun) {
    return (await call("/shop/time-history/import", send("POST", { csv, dry_run: dryRun }))) as HistoryImport;
  },
  async affected(section, rows, project) {
    const p = new URLSearchParams({ section, rows: rows.join(",") });
    if (project) p.set("project", project);
    const b = (await call(`/shop/affected?${p.toString()}`)) as { affected: Affected[] };
    return b.affected ?? [];
  },
  async usage(project) {
    const qs = project ? `?project=${enc(project)}` : "";
    return (await call(`/shop/usage${qs}`)) as ShopUsage;
  },
  async redraft(draftId) { return (await call(`/shop/redraft/${enc(draftId)}`, send("POST", {}))) as RedraftResult; },
};

let impl: Promise<ShopApi> | null = null;
export function shopApi(): Promise<ShopApi> {
  if (!impl) impl = MOCK ? import("./mock/shopMock").then((m) => m.shopMock) : Promise.resolve(http);
  return impl;
}
