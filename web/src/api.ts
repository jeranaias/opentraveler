// Client for the FastAPI app in src/mfgr/api/app.py.
//
// Contract notes (from the API):
// - Identity: behind the sign-in proxy the API reads the proxy's header and
//   ignores names sent here; in local mode it records the name sent in the
//   X-User header and the body's `user` field. GET /me says which.
// - Approval and release need the approver role; edits and answers need reviewer.
// - Any PATCH to a line confirms it. A PATCH that changes nothing (confirm as
//   drafted) needs a `reason`. Sending a field with an open merge resolves it.
// - Answers set part fields: {answers: {material|quantity|finish|description|revision: value}}.
// - Approve takes {user, accept: [{ref, reason, confirm}], reason}, refs "op:<seq>",
//   "char:<id>", "drawing". Each accepted line needs its own reason or the shared
//   one; critical lines and the drawing need confirm=true and their own reason.
//   Open questions and open merges cannot be accepted.
// - Mutations return the draft view (Draft + flags + lineage + approval).
// - POST /parts returns {draft_id, state: "pending"}; GET /drafts/{id} answers
//   202 {id, state} until drafting finishes.

import type {
  AcceptItem, AuditRow, CharacteristicPatch, CompareResult, Draft, DraftSummary, HealthInfo, JobState, Me, OperationPatch, ReleaseResult,
} from "./types";
import { countFlags, openQuestions, type AnswerField } from "./flags";
import { openDecisions } from "./decide";
import { guardApproverName } from "./names";
import type { ReviewRule } from "./shopTypes";
import type { ProjectSort, ProjectsOverview } from "./projects";

export interface BulkResult {
  results: { draft_id: string; ref: string; ok: boolean; error?: string; already?: boolean }[];
  confirmed: number;
}

export interface UploadFields {
  file?: File | null;
  cut_dxf?: File | null;
  part_number: string;
  revision: string;
  description: string;
  material: string;
  quantity: string;
  finish?: string;
  make_buy?: "make" | "buy" | "consumable";
  process_family?: string;
  project?: string;
  supplier?: string;
  mpn?: string;
  mass_kg?: string;
  shell_thickness_mm?: string;
  spec?: string;
  facility?: string;
  unit_cost?: string;
  currency?: string;
  ply_schedule?: string;
  cure_cycle?: string;
  serialized?: boolean;
  /** print requirements, the meta.json "tolerances" row shape */
  requirements?: PrintRequirement[];
  /** print notes, one per entry; datums as "Datum A = ..." */
  notes?: string[];
}

export type Answers = Partial<Record<AnswerField, string | number>> & { datums?: Record<string, string> };

export interface PrintRequirement {
  feature: string;
  nominal: number;
  plus: number;
  minus: number;
  unit?: "mm" | "deg";
  critical?: boolean;
  note?: string | null;
}

export type ListSort = "updated" | "part" | "flags" | "created" | "project";
export type ListStatus = "all" | "review" | "approved" | "released" | "failed";

/** GET /drafts?limit=... : one page, filtered, searched and sorted by the server. */
export interface ListQuery {
  limit: number;
  /** opaque keyset cursor from the previous page (tied to the sort) */
  cursor?: string | null;
  sort?: ListSort;
  status?: ListStatus;
  project?: string;
  q?: string;
  make_buy?: "make" | "buy" | "consumable";
  family?: string;
  drawing_failed?: boolean;
  signal?: AbortSignal;
}

export interface DraftPage {
  rows: DraftSummary[];
  /** uploads still drafting or failed (first page only) */
  pending: DraftSummary[];
  next_cursor: string | null;
  /** rows matching the filters */
  total: number;
  projects: string[];
  version: number;
  pending_total: number | null;
}

/** GET /drafts/summary: the header stats without listing every draft. */
export interface DraftsSummary {
  total: number;
  by_status: Record<string, number>;
  review: number;
  approved: number;
  releasing: number;
  released: number;
  failed: number;
  decisions: number;
  /** every open draft reported its decision count (else some counts are flagged lines) */
  exact: boolean;
  gate_pending: number;
  projects: string[];
  pending: number;
  version: number;
}

