// Operations answers for VITE_MOCK=1 (synthetic sample data, no server).
//
// Pre-populated with synthetic mock-ERP release records across the 3 demo projects
// (Bracket Kit, Mini UAV Airframe, Sheet-Metal Enclosure), plus live in-session
// releases recorded whenever the user releases an approved part or assembly.
// Zero real ERP credentials or outbound traffic. Kept free of Vite-only imports
// so Node unit tests can import it directly.

import type { ConnTest, ConnectionStatus, MappingCheck, People, ReleaseRecord } from "./types";

const SAMPLE_NOTE = "Sample data: this page runs in-browser against a mock ERP (no external server or credentials).";

const clone = <T,>(x: T): T => JSON.parse(JSON.stringify(x)) as T;

const SEED_RELEASES: ReleaseRecord[] = [
  {
    id: "rel_enc_200a",
    job_id: "job_enc_200a",
    draft_id: "asm_enc_200a",
    part_number: "SYN-ENC-200",
    part_revision: "A",
    description: "Synthetic sheet-metal enclosure (assembly)",
    project: "Sheet-Metal Enclosure",
    draft_revision: 1,
    requested_by: "a.lin",
    requested_at: "2026-12-02T14:42:00Z",
    approved_by: "a.lin",
    approved_at: "2026-12-02T14:40:00Z",
    approval_auth: "local",
    content_sha256: "8c41a9e2b7f0d351e62a90c4f8b17d3e5a09c2b8d4f16e7a3c9b0e5d2a4f81c3",
    released_at: "2026-12-02T14:42:06Z",
    finished_at: "2026-12-02T14:42:06Z",
    target: { backend: "mock", instance: "mock-carbon", app_url: null, recorded: true },
    carbon: { item_id: "itm_synenc200_a", make_method_id: "mm_enc200", inspection_plan_id: "ip_enc200", operations: 4 },
    links: { part: null, make_method: null, inspection_plan: null },
    result: "released",
    reason: null,
    state: "done",
    readback_diff: [],
    warnings: [],
    attachments: {
      files: [
        { name: "SYN-ENC-200_revA_drawing.svg", kind: "drawing svg", bytes: 753459 },
        { name: "SYN-ENC-200_revA_traveler_001.html", kind: "traveler", bytes: 3584 },
      ],
      drawing: "attached",
      drawing_withheld: null,
      notes: ["13/13 ASM gates passed; 0 swept overlaps"],
    },
  },
  {
    id: "rel_ot1006",
    job_id: "job_ot1006",
    draft_id: "d-ot1006",
    part_number: "OT-1006",
    part_revision: "A",
    description: "Finned heatsink",
    project: "Sheet-Metal Enclosure",
    draft_revision: 1,
    requested_by: "a.lin",
    requested_at: "2026-12-02T17:10:00Z",
    approved_by: "a.lin",
    approved_at: "2026-12-02T17:08:00Z",
    approval_auth: "local",
    content_sha256: "2b7e91f4c8a30d6e5f1b4c9a2e7d803f1c6a5e4b9d20f7c3a8e1b6d4f90c2a5e",
    released_at: "2026-12-02T17:10:04Z",
    finished_at: "2026-12-02T17:10:04Z",
    target: { backend: "mock", instance: "mock-carbon", app_url: null, recorded: true },
    carbon: { item_id: "itm_ot1006_a", make_method_id: "mm_ot1006", inspection_plan_id: "ip_ot1006", operations: 6 },
    links: { part: null, make_method: null, inspection_plan: null },
    result: "released",
    reason: null,
    state: "done",
    readback_diff: [],
    warnings: [],
    attachments: {
      files: [
        { name: "OT-1006_revA_drawing.pdf", kind: "drawing pdf", bytes: 172850 },
        { name: "OT-1006_revA_traveler.pdf", kind: "traveler", bytes: 42180 },
      ],
      drawing: "attached",
      drawing_withheld: null,
      notes: ["Passed checker round 29"],
    },
  },
  {
    id: "rel_uav103",
    job_id: "job_uav103",
    draft_id: "d-uav103",
    part_number: "UAV-103",
    part_revision: "A",
    description: "Avionics mounting tray",
    project: "Mini UAV Airframe",
    draft_revision: 1,
    requested_by: "r.patel",
    requested_at: "2026-12-03T10:05:00Z",
    approved_by: "r.patel",
    approved_at: "2026-12-03T10:02:00Z",
    approval_auth: "local",
    content_sha256: "6d0f3a9e8b2c4175d9e3f0a1c6b8e2d4f7a9c1b3e5d0f2a4c6b8d0e2f4a6c8b0",
    released_at: "2026-12-03T10:05:04Z",
    finished_at: "2026-12-03T10:05:04Z",
    target: { backend: "mock", instance: "mock-carbon", app_url: null, recorded: true },
    carbon: { item_id: "itm_uav103_a", make_method_id: "mm_uav103", inspection_plan_id: "ip_uav103", operations: 8 },
    links: { part: null, make_method: null, inspection_plan: null },
    result: "released",
    reason: null,
    state: "done",
    readback_diff: [],
    warnings: [],
    attachments: {
      files: [
        { name: "UAV-103_revA_drawing.pdf", kind: "drawing pdf", bytes: 98420 },
        { name: "UAV-103_revA_fai.xlsx", kind: "as9102", bytes: 28140 },
      ],
      drawing: "attached",
      drawing_withheld: null,
      notes: ["All drawing checks passed; 0 critical / 0 major / 0 minor lint findings"],
    },
  },
  {
    id: "rel_ot1003",
    job_id: "job_ot1003",
    draft_id: "d-ot1003",
    part_number: "OT-1003",
    part_revision: "A",
    description: "Quad motor mount",
    project: "Bracket Kit",
    draft_revision: 1,
    requested_by: "m.chen",
    requested_at: "2026-12-01T15:30:00Z",
    approved_by: "m.chen",
    approved_at: "2026-12-01T15:26:00Z",
    approval_auth: "local",
    content_sha256: "9a1e4c7f2d8b053a6e9c1f4b7d2a8e5c0f3b6d9a2c5e8f1b4d7a0c3e6f9b2d5a",
    released_at: "2026-12-01T15:30:05Z",
    finished_at: "2026-12-01T15:30:05Z",
    target: { backend: "mock", instance: "mock-carbon", app_url: null, recorded: true },
    carbon: { item_id: "itm_ot1003_a", make_method_id: "mm_ot1003", inspection_plan_id: "ip_ot1003", operations: 7 },
    links: { part: null, make_method: null, inspection_plan: null },
    result: "released",
    reason: null,
    state: "done",
    readback_diff: [],
    warnings: [],
    attachments: {
      files: [
        { name: "OT-1003_revA_drawing.pdf", kind: "drawing pdf", bytes: 109670 },
        { name: "OT-1003_revA_traveler.pdf", kind: "traveler", bytes: 44120 },
      ],
      drawing: "attached",
      drawing_withheld: null,
      notes: ["Passed checker round 30"],
    },
  },
  {
    id: "rel_ot1004",
    job_id: "job_ot1004",
    draft_id: "d-ot1004",
    part_number: "OT-1004",
    part_revision: "A",
    description: "Spindle shaft",
    project: "Bracket Kit",
    draft_revision: 1,
    requested_by: "m.chen",
    requested_at: "2026-11-30T14:10:00Z",
    approved_by: "m.chen",
    approved_at: "2026-11-30T14:05:00Z",
    approval_auth: "local",
    content_sha256: "4e7b0d3a6c9f2158e0b3d6a9c2f5e8b1d4a7c0f3e6b9d2a5c8f1e4b7d0a3c6f9",
    released_at: "2026-11-30T14:10:04Z",
    finished_at: "2026-11-30T14:10:04Z",
    target: { backend: "mock", instance: "mock-carbon", app_url: null, recorded: true },
    carbon: { item_id: "itm_ot1004_a", make_method_id: "mm_ot1004", inspection_plan_id: "ip_ot1004", operations: 8 },
    links: { part: null, make_method: null, inspection_plan: null },
    result: "released",
    reason: null,
    state: "done",
    readback_diff: [],
    warnings: [],
    attachments: {
      files: [
        { name: "OT-1004_revA_drawing.pdf", kind: "drawing pdf", bytes: 109800 },
        { name: "OT-1004_revA_fai.xlsx", kind: "as9102", bytes: 31290 },
      ],
      drawing: "attached",
      drawing_withheld: null,
      notes: ["Passed checker round 25"],
    },
  },
];

