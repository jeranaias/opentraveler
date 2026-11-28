// Client for the operations endpoints (src/mfgr/api/ops.py): release register,
// Carbon connection, mapping check and people. Sample mode answers from mockOps.

import { ApiError, BASE, MOCK, getUser } from "../api";
import { mockOps } from "./mockOps";
import type { ConnTest, ConnectionStatus, MappingCheck, People, ReleaseRecord } from "./types";

async function call<T>(path: string, method = "GET"): Promise<T> {
  const r = await fetch(BASE + path, { method, headers: { "X-User": getUser() } });
  const text = await r.text();
  let body: unknown = null;
  try { body = text ? JSON.parse(text) : null; } catch { body = text; }
  if (!r.ok) {
    const d = body && typeof body === "object" && "detail" in body ? (body as { detail: unknown }).detail : text || r.statusText;
    throw new ApiError(r.status, `${r.status}: ${typeof d === "string" ? d : JSON.stringify(d)}`, d);
  }
  return body as T;
}

const http = {
  listReleases: () => call<{ releases: ReleaseRecord[]; total: number }>("/releases"),
  connection: () => call<ConnectionStatus>("/settings/connection"),
  testConnection: () => call<ConnTest>("/settings/connection/test", "POST"),
  checkMapping: () => call<MappingCheck>("/settings/connection/mapping", "POST"),
  people: () => call<People>("/settings/people"),
};

export const opsApi: typeof http = MOCK ? mockOps : http;

/** URL of the CSV export (server-generated, same filters). */
export function releasesCsvUrl(query: string): string {
  return `${BASE}/releases.csv${query}`;
}
