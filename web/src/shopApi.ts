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
  history(section?: string, signal?: AbortSignal): Promise<ShopAuditRow[]>;
  exportCsv(sheet: "work_centers" | "materials"): Promise<string>;
  importCsv(sheet: "work_centers" | "materials", csv: string, mode: "merge" | "replace", dryRun: boolean,
    baseVersion: string, signal?: AbortSignal): Promise<SaveResult>;
  timeHistory(signal?: AbortSignal): Promise<TimeHistory>;
  importHistory(csv: string, dryRun: boolean, baseVersion?: string, signal?: AbortSignal): Promise<HistoryImport>;
  affected(section: string, rows: string[], project?: string): Promise<Affected[]>;
  usage(project?: string): Promise<ShopUsage>;
  redraft(draftId: string): Promise<RedraftResult>;
}

const VALID_PUT_SECTIONS = new Set<Section>(["work_centers", "materials", "processes", "finishes", "tools", "drafting", "general"]);

/** A 422 from a save: the problems, each on its section, row and field. */
export function problemsOf(e: unknown): Problem[] {
  if (e instanceof ApiError && e.detail && typeof e.detail === "object" && "problems" in e.detail) {
    const p = (e.detail as { problems: unknown }).problems;
    return Array.isArray(p) ? (p as Problem[]) : [];
  }
  return [];
}

async function call(path: string, init?: RequestInit): Promise<unknown> {
  const headers = new Headers(init?.headers);
  const user = getUser();
  if (user) headers.set("X-User", user);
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

const send = (method: string, body: Record<string, unknown>): RequestInit => {
  const user = getUser();
  return {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(user ? { user, ...body } : body),
  };
};
const enc = encodeURIComponent;

const http: ShopApi = {
  async get() { return (await call("/shop")) as ShopView; },
  async saveSection(section, value, baseVersion, reason) {
    if (!VALID_PUT_SECTIONS.has(section)) throw new ApiError(400, `400: unsupported shop section '${section}'`);
    return (await call(`/shop/${enc(section)}`, send("PUT", { value, base_version: baseVersion, ...(reason ? { reason } : {}) }))) as SaveResult;
  },
  async history(section, signal) {
    const b = (await call(`/shop/history${section ? `?section=${enc(section)}` : ""}`, { signal })) as { history?: ShopAuditRow[] } | null;
    return Array.isArray(b?.history) ? b.history : [];
  },
  async exportCsv(sheet) {
    const body = await call(`/shop/export/${enc(sheet)}.csv`);
    if (typeof body !== "string" || !body.trim()) throw new ApiError(502, `502: malformed CSV response for ${sheet}`);
    return body;
  },
  async importCsv(sheet, csv, mode, dryRun, baseVersion, signal) {
    return (await call(`/shop/import/${enc(sheet)}`, {
      ...send("POST", { csv, mode, dry_run: dryRun, base_version: baseVersion }),
      signal,
    })) as SaveResult;
  },
  async timeHistory(signal) { return (await call("/shop/time-history", { signal })) as TimeHistory; },
  async importHistory(csv, dryRun, baseVersion, signal) {
    return (await call("/shop/time-history/import", {
      ...send("POST", {
        csv,
        dry_run: dryRun,
        ...(baseVersion ? { base_version: baseVersion } : {}),
      }),
      signal,
    })) as HistoryImport;
  },
  async affected(section, rows, project) {
    const clean = rows.map((r) => r.trim()).filter(Boolean);
    if (!clean.length) return [];
    if (clean.some((r) => r.includes(","))) throw new ApiError(400, "400: row id cannot contain ','");
    const CHUNK = 40;
    if (clean.length <= CHUNK) {
      const p = new URLSearchParams({ section, rows: clean.join(",") });
      if (project) p.set("project", project);
      const b = (await call(`/shop/affected?${p.toString()}`)) as { affected?: Affected[] } | null;
      return Array.isArray(b?.affected) ? b.affected : [];
    }
    const seen = new Map<string, Affected>();
    for (let i = 0; i < clean.length; i += CHUNK) {
      const p = new URLSearchParams({ section, rows: clean.slice(i, i + CHUNK).join(",") });
      if (project) p.set("project", project);
      const b = (await call(`/shop/affected?${p.toString()}`)) as { affected?: Affected[] } | null;
      for (const a of Array.isArray(b?.affected) ? b.affected : []) {
        const cur = seen.get(a.draft_id);
        if (!cur) seen.set(a.draft_id, { ...a, fixes: [...a.fixes] });
        else cur.fixes = [...new Set([...cur.fixes, ...a.fixes])];
      }
    }
    return [...seen.values()];
  },
  async usage(project) {
    const qs = project ? `?project=${enc(project)}` : "";
    return (await call(`/shop/usage${qs}`)) as ShopUsage;
  },
  async redraft(draftId) { return (await call(`/shop/redraft/${enc(draftId)}`, send("POST", {}))) as RedraftResult; },
};

let impl: Promise<ShopApi> | null = null;
export function shopApi(): Promise<ShopApi> {
  if (!impl) {
    impl = (MOCK ? import("./mock/shopMock").then((m) => m.shopMock) : Promise.resolve(http)).catch((err) => {
      impl = null;
      throw err;
    });
  }
  return impl;
}