const MOCK_CARBON_INSTANCE = "mock-carbon";
const mockReleases: ReleaseRecord[] = clone(SEED_RELEASES);

function normProjectKey(s: string | null | undefined): string {
  return (s ?? "").trim().toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
}

export function recordMockRelease(rec: ReleaseRecord): void {
  const idx = mockReleases.findIndex((r) => r.id === rec.id);
  if (idx >= 0) {
    const prevRev = mockReleases[idx].draft_revision ?? 0;
    const nextRev = rec.draft_revision ?? 0;
    if (nextRev >= prevRev) mockReleases[idx] = clone(rec);
  } else {
    mockReleases.unshift(clone(rec));
  }
}

export function resetMockReleases(): void {
  mockReleases.length = 0;
  mockReleases.push(...clone(SEED_RELEASES));
}

interface MockReleasesQuery {
  project?: string;
  q?: string;
  part?: string;
  approver?: string;
  result?: string;
  sort?: string;
}

export const mockOps = {
  async listReleases(q?: MockReleasesQuery): Promise<{ releases: ReleaseRecord[]; total: number }> {
    let rows = mockReleases;
    if (q?.project?.trim()) {
      const p = normProjectKey(q.project);
      rows = rows.filter((r) => normProjectKey(r.project) === p);
    }
    if (q?.part?.trim()) {
      const needle = q.part.trim().toLowerCase();
      rows = rows.filter((r) => (r.part_number ?? "").toLowerCase().includes(needle) || (r.description ?? "").toLowerCase().includes(needle));
    }
    if (q?.approver?.trim()) {
      const needle = q.approver.trim().toLowerCase();
      rows = rows.filter((r) => (r.approved_by ?? "").trim().toLowerCase() === needle);
    }
    if (q?.result?.trim()) {
      const want = q.result.trim().toLowerCase();
      rows = rows.filter((r) => (r.result ?? "").toLowerCase() === want);
    }
    if (q?.q?.trim()) {
      const words = q.q.trim().toLowerCase().split(/\s+/).filter(Boolean);
      rows = rows.filter((r) => {
        const hay = `${r.part_number ?? ""} ${r.description ?? ""} ${r.project ?? ""} ${r.approved_by ?? ""} ${r.requested_by ?? ""} ${r.result}`.toLowerCase();
        return words.every((w) => hay.includes(w));
      });
    }
    rows = rows.map((r) => clone(r));
    const sort = q?.sort ?? "requested";
    if (sort === "project") {
      rows.sort((a, b) => (a.project ?? "").localeCompare(b.project ?? "") || (b.requested_at ?? "").localeCompare(a.requested_at ?? ""));
    } else if (sort === "part") {
      rows.sort((a, b) => (a.part_number ?? "").localeCompare(b.part_number ?? ""));
    } else {
      rows.sort((a, b) => (b.requested_at ?? "").localeCompare(a.requested_at ?? ""));
    }
    return { releases: rows, total: rows.length };
  },
  async connection(): Promise<ConnectionStatus> {
    return {
      carbon: {
        backend: "mock", instance: MOCK_CARBON_INSTANCE, app_url: null, api_key_set: false, db_url_set: false, is_mock: true,
        mapping: { file_set: false, file: null },
        env: ["CARBON_BACKEND", "CARBON_API_URL", "CARBON_API_KEY", "CARBON_DB_URL", "CARBON_APP_URL", "MFGR_CARBON_MAPPING"],
      },
      last_test: null,
      shop: { configured: false, source: "sample", name: null, work_centers: 0, materials: 0 },
      onshape: { planned: true, enabled: false, note: "Planned: drawings in Onshape" },
    };
  },
  async testConnection(): Promise<ConnTest> {
    return { at: new Date().toISOString(), ok: false, backend: "mock", instance: MOCK_CARBON_INSTANCE, mock: true, message: SAMPLE_NOTE };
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
