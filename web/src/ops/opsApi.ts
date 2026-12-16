// Client for the operations endpoints (src/mfgr/api/ops.py): release register,
// Carbon connection, mapping check and people. Sample mode answers from mockOps.

import { ApiError, BASE, MOCK, getUser } from "../api";
import { mockOps } from "./mockOps";
import type { ConnTest, ConnectionStatus, MappingCheck, People, ReleaseOutcome, ReleaseRecord } from "./types";
import type { ReleaseSort } from "./releases";

const VALID_RESULTS = new Set<ReleaseOutcome>(["released", "refused", "failed", "in_progress"]);
const VALID_SORTS = new Set<ReleaseSort>(["requested", "project", "part", "result"]);
const OPS_TIMEOUT_MS = 15_000;

async function call<T>(path: string, method = "GET", signal?: AbortSignal, expectText = false): Promise<T> {
  const ctl = new AbortController();
  const onAbort = () => ctl.abort(signal?.reason);
  if (signal?.aborted) ctl.abort(signal.reason);
  else signal?.addEventListener("abort", onAbort, { once: true });
  const timer = typeof setTimeout !== "undefined" ? setTimeout(() => ctl.abort(new Error("request timeout")), OPS_TIMEOUT_MS) : undefined;
  try {
    const user = getUser();
    const headers: Record<string, string> = {};
    if (user) headers["X-User"] = user;
    const r = await fetch(BASE + path, { method, headers, signal: ctl.signal });
    const text = await r.text();
    if (expectText) {
      if (!r.ok) throw new ApiError(r.status, `${r.status}: ${text || r.statusText}`);
      return text as T;
    }
    let body: unknown = null;
    try { body = text ? JSON.parse(text) : null; } catch { body = text; }
    if (!r.ok) {
      const d = body && typeof body === "object" && "detail" in body ? (body as { detail: unknown }).detail : text || r.statusText;
      throw new ApiError(r.status, `${r.status}: ${typeof d === "string" ? d : JSON.stringify(d)}`, d);
    }
    if (body == null || typeof body !== "object") {
      throw new ApiError(502, `502: malformed response from ${path}`, text);
    }
    return body as T;
  } finally {
    if (timer !== undefined) clearTimeout(timer);
    signal?.removeEventListener("abort", onAbort);
  }
}

export interface ReleasesQuery {
  project?: string;
  q?: string;
  part?: string;
  approver?: string;
  result?: string;
  sort?: string;
  signal?: AbortSignal;
}

const http = {
  listReleases: async (q?: ReleasesQuery) => {
    const p = new URLSearchParams();
    if (q?.project?.trim()) p.set("project", q.project.trim());
    if (q?.q?.trim()) p.set("q", q.q.trim());
    if (q?.part?.trim()) p.set("part", q.part.trim());
    if (q?.approver?.trim()) p.set("approver", q.approver.trim());
    if (q?.result && VALID_RESULTS.has(q.result as ReleaseOutcome)) p.set("result", q.result);
    if (q?.sort && VALID_SORTS.has(q.sort as ReleaseSort)) p.set("sort", q.sort);
    const qs = p.toString();
    const res = await call<{ releases?: ReleaseRecord[]; total?: number }>(`/releases${qs ? `?${qs}` : ""}`, "GET", q?.signal);
    const releases = Array.isArray(res.releases) ? res.releases : [];
    return { releases, total: typeof res.total === "number" ? res.total : releases.length };
  },
  connection: (signal?: AbortSignal) => call<ConnectionStatus>("/settings/connection", "GET", signal),
  testConnection: (signal?: AbortSignal) => call<ConnTest>("/settings/connection/test", "POST", signal),
  checkMapping: (signal?: AbortSignal) => call<MappingCheck>("/settings/connection/mapping", "POST", signal),
  people: (signal?: AbortSignal) => call<People>("/settings/people", "GET", signal),
};

export const opsApi: typeof http = MOCK ? mockOps : http;

/** URL of the CSV export (null in sample/mock mode so no live request is fired). */
export function releasesCsvUrl(query: string): string | null {
  return MOCK ? null : `${BASE}/releases.csv${query}`;
}

/** Fetch the server-generated releases CSV with authenticated headers (for Blob download). */
export async function fetchReleasesCsv(query: string, signal?: AbortSignal): Promise<string> {
  if (MOCK) throw new ApiError(501, "501: server CSV export unavailable in mock mode");
  return call<string>(`/releases.csv${query}`, "GET", signal, true);
}