/** GET /queue: the drafting workers. Cheap; polled as the progress channel. */
export interface QueueState {
  runner: boolean;
  queue: { queued: number; running: number; done: number; failed: number };
  workers: Record<string, unknown> | null;
  version: number;
  /** releases in flight (parts and assemblies) */
  releasing?: number;
}

export interface Api {
  /** Every draft (legacy, unpaged). Prefer listPage + summary. */
  listDrafts(): Promise<DraftSummary[]>;
  listPage(q: ListQuery): Promise<DraftPage>;
  summary(project?: string, signal?: AbortSignal): Promise<DraftsSummary>;
  projects(opts?: { project?: string; sort?: ProjectSort; q?: string; signal?: AbortSignal }): Promise<ProjectsOverview>;
  queue(signal?: AbortSignal): Promise<QueueState>;
  /** an asset URL from Draft.assets (immutable blob) */
  getAsset(url: string, kind: "binary", signal?: AbortSignal): Promise<ArrayBuffer>;
  getAsset(url: string, kind: "text", signal?: AbortSignal): Promise<string>;
  /** Throws DraftPending while the upload is still being drafted. */
  getDraft(id: string): Promise<Draft>;
  uploadPart(f: UploadFields, signal?: AbortSignal): Promise<{ id: string | null; state?: string; error?: string | null }>;
  patchOperation(id: string, seq: number, patch: OperationPatch): Promise<Draft>;
  patchCharacteristic(id: string, charId: string, patch: CharacteristicPatch): Promise<Draft>;
  /** part-field answers, or {datums: {A: "F012", ...}}: the print's datums named on model features */
  answer(id: string, answers: Answers): Promise<Draft>;
  /** confirm one draft confirmation (`confirm:<index>`) before approval */
  confirmConfirmation(id: string, index: number, reason: string): Promise<Draft>;
  /** answer a geometry or route question (`question:<index>`) with a reason; printed on the traveler */
  answerQuestion(id: string, index: number, reason: string): Promise<Draft>;
  /** take an unreleased draft out of review, with a reason (never a released one) */
  withdraw(id: string, reason: string): Promise<Draft>;
  /** the shop's own drawing PDF, released in place of the generated sheet; null removes it */
  attachDrawing(id: string, file: File | null): Promise<Draft>;
  /** a URL that opens the attached shop drawing */
  attachedDrawingUrl(id: string): string | null;
  /** withoutDrawing: the approver chose "release without drawing" (the sheet has not passed the checker gate) */
  approve(id: string, accept: AcceptItem[], reason?: string, withoutDrawing?: boolean, waiverReason?: string): Promise<Draft>;
  /** confirm many lines as drafted with one reason, recorded on each line (POST /decisions/confirm) */
  bulkConfirm(items: { draft_id: string; ref: string }[], reason: string): Promise<BulkResult>;
  /** the shop's review rules ("always accept this kind") */
  reviewRules(signal?: AbortSignal): Promise<ReviewRule[]>;
  addReviewRule(cause: ReviewRule["cause"], maxGapPct: number | null, reason: string | null): Promise<{ rule: ReviewRule; applied: { draft_id: string; refs: string[] }[] }>;
  deleteReviewRule(id: string, opts?: { version?: string; reason?: string }): Promise<void>;
  /** Who the API sees, their roles and the auth mode. */
  me(signal?: AbortSignal): Promise<Me>;
  /** Server health, auth mode and configured ERP label. */
  health(): Promise<HealthInfo>;
  /** Revision / project comparison (GET /api/compare). */
  compare(params: { base_project?: string; target_project?: string; base_rev?: string; target_rev?: string }): Promise<CompareResult>;
  /** URL for a read-only part export (traveler, quote, fai, qif, print). */
  exportUrl(id: string, kind: "traveler" | "quote" | "fai" | "qif" | "print"): string | null;
  /** URL for downloading uploaded source artifacts (step, cut_dxf, dxf, svg, drawing_pdf, etc.). */
  sourceFileUrl(id: string, kind: string): string | null;
  /** URL for project-level TDP package ZIP (/api/projects/{project}/package.zip). */
  projectPackageUrl(project: string): string | null;
  release(id: string): Promise<{ job_id: string }>;
  getJob(jobId: string): Promise<JobState>;
  getAudit(id: string): Promise<AuditRow[]>;
  /** GET /files/{draft_id}/{name}. kind selects the body decoding. */
  getFile(id: string, name: string, kind: "binary", signal?: AbortSignal): Promise<ArrayBuffer>;
  getFile(id: string, name: string, kind: "text", signal?: AbortSignal): Promise<string>;
}

