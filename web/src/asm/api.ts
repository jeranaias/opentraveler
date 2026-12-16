// Client for the assembly routes (src/mfgr/api/assembly.py). Every change needs a reason
// (MBOM edits, reorders, deletes) and returns the assembly view. In mock mode
// (VITE_MOCK=1) the same interface runs on the sample cart in src/mock/asm/.

import { ApiError, BASE, MOCK, apiUrl, getUser } from "../api";
import { guardApproverName } from "../names";
import type { AsmSort } from "../projects";
import type { AsmSummary, AssemblyView, HistoryRow, Scene } from "./types";

export interface AsmListQuery {
  project?: string;
  q?: string;
  status?: string;
  sort?: AsmSort;
}

export interface ImportFields {
  bom: File;
  sequence?: File | null;
  step?: File | null;
  meshes?: File[];
  project?: string;
  declared_mass_kg?: string;
}

export type OutputName = "drawing.pdf" | `drawing-${number}.svg` | `drawing-${number}.dxf` | "instructions.html"
  | "instructions.pdf" | "kits.html" | "kits.pdf" | "kits.csv" | "dfa.html" | "dfa.pdf" | "dfa-change-requests.json"
  | `traveler-${string}.html` | `traveler-${string}.pdf` | "traveler-preview.pdf" | "ebom.csv" | "mbom.csv";

export interface WaiveGateOpts {
  role?: string | null;
  op_seq?: number | null;
  part_ref?: string | null;
  ref?: string | null;
  op?: number | null;
}

const STATIC_OUTPUTS = new Set([
  "drawing.pdf", "instructions.html", "instructions.pdf", "kits.html", "kits.pdf", "kits.csv",
  "dfa.html", "dfa.pdf", "dfa-change-requests.json", "traveler-preview.pdf", "ebom.csv", "mbom.csv",
]);
const PARAM_OUTPUT = /^(?:drawing-\d+\.(?:svg|dxf)|traveler-[A-Za-z0-9._-]{1,64}\.(?:html|pdf))$/;

export function safeOutputSegment(name: OutputName): string | null {
  const s = String(name ?? "").trim();
  if (STATIC_OUTPUTS.has(s) || PARAM_OUTPUT.test(s)) return encodeURIComponent(s);
  return null;
}

/** Resolve an assembly document / export URL synchronously for HTTP mode (null in mock mode). */
export function asmOutputUrl(id: string, name: OutputName): string | null {
  if (MOCK) return null;
  const seg = safeOutputSegment(name);
  if (!seg || !id.trim()) return null;
  const eid = encodeURIComponent(id);
  if (name === "traveler-preview.pdf") return `${BASE}/assemblies/${eid}/traveler/preview.pdf`;
  if (name === "kits.csv") return `${BASE}/assemblies/${eid}/kits.csv`;
  if (name === "kits.pdf") return `${BASE}/assemblies/${eid}/kits.pdf`;
  if (name === "ebom.csv") return `${BASE}/assemblies/${eid}/ebom.csv`;
  if (name === "mbom.csv") return `${BASE}/assemblies/${eid}/mbom.csv`;
  return `${BASE}/assemblies/${eid}/outputs/${seg}`;
}

