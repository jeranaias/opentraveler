// Shapes of the operations endpoints in src/mfgr/api/ops.py.

export type ReleaseOutcome = "released" | "refused" | "failed" | "in_progress";
export type ReleaseState = ReleaseOutcome | "done" | "queued" | "running" | "error";
export type AuthMode = "local" | "proxy" | "custom";
export type ErpBackend = "http" | "carbon" | "carbon_mock" | "mock" | "db" | "none" | string;
export type MappedBySource = "work_centers" | "outside" | "shop" | "mapping file";

export interface ReleaseFile { name: string; kind: string; bytes: number }

export const SHA256_RE = /^[0-9a-f]{64}$/i;
export const isValidSha256 = (h: string | null | undefined): h is string => typeof h === "string" && SHA256_RE.test(h);

/** Normalize result/state consistency on persisted release records. */
export function releaseStatus(r: Pick<ReleaseRecord, "result" | "state">): { outcome: ReleaseOutcome; consistent: boolean } {
  const s = r.state;
  const matched =
    (r.result === "released" && (s === "done" || s === "released")) ||
    (r.result === "refused" && s === "refused") ||
    (r.result === "failed" && (s === "failed" || s === "error")) ||
    (r.result === "in_progress" && (s === "in_progress" || s === "queued" || s === "running"));
  return { outcome: r.result, consistent: matched };
}

/** One release attempt (GET /releases). Built server-side from stored records only. */
export interface ReleaseRecord {
  id: string;
  job_id: string | null;
  draft_id: string;
  part_number: string | null;
  part_revision: string | null;
  description: string;
  project?: string | null;
  draft_revision: number | null;
  requested_by: string;
  requested_at: string;
  approved_by: string | null;
  approved_at: string | null;
  approval_auth: string | null;
  content_sha256: string | null;
  released_at: string | null;
  finished_at: string | null;
  target: { backend: ErpBackend | null; instance: string | null; app_url: string | null; recorded: boolean; is_mock?: boolean };
  carbon: { item_id: string | null; make_method_id: string | null; inspection_plan_id: string | null; operations: number };
  links: { part: string | null; make_method: string | null; inspection_plan: string | null };
  result: ReleaseOutcome;
  reason: string | null;
  state: ReleaseState;
  readback_diff: string[];
  warnings: string[];
  attachments: { files: ReleaseFile[]; drawing: string; drawing_withheld: string | null; notes: string[] };
}

export interface ConnTest {
  at: string;
  ok: boolean;
  backend: string;
  instance: string | null;
  mock?: boolean;
  work_centers?: number | null;
  message?: string;
  error?: string;
}

export interface ShopState {
  configured: boolean;
  source: "config" | "demo" | "error" | "sample";
  name: string | null;
  work_centers: number;
  materials: number;
  error?: string;
}

export interface ConnectionStatus {
  carbon: {
    backend: string;
    instance: string | null;
    app_url: string | null;
    api_key_set: boolean;
    db_url_set: boolean;
    is_mock: boolean;
    mapping: { file_set: boolean; file: string | null };
    env: string[];
  };
  last_test: ConnTest | null;
  shop: ShopState;
  onshape: { planned: boolean; enabled: boolean; note: string };
}

export interface MappedWorkCenter {
  id: string; name: string; kind: string; carbon_id: string | null; mapped: boolean;
  mapped_by: MappedBySource; in_carbon: boolean | null; process_id: string; carbon_process_id: string | null;
}

export interface MappingCheck {
  at: string;
  ok: boolean;
  error?: string;
  backend: string;
  shop?: string;
  carbon_checked?: boolean;
  carbon_note?: string | null;
  create_missing?: boolean;
  mapping: { file_set: boolean; file: string | null };
  work_centers: MappedWorkCenter[];
  materials: { code: string; name: string; carbon_id: string | null; mapped: boolean }[];
  tools?: MappedTool[];
  tools_checked?: boolean;
  unmapped?: { work_centers: string[]; materials: string[]; tools?: string[] };
}

/** A cutting tool (shop row, or a routing tool key in the mapping file) and its Carbon Tool item. */
export interface MappedTool {
  id: string;
  name: string;
  kind: string;
  diameter_mm: number | null;
  carbon_item: string | null;
  mapped: boolean;
  mapped_by: MappedBySource;
  in_carbon: boolean | null;
}

export interface PersonRow { user: string; roles: string[]; may_approve: boolean; last_at?: string; actions?: number; mode?: AuthMode | null }

export interface People {
  mode: AuthMode;
  label: string | null;
  header: string | null;
  roles_source: { kind: string; header?: string; reviewer_group?: string; approver_group?: string };
  configured: PersonRow[];
  seen: PersonRow[];
  roles: string[];
}