export const MOCK = import.meta.env.VITE_MOCK === "1" || import.meta.env.VITE_MOCK === "true";
export const BASE: string = (import.meta.env.VITE_API_BASE as string | undefined) ?? "/api";

let currentUser = "engineer";
export function setUser(name: string) { currentUser = name.trim(); }
export function getUser() { return currentUser; }

export class ApiError extends Error {
  constructor(public status: number, message: string, public detail: unknown = null) { super(message); }
}

export class DraftPending extends Error {
  constructor(public state: string, public error: string | null) { super(`draft is ${state}`); }
}

function asObj(v: unknown): Record<string, unknown> {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
}

function finiteNum(v: unknown): number | null {
  if (v == null || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function detailText(d: unknown): string {
  if (typeof d === "string") return d;
  if (d && typeof d === "object" && "message" in d) return String((d as { message: unknown }).message);
  if (Array.isArray(d)) return d.map((x) => (x && typeof x === "object" && "msg" in x ? String(x.msg) : JSON.stringify(x))).join("; ");
  return JSON.stringify(d);
}

function shouldAttachUser(url: string): boolean {
  if (!currentUser) return false;
  if (/^(?:blob|data):/i.test(url)) return false;
  if (typeof location !== "undefined" && /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(url)) {
    try { return new URL(url, location.href).origin === location.origin; } catch { return false; }
  }
  return true;
}

async function fetchOk(url: string, init?: RequestInit): Promise<Response> {
  const headers = new Headers(init?.headers);
  if (shouldAttachUser(url)) headers.set("X-User", currentUser);
  const r = await fetch(url, { ...init, headers });
  if (!r.ok) {
    const text = await r.text();
    let body: unknown = null;
    try { body = text ? JSON.parse(text) : null; } catch { /* plain text */ }
    const detail = body && typeof body === "object" && "detail" in body
      ? detailText((body as { detail: unknown }).detail)
      : String(text || r.statusText);
    const raw = body && typeof body === "object" && "detail" in body ? (body as { detail: unknown }).detail : null;
    throw new ApiError(r.status, `${r.status}: ${detail}`, raw);
  }
  return r;
}

async function reqRaw(path: string, init?: RequestInit): Promise<{ status: number; body: unknown }> {
  const r = await fetchOk(BASE + path, init);
  const text = await r.text();
  let body: unknown = text;
  try { body = text ? JSON.parse(text) : null; } catch { /* plain text */ }
  return { status: r.status, body };
}

const req = async (path: string, init?: RequestInit) => (await reqRaw(path, init)).body;

const json = (method: string, body: Record<string, unknown>): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(currentUser ? { user: currentUser, ...body } : body),
});

function isDraft(x: unknown): x is Draft {
  return !!x && typeof x === "object" && "routing" in x && "inspection" in x && "id" in x;
}

export function fileName(path: string): string {
  return path.split(/[\\/]/).pop() ?? path;
}

/** Last edit timestamp, used when the list endpoint has no updated_at. */
function lastEditTime(d: Draft): string | null {
  for (let i = d.edits.length - 1; i >= 0; i--) {
    const e = d.edits[i];
    const t = (e.at ?? e.timestamp ?? e.time) as string | undefined;
    if (t) return t;
  }
  return d.approved_at ?? null;
}