export interface AsmApi {
  list(q?: AsmListQuery): Promise<AsmSummary[]>;
  get(id: string): Promise<AssemblyView>;
  scene(id: string): Promise<Scene>;
  /** an item mesh: from its immutable /blobs URL when the scene gives one (browser-cached), else by part number */
  mesh(id: string, pn: string, blob?: string): Promise<ArrayBuffer>;
  history(id: string): Promise<HistoryRow[]>;
  importBom(f: ImportFields, signal?: AbortSignal): Promise<AssemblyView>;
  mbom(id: string, action: string, body: Record<string, unknown>, reason: string): Promise<AssemblyView>;
  editOp(id: string, seq: number, changes: Record<string, unknown>, reason?: string): Promise<AssemblyView>;
  updateOpPath(id: string, seq: number, line: string, waypoints: number[][], reason?: string): Promise<AssemblyView>;
  reorder(id: string, order: number[], reason: string): Promise<AssemblyView>;
  addOp(id: string, after: number | null, title: string, kind: string, reason?: string): Promise<AssemblyView>;
  deleteOp(id: string, seq: number, reason: string): Promise<AssemblyView>;
  moveConsume(id: string, line: string, to: number, reason?: string): Promise<AssemblyView>;
  redraft(id: string, sequence: File | null, reason: string): Promise<AssemblyView>;
  propose(id: string, reason?: string): Promise<AssemblyView>;
  confirmSuggestion(id: string, sid: string, reason?: string): Promise<AssemblyView>;
  confirmAllSuggestions(id: string, reason?: string): Promise<AssemblyView>;
  rejectSuggestion(id: string, sid: string, reason: string): Promise<AssemblyView>;
  answer(id: string, qid: string, value: Record<string, unknown> | null, reason?: string, acceptProposal?: boolean): Promise<AssemblyView>;
  waiveGate(id: string, gate: string, reason: string, opts?: WaiveGateOpts): Promise<AssemblyView>;
  revokeWaiver(id: string, waiverId: string, reason: string): Promise<AssemblyView>;
  approve(id: string, reason?: string): Promise<AssemblyView>;
  release(id: string, reason?: string): Promise<{ job_id: string }>;
  job(jobId: string): Promise<{ state: string; result?: Record<string, unknown> | null; error?: string | null }>;
  addSerials(id: string, serials: string[]): Promise<AssemblyView>;
  signoff(id: string, serial: string, seq: number, status: string, values: Record<string, string>, ncr?: string, actualMin?: number | null): Promise<AssemblyView>;
  /** a URL for a document, or null where the sample has none */
  outputUrl(id: string, name: OutputName): string | null;
  /** URL for one DFA finding's Datum-importable change-request JSON, or null in mock mode */
  dfaChangeRequestUrl(id: string, findingId: string): string | null;
  /** inline text of a document (the drawing SVG, the kits page) */
  outputText(id: string, name: OutputName): Promise<string>;
}

const enc = encodeURIComponent;

async function req(path: string, init?: RequestInit): Promise<unknown> {
  const headers = new Headers(init?.headers);
  const user = getUser();
  if (user) headers.set("X-User", user);
  const r = await fetch(BASE + path, { ...init, headers });
  const text = await r.text();
  let body: unknown = text;
  try { body = text ? JSON.parse(text) : null; } catch { /* plain text */ }
  if (!r.ok) {
    const d = body && typeof body === "object" && "detail" in body ? (body as { detail: unknown }).detail : body;
    const raw = d != null ? (typeof d === "string" ? d : Array.isArray(d) ? d.map((x) => (x && typeof x === "object" && "msg" in x ? String(x.msg) : JSON.stringify(x))).join("; ") : JSON.stringify(d)) : "";
    const msg = raw || text || `HTTP ${r.status}${r.statusText ? ` ${r.statusText}` : ""}`;
    throw new ApiError(r.status, msg, d);
  }
  return body;
}

const post = (body: Record<string, unknown>, method = "POST"): RequestInit => {
  const user = getUser();
  return {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(user ? { user, ...body } : body),
  };
};

