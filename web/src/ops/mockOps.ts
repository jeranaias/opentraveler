// Operations answers for VITE_MOCK=1 (sample data, no server).
//
// The sample drafts are scripted review states, not releases: no Carbon was ever written,
// so they produce no release records. The register stays empty in sample mode and the
// connection reads as "no server". Kept free of Vite-only imports so tests can load it.

import type { ConnTest, ConnectionStatus, MappingCheck, People, ReleaseRecord } from "./types";

const SAMPLE_NOTE = "Sample data: this page talks to no server, so there is no Carbon connection to show.";

export const mockOps = {
  /** Always empty: scripted sample statuses are not release records. */
  async listReleases(): Promise<{ releases: ReleaseRecord[]; total: number }> {
    return { releases: [], total: 0 };
  },
  async connection(): Promise<ConnectionStatus> {
    return {
      carbon: {
        backend: "mock", instance: null, app_url: null, api_key_set: false, db_url_set: false, is_mock: true,
        mapping: { file_set: false, file: null },
        env: ["CARBON_BACKEND", "CARBON_API_URL", "CARBON_API_KEY", "CARBON_DB_URL", "CARBON_APP_URL", "MFGR_CARBON_MAPPING"],
      },
      last_test: null,
      shop: { configured: false, source: "sample", name: null, work_centers: 0, materials: 0 },
      onshape: { planned: true, enabled: false, note: "Planned: drawings in Onshape" },
    };
  },
  async testConnection(): Promise<ConnTest> {
    return { at: new Date().toISOString(), ok: false, backend: "mock", instance: null, mock: true, message: SAMPLE_NOTE };
  },
  async checkMapping(): Promise<MappingCheck> {
    return {
      at: new Date().toISOString(), ok: false, backend: "mock", error: SAMPLE_NOTE,
      mapping: { file_set: false, file: null }, work_centers: [], materials: [],
    };
  },
  async people(): Promise<People> {
    return {
      mode: "local", label: "Local mode: no sign-in. Every action is recorded under the name you type.",
      header: null, roles_source: { kind: "local" }, configured: [], seen: [], roles: ["reviewer", "approver"],
    };
  },
};