export function summarize(x: Record<string, unknown>): DraftSummary {
  if (isDraft(x)) {
    const f = countFlags(x);
    const crit = finiteNum(x.drawing_gate?.checker?.critical ?? x.drawing_checker?.critical) ?? 0;
    const maj = finiteNum(x.drawing_gate?.checker?.major ?? x.drawing_checker?.major) ?? 0;
    const checksFail = x.drawing_gate?.checks_failed?.length ?? 0;
    return {
      id: x.id,
      part_number: x.part.part_number,
      revision: x.part.revision,
      description: x.part.description,
      status: x.status,
      flags: f.ops + f.chars + f.drawing,
      decisions: openDecisions(x).count,
      questions: openQuestions(x).length,
      drawing_checks_failed: checksFail + crit + maj,
      drawing_checks_critical: crit,
      drawing_checks_major: maj,
      updated_at: ((x as unknown as Record<string, unknown>).updated_at as string | undefined) ?? lastEditTime(x),
      pending: null,
      material: x.part.material ?? null,
      quantity: x.part.quantity ?? null,
      ops: x.routing.operations.length,
      chars: x.inspection.characteristics.length,
      features: x.geometry.features.length,
      faces: x.geometry.face_count,
      setup_min: x.routing.operations.reduce((a, o) => a + o.setup_min, 0),
      run_min: x.routing.operations.reduce((a, o) => a + o.run_min_per_part, 0),
      machine_min: x.routing.operations.reduce((a, o) => a + o.machine_min_per_part, 0),
      thumb: ((x as unknown as Record<string, unknown>).thumb as DraftSummary["thumb"]) ?? null,
      project: x.part.project ?? null,
      make_buy: x.part.make_buy ?? null,
      family: x.routing.family ?? null,
    };
  }
  const part = asObj(x.part);
  const crit = finiteNum(x.drawing_checks_critical);
  const maj = finiteNum(x.drawing_checks_major);
  const baseFail = finiteNum(x.drawing_checks_failed);
  const totalFail = baseFail != null || crit != null || maj != null
    ? Math.max(baseFail ?? 0, (crit ?? 0) + (maj ?? 0))
    : null;
  return {
    id: String(x.id ?? x.draft_id ?? ""),
    part_number: String(x.part_number ?? part.part_number ?? ""),
    // the list's `revision` is the internal draft revision; the part revision is `part_revision`
    revision: String(x.part_revision ?? part.revision ?? x.revision ?? ""),
    description: String(x.description ?? part.description ?? ""),
    status: (x.status as DraftSummary["status"]) ?? "drafted",
    flags: finiteNum(x.flag_count ?? (Array.isArray(x.flags) ? x.flags.length : x.flags)),
    decisions: finiteNum(x.decision_count ?? (x.decisions as { count?: number } | undefined)?.count),
    questions: finiteNum(x.question_count ?? x.questions),
    drawing_checks_failed: totalFail,
    drawing_checks_critical: crit,
    drawing_checks_major: maj,
    updated_at: (x.updated_at ?? x.updated ?? x.created_at ?? null) as string | null,
    pending: null,
    project: (x.project ?? part.project ?? null) as string | null,
    make_buy: (x.make_buy ?? part.make_buy ?? null) as DraftSummary["make_buy"],
    family: (x.family ?? null) as string | null,
  };
}

/** Maps GET /jobs/{id} onto JobState. The API reports state only, so steps are derived from it. */
export function normalizeJob(id: string, x: Record<string, unknown>): JobState {
  const raw = String(x.state ?? x.status ?? "running").toLowerCase();
  const state: JobState["state"] =
    ["done", "succeeded", "success", "complete", "completed", "finished"].includes(raw) ? "done"
      : ["failed", "error"].includes(raw) ? "failed"
        : ["queued", "pending"].includes(raw) ? "queued" : "running";
  const result = (x.result ?? null) as ReleaseResult | null;
  const error = (x.error as string | undefined) ?? (result && !result.ok ? result.error ?? "Release failed" : null);
  const final = result && !result.ok ? "failed" : state;
  // GET /jobs/{id} currently reports state only; step/total/step_labels are used when present
  const step = finiteNum(x.step ?? x.progress) ?? 0;
  const total = finiteNum(x.total) ?? 0;
  const label = String(x.message ?? x.label ?? final);
  const steps = Array.isArray(x.step_labels) ? (x.step_labels as string[]) : null;
  return { id, state: final, step, total, label, steps, result, error: error ?? null };
}