const http: AsmApi = {
  async list(q) {
    const p = new URLSearchParams();
    if (q?.project) p.set("project", q.project);
    if (q?.q?.trim()) p.set("q", q.q.trim());
    if (q?.status && q.status !== "all") p.set("status", q.status);
    if (q?.sort) p.set("sort", q.sort);
    const qs = p.toString();
    return (await req(`/assemblies${qs ? `?${qs}` : ""}`)) as AsmSummary[];
  },
  async get(id) { return (await req(`/assemblies/${enc(id)}`)) as AssemblyView; },
  async scene(id) { return (await req(`/assemblies/${enc(id)}/scene`)) as Scene; },
  async mesh(id, pn, blob) {
    const url = (blob ? apiUrl(blob) : null) ?? `${BASE}/assemblies/${enc(id)}/mesh/${enc(pn)}.glb`;
    const user = getUser();
    const headers: Record<string, string> = {};
    if (user && !/^(?:blob|data):/i.test(url)) headers["X-User"] = user;
    const r = await fetch(url, { headers });
    if (!r.ok) {
      const text = await r.text().catch(() => "");
      throw new ApiError(r.status, text || `${r.status}: no mesh for ${pn}`);
    }
    return r.arrayBuffer();
  },
  async history(id) { return (await req(`/assemblies/${enc(id)}/history`)) as HistoryRow[]; },
  async importBom(f, signal) {
    const fd = new FormData();
    fd.append("bom", f.bom, f.bom.name);
    if (f.sequence) fd.append("sequence", f.sequence, f.sequence.name);
    if (f.step) fd.append("step", f.step, f.step.name);
    for (const m of f.meshes ?? []) fd.append("meshes", m, m.name);
    if (f.project) fd.append("project", f.project);
    if (f.declared_mass_kg) fd.append("declared_mass_kg", f.declared_mass_kg);
    const user = getUser();
    if (user) fd.append("user", user);
    const res = await req("/assemblies", { method: "POST", body: fd, signal }) as AssemblyView | { job_id: string; assembly_id?: string; status?: string };
    if (res && typeof res === "object" && "job_id" in res && !("operations" in res)) {
      const jobId = res.job_id;
      let asmId = res.assembly_id;
      const deadline = Date.now() + 5 * 60_000;
      let delayMs = 500;
      let transientErrors = 0;
      while (Date.now() < deadline) {
        if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
        await new Promise((r, rej) => {
          const onAbort = () => { clearTimeout(timer); rej(new DOMException("Aborted", "AbortError")); };
          const timer = setTimeout(() => { signal?.removeEventListener("abort", onAbort); r(undefined); }, delayMs);
          signal?.addEventListener("abort", onAbort, { once: true });
        });
        try {
          const st = await req(`/assemblies/jobs/${enc(jobId)}`, { signal }) as { status?: string; state?: string; assembly_id?: string; error?: string | null };
          transientErrors = 0;
          const state = st.status ?? st.state ?? "";
          if (st.assembly_id) asmId = st.assembly_id;
          if (state === "failed" || state === "error") throw new ApiError(500, st.error || "Assembly import failed");
          if ((state === "done" || state === "completed" || state === "ready") && asmId) return http.get(asmId);
        } catch (err) {
          if ((err as Error)?.name === "AbortError") throw err;
          if (err instanceof ApiError && err.status >= 400 && err.status < 500) throw err;
          transientErrors++;
          if (transientErrors >= 4) throw err;
        }
        delayMs = Math.min(2000, Math.round(delayMs * 1.4));
      }
      throw new ApiError(504, "Assembly drafting timed out while waiting for background job");
    }
    return res as AssemblyView;
  },
  async mbom(id, action, body, reason) { return (await req(`/assemblies/${enc(id)}/mbom/${enc(action)}`, post({ ...body, reason }))) as AssemblyView; },
  async editOp(id, seq, changes, reason) { return (await req(`/assemblies/${enc(id)}/operations/${seq}`, post({ changes, reason }, "PATCH"))) as AssemblyView; },
  async updateOpPath(id, seq, line, waypoints, reason) {
    return (await req(`/assemblies/${enc(id)}/ops/${seq}/path`, post({ line, waypoints, reason: reason || "Updated insertion path waypoints" }, "PATCH"))) as AssemblyView;
  },
  async reorder(id, order, reason) { return (await req(`/assemblies/${enc(id)}/operations/reorder`, post({ order, reason }))) as AssemblyView; },
  async addOp(id, after, title, kind, reason) { return (await req(`/assemblies/${enc(id)}/operations`, post({ after, title, kind, reason }))) as AssemblyView; },
  async deleteOp(id, seq, reason) { return (await req(`/assemblies/${enc(id)}/operations/${seq}`, post({ reason }, "DELETE"))) as AssemblyView; },
  async moveConsume(id, line, to, reason) { return (await req(`/assemblies/${enc(id)}/consume`, post({ line, to, reason }))) as AssemblyView; },
  async redraft(id, sequence, reason) {
    const fd = new FormData();
    if (sequence) fd.append("sequence", sequence, sequence.name);
    fd.append("reason", reason);
    fd.append("user", getUser());
    return (await req(`/assemblies/${enc(id)}/sequence`, { method: "POST", body: fd })) as AssemblyView;
  },
  async propose(id, reason) {
    return (await req(`/assemblies/${enc(id)}/propose`, post({ reason }))) as AssemblyView;
  },
  async confirmSuggestion(id, sid, reason) {
    return (await req(`/assemblies/${enc(id)}/suggestions/${sid}/confirm`, post({ reason }))) as AssemblyView;
  },
  async confirmAllSuggestions(id, reason) {
    return (await req(`/assemblies/${enc(id)}/suggestions/confirm-all`, post({ reason }))) as AssemblyView;
  },
  async rejectSuggestion(id, sid, reason) {
    return (await req(`/assemblies/${enc(id)}/suggestions/${sid}/reject`, post({ reason }))) as AssemblyView;
  },
  async answer(id, qid, value, reason, acceptProposal) {
    return (await req(`/assemblies/${enc(id)}/questions/${qid}/answer`, post({ value, reason, accept_proposal: !!acceptProposal }))) as AssemblyView;
  },
  async waiveGate(id, gate, reason, opts) {
    guardApproverName();
    const opSeq = opts?.op_seq ?? opts?.op ?? null;
    const partRef = (opts?.part_ref ?? opts?.ref ?? "") || null;
    const role = (opts?.role ?? "approver") || "approver";
    try {
      return (await req(
        `/assemblies/${enc(id)}/gates/${enc(gate)}/waive`,
        post({ reason, role, op_seq: opSeq, part_ref: partRef }),
      )) as AssemblyView;
    } catch (e) {
      if (e instanceof ApiError && (e.status === 404 || e.status === 405)) {
        return (await req(`/assemblies/${enc(id)}/waivers`, post({ gate, reason, part_ref: partRef, op_seq: opSeq }))) as AssemblyView;
      }
      throw e;
    }
  },
  async revokeWaiver(id, waiverId, reason) {
    guardApproverName();
    return (await req(`/assemblies/${enc(id)}/waivers/${enc(waiverId)}`, post({ reason }, "DELETE"))) as AssemblyView;
  },
  async approve(id, reason) { guardApproverName(); return (await req(`/assemblies/${enc(id)}/approve`, post({ reason }))) as AssemblyView; },
  async release(id, reason) {
    guardApproverName();
    const b = (await req(`/assemblies/${enc(id)}/release`, post(reason ? { reason } : {}))) as { job_id: string };
    return { job_id: b.job_id };
  },
  async job(jobId) { return (await req(`/jobs/${enc(jobId)}`)) as { state: string; result?: Record<string, unknown> | null; error?: string | null }; },
  async addSerials(id, serials) { return (await req(`/assemblies/${enc(id)}/serials`, post({ serials }))) as AssemblyView; },
  async signoff(id, serial, seq, status, values, ncr, actualMin) {
    return (await req(`/assemblies/${enc(id)}/serials/${enc(serial)}/ops/${seq}`, post({ status, values, ncr: ncr || null, actual_min: actualMin ?? null }))) as AssemblyView;
  },
  outputUrl(id, name) { return asmOutputUrl(id, name); },
  dfaChangeRequestUrl(id, findingId) { return MOCK ? null : `${BASE}/assemblies/${enc(id)}/dfa/change-requests/${enc(findingId)}`; },
  async outputText(id, name) {
    const seg = safeOutputSegment(name);
    if (!seg) throw new ApiError(400, `Invalid output name: ${String(name)}`);
    const user = getUser();
    const headers: Record<string, string> = {};
    if (user) headers["X-User"] = user;
    const r = await fetch(`${BASE}/assemblies/${enc(id)}/outputs/${seg}`, { headers });
    if (!r.ok) throw new ApiError(r.status, `${r.status}: ${name}`);
    return r.text();
  },
};

let impl: Promise<AsmApi> | null = null;
export function asmApi(): Promise<AsmApi> {
  if (!impl) {
    impl = (MOCK ? import("../mock/asmMock").then((m) => m.asmMock) : Promise.resolve(http)).catch((err) => {
      impl = null;
      throw err;
    });
  }
  return impl;
}