const enc = encodeURIComponent;
const NORM_BASE = BASE.replace(/\/+$/, "");

/** Blob and file URLs from the API are relative to the API root. */
export function apiUrl(u: string): string;
export function apiUrl(u: string | null | undefined): string | null;
export function apiUrl(u: string | null | undefined): string | null {
  if (!u) return null;
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(u) || u.startsWith("//")) return u;
  if (!NORM_BASE) return u;
  if (u === NORM_BASE || u.startsWith(NORM_BASE + "/")) return u;
  return u.startsWith("/") ? NORM_BASE + u : `${NORM_BASE}/${u}`;
}

const thumbOf = (t: unknown): DraftSummary["thumb"] => {
  const x = t as { light?: string; dark?: string } | null | undefined;
  return x?.light ? { light: apiUrl(x.light), dark: apiUrl(x.dark ?? x.light) } : null;
};

/** One row of GET /drafts?limit=..., with the API-relative URLs made absolute. */
export function rowOf(x: Record<string, unknown>): DraftSummary {
  const s = summarize(x);
  return {
    ...s, thumb: thumbOf(x.thumb), glb_lod: apiUrl(x.glb_lod as string | null), gate_pending: !!x.gate_pending,
    material: (x.material as string | null) ?? null, quantity: finiteNum(x.quantity), ops: finiteNum(x.ops), chars: finiteNum(x.chars),
    setup_min: finiteNum(x.setup_min), run_min: finiteNum(x.run_min), machine_min: finiteNum(x.machine_min),
  };
}

/** An upload still drafting (or failed), as a card. */
export function pendingRow(p: Record<string, unknown>): DraftSummary {
  return {
    // the part number and description it was submitted with; the file name when the server is older
    id: String(p.id), part_number: String(p.part_number || p.filename || p.id), revision: "",
    description: String(p.description ?? ""),
    status: "drafted", flags: null, questions: null, updated_at: (p.created_at as string) ?? null,
    pending: { state: String(p.state), error: (p.error as string | null) ?? null,
               filename: (p.filename as string | null) ?? null, stage: (p.stage as string | null) ?? null },
    project: (p.project as string | null) ?? null, make_buy: (p.make_buy as DraftSummary["make_buy"]) ?? null,
  };
}

function absAssets(d: Draft): Draft {
  const a = (d as { assets?: Record<string, string> }).assets;
  if (!a) return d;
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(a)) if (v) out[k] = apiUrl(v);
  return { ...d, assets: out };
}

function listParams(q: ListQuery): string {
  const p = new URLSearchParams({ limit: String(q.limit) });
  if (q.cursor) p.set("cursor", q.cursor);
  if (q.sort) p.set("sort", q.sort);
  if (q.status && q.status !== "all") p.set("status", q.status);
  if (q.project) p.set("project", q.project);
  if (q.q?.trim()) p.set("q", q.q.trim());
  if (q.make_buy) p.set("make_buy", q.make_buy);
  if (q.family) p.set("family", q.family);
  if (q.drawing_failed) p.set("drawing_failed", "1");
  return p.toString();
}

const http: Api = {
  async listDrafts() {
    const body = await req("/drafts");
    const rows = Array.isArray(body) ? body : ((body as { drafts?: unknown[] })?.drafts ?? []);
    const pending = Array.isArray(body) ? [] : ((body as { pending?: Record<string, unknown>[] })?.pending ?? []);
    return [...pending.map(pendingRow), ...(rows as Record<string, unknown>[]).map(summarize)];
  },
  async listPage(q) {
    const b = asObj(await req(`/drafts?${listParams(q)}`, { signal: q.signal }));
    const rows = (Array.isArray(b.drafts) ? (b.drafts as Record<string, unknown>[]) : []).map(rowOf);
    return {
      rows,
      pending: (Array.isArray(b.pending) ? (b.pending as Record<string, unknown>[]) : []).map(pendingRow),
      next_cursor: (b.next_cursor as string | null) ?? null,
      total: finiteNum(b.total) ?? rows.length,
      projects: Array.isArray(b.projects) ? (b.projects as string[]) : [],
      version: finiteNum(b.version) ?? 0,
      pending_total: finiteNum(b.pending_total),
    };
  },
  async summary(project, signal) {
    const b = asObj(await req(`/drafts/summary${project ? `?project=${enc(project)}` : ""}`, { signal })) as Partial<DraftsSummary>;
    return {
      total: b.total ?? 0, by_status: b.by_status ?? {}, review: b.review ?? 0, approved: b.approved ?? 0, releasing: b.releasing ?? 0,
      released: b.released ?? 0, failed: b.failed ?? 0, decisions: b.decisions ?? 0, exact: b.exact ?? true,
      gate_pending: b.gate_pending ?? 0, projects: b.projects ?? [], pending: finiteNum(b.pending) ?? 0, version: b.version ?? 0,
    };
  },
  async projects(opts) {
    const p = new URLSearchParams();
    if (opts?.project) p.set("project", opts.project);
    if (opts?.sort) p.set("sort", opts.sort);
    if (opts?.q?.trim()) p.set("q", opts.q.trim());
    const qs = p.toString();
    return (await req(`/projects${qs ? `?${qs}` : ""}`, { signal: opts?.signal })) as ProjectsOverview;
  },
  async queue(signal) {
    const b = asObj(await req("/queue", { signal })) as Partial<QueueState>;
    return { runner: !!b.runner, queue: { queued: 0, running: 0, done: 0, failed: 0, ...(b.queue ?? {}) },
      workers: b.workers ?? null, version: finiteNum(b.version) ?? 0 };
  },
  async getAsset(url: string, kind: "binary" | "text", signal?: AbortSignal) {
    const target = apiUrl(url);
    if (!target) throw new ApiError(400, "empty asset url");
    const r = await fetchOk(target, { signal });
    return (kind === "binary" ? r.arrayBuffer() : r.text()) as never;
  },
  async getDraft(id) {
    const { status, body } = await reqRaw(`/drafts/${enc(id)}`);
    if (isDraft(body)) return absAssets(body);
    const b = (body ?? {}) as { state?: string; error?: string | null };
    if (status === 202 || b.state) throw new DraftPending(b.state ?? "pending", b.error ?? null);
    throw new ApiError(status, "unexpected draft response");
  },
  async uploadPart(f, signal) {
    const fd = new FormData();
    if (f.file) fd.append("file", f.file, f.file.name);
    if (f.cut_dxf) fd.append("cut_dxf", f.cut_dxf, f.cut_dxf.name);
    fd.append("part_number", f.part_number);
    fd.append("revision", f.revision);
    fd.append("description", f.description);
    if (f.material) fd.append("material", f.material);
    if (f.quantity) fd.append("quantity", f.quantity);
    if (f.finish) fd.append("finish", f.finish);
    if (f.make_buy) fd.append("make_buy", f.make_buy);
    if (f.process_family) fd.append("process_family", f.process_family);
    if (f.project) fd.append("project", f.project);
    if (f.supplier) fd.append("supplier", f.supplier);
    if (f.mpn) fd.append("mpn", f.mpn);
    if (f.mass_kg) fd.append("mass_kg", f.mass_kg);
    if (f.shell_thickness_mm) fd.append("shell_thickness_mm", f.shell_thickness_mm);
    if (f.spec) fd.append("spec", f.spec);
    if (f.facility) fd.append("facility", f.facility);
    if (f.unit_cost) fd.append("unit_cost", f.unit_cost);
    if (f.currency) fd.append("currency", f.currency);
    if (f.ply_schedule) fd.append("ply_schedule", f.ply_schedule);
    if (f.cure_cycle) fd.append("cure_cycle", f.cure_cycle);
    if (f.serialized) fd.append("serialized", "true");
    if (f.requirements?.length) fd.append("requirements", JSON.stringify(f.requirements));
    if (f.notes?.length) fd.append("notes", JSON.stringify(f.notes));
    if (currentUser) fd.append("user", currentUser);
    const body = asObj(await req("/parts", { method: "POST", body: fd, signal }));
    const id = body.draft_id ?? body.id ?? null;
    return {
      id: id == null ? null : String(id),
      state: typeof body.state === "string" ? body.state : undefined,
      error: body.error == null ? null : String(body.error),
    };
  },
  async patchOperation(id, seq, patch) {
    const b = await req(`/drafts/${enc(id)}/routing/operations/${seq}`, json("PATCH", patch));
    return isDraft(b) ? absAssets(b) : this.getDraft(id);
  },
  async patchCharacteristic(id, charId, patch) {
    const b = await req(`/drafts/${enc(id)}/inspection/${enc(charId)}`, json("PATCH", patch));
    return isDraft(b) ? absAssets(b) : this.getDraft(id);
  },
  async answer(id, answers) {
    const b = await req(`/drafts/${enc(id)}/answers`, json("POST", { answers }));
    return isDraft(b) ? absAssets(b) : this.getDraft(id);
  },
  async confirmConfirmation(id, index, reason) {
    await req(`/drafts/${enc(id)}/confirmations/${index}`, json("POST", { reason }));
    return this.getDraft(id);
  },
  async withdraw(id, reason) {
    const b = await req(`/drafts/${enc(id)}/withdraw`, json("POST", { reason }));
    return isDraft(b) ? absAssets(b) : this.getDraft(id);
  },
  async answerQuestion(id, index, reason) {
    const b = asObj(await req(`/drafts/${enc(id)}/questions/${index}/answer`, json("POST", { reason })));
    return this.getDraft(typeof b.draft_id === "string" && b.draft_id ? b.draft_id : id);
  },
  async attachDrawing(id, file) {
    if (!file) {
      const b = await req(`/drafts/${enc(id)}/drawing/attachment`, json("DELETE", {}));
      return isDraft(b) ? absAssets(b) : this.getDraft(id);
    }
    const fd = new FormData();
    fd.append("file", file, file.name);
    if (currentUser) fd.append("user", currentUser);
    const b = await req(`/drafts/${enc(id)}/drawing/attachment`, { method: "POST", body: fd });
    return isDraft(b) ? absAssets(b) : this.getDraft(id);
  },
  attachedDrawingUrl(id) {
    return id.trim() ? `${BASE}/files/${enc(id.trim())}/shop_drawing.pdf` : null;
  },
  async bulkConfirm(items, reason) {
    return (await req("/decisions/confirm", json("POST", { items, reason }))) as BulkResult;
  },
  async reviewRules(signal) {
    const b = asObj(await req("/shop/review-rules", { signal })) as { rules?: ReviewRule[] };
    return Array.isArray(b.rules) ? b.rules : [];
  },
  async addReviewRule(cause, maxGapPct, reason) {
    return (await req("/shop/review-rules", json("POST", {
      cause, ...(maxGapPct != null ? { max_gap_pct: maxGapPct } : {}), ...(reason ? { reason } : {}) }))) as
      { rule: ReviewRule; applied: { draft_id: string; refs: string[] }[] };
  },
  async deleteReviewRule(id, opts) {
    await req(`/shop/review-rules/${enc(id)}`, json("DELETE", {
      ...(opts?.version ? { base_version: opts.version } : {}),
      ...(opts?.reason ? { reason: opts.reason } : {}),
    }));
  },
  async approve(id, accept, reason, withoutDrawing, waiverReason) {
    guardApproverName(currentUser);
    const b = await req(`/drafts/${enc(id)}/approve`, json("POST", {
      accept,
      ...(reason ? { reason } : {}),
      ...(withoutDrawing ? { without_drawing: true } : {}),
      ...(waiverReason ? { waiver_reason: waiverReason } : {}),
    }));
    return isDraft(b) ? absAssets(b) : this.getDraft(id);
  },
  async release(id) {
    const b = asObj(await req(`/drafts/${enc(id)}/release`, json("POST", {})));
    if (b.job_id == null || String(b.job_id).trim() === "") {
      throw new ApiError(502, "502: missing job_id in release response");
    }
    return { job_id: String(b.job_id) };
  },
  async me(signal) {
    const b = asObj(await req("/me", { signal }));
    const roles = Array.isArray(b.roles) ? b.roles.filter((r): r is Me["roles"][number] => typeof r === "string") : [];
    const rawMode = typeof b.mode === "string" ? b.mode.trim() : "";
    const mode: Me["mode"] = rawMode === "local" || rawMode === "proxy" || rawMode === "custom" ? rawMode : "proxy";
    return {
      user: typeof b.user === "string" ? b.user : null,
      roles,
      mode,
      label: typeof b.label === "string" ? b.label : null,
    };
  },
  async health() {
    const b = asObj(await req("/health"));
    const carbon = (b.carbon ?? null) as HealthInfo["carbon"];
    const rawLabel = (typeof b.erp_label === "string" && b.erp_label.trim())
      ? b.erp_label.trim()
      : (typeof carbon?.label === "string" && carbon.label.trim())
        ? carbon.label.trim()
        : "ERP";
    return {
      ok: b.ok !== false,
      auth_mode: String(b.auth_mode ?? b.auth ?? "proxy"),
      erp_label: rawLabel,
      independent_approval: !!b.independent_approval,
      carbon,
    };
  },
  async compare(params) {
    const p = new URLSearchParams();
    if (params.base_project) p.set("base_project", params.base_project);
    if (params.target_project) p.set("target_project", params.target_project);
    if (params.base_rev) p.set("base_rev", params.base_rev);
    if (params.target_rev) p.set("target_rev", params.target_rev);
    return (await req(`/compare?${p.toString()}`)) as CompareResult;
  },
  exportUrl(id, kind) {
    return id.trim() && ["traveler", "quote", "fai", "qif", "print"].includes(kind)
      ? `${BASE}/drafts/${enc(id.trim())}/exports/${enc(kind)}`
      : null;
  },
  sourceFileUrl(id, kind) {
    return id.trim() && kind.trim()
      ? `${BASE}/drafts/${enc(id.trim())}/files/${enc(kind.trim())}`
      : null;
  },
  projectPackageUrl(project) {
    return project.trim() ? `${BASE}/projects/${enc(project.trim())}/package.zip` : null;
  },
  async getJob(jobId) {
    return normalizeJob(jobId, asObj(await req(`/jobs/${enc(jobId)}`)));
  },
  async getAudit(id) {
    const b = await req(`/drafts/${enc(id)}/audit`);
    if (Array.isArray(b)) return b as AuditRow[];
    const audit = asObj(b).audit;
    return Array.isArray(audit) ? (audit as AuditRow[]) : [];
  },
  async getFile(id: string, name: string, kind: "binary" | "text", signal?: AbortSignal) {
    const r = await fetchOk(`${BASE}/files/${enc(id)}/${enc(name)}`, { signal });
    return (kind === "binary" ? r.arrayBuffer() : r.text()) as never;
  },
};

let impl: Promise<Api> | null = null;
/** Calls that can change what is left to decide; after each, the header's Decisions count refreshes. */
const CHANGES = new Set<keyof Api>([
  "uploadPart", "patchOperation", "patchCharacteristic", "answer", "answerQuestion", "confirmConfirmation",
  "withdraw", "attachDrawing", "approve", "release", "bulkConfirm", "addReviewRule", "deleteReviewRule",
]);
export const DECISIONS_EVENT = "mfgr:decisions";

function signalling(a: Api): Api {
  const out = { ...a } as Record<string, unknown>;
  for (const k of CHANGES) {
    const f = a[k] as unknown as (...args: unknown[]) => Promise<unknown>;
    out[k] = async (...args: unknown[]) => {
      try { return await f.apply(a, args); }
      finally {
        if (typeof window !== "undefined") window.dispatchEvent(new Event(DECISIONS_EVENT));
      }
    };
  }
  return out as unknown as Api;
}

export function api(): Promise<Api> {
  if (!impl) {
    impl = (MOCK ? import("./mock/mockApi").then((m) => m.mockApi) : Promise.resolve(http))
      .then(signalling)
      .catch((err) => {
        impl = null;
        throw err;
      });
  }
  return impl;
}
