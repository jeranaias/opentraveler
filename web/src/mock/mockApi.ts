// In-memory backend for VITE_MOCK=1. Same Api interface and the same rules as
// src/mfgr/api: an edit confirms the line; confirming a line unchanged needs a
// reason; approval needs the approver role, every flag edited or accepted with a
// reason (critical lines and the drawing each confirmed with their own reason),
// no open questions and no open re-draft merges; edits after approval revoke it;
// a re-draft keeps the engineer's edits and opens a merge where it moved one.
// Small delays keep loading states visible.
//
// ?auth=proxy shows the signed-in view (approver), ?auth=reviewer a reviewer
// without the approver role; otherwise local mode.
//
// Perf tests: ?mockParts=N (or VITE_MOCK_PARTS=N at build time) adds N synthetic parts
// ("BRACKET-0001", "SHAFT-0006", ...), each a copy of one sample part made in full only
// when it is opened; ?mockJobs=N shows N uploads drafting forever (GET /queue reports them
// running and the store version moves as their stage changes).

import type { Api, DraftsSummary, ListQuery } from "../api";
import { ApiError, DraftPending, getUser, normalizeJob, pendingRow, summarize } from "../api";
import type { ProjectDashboard, ShopUsage } from "../projects";
import { filterProjects, sortProjects } from "../projects";
import type { AcceptItem, ApprovalVoid, AuditRow, CompareResult, Confidence, Draft, DraftStatus, DraftSummary, HealthInfo, JobState, Me, Merge, ReleaseRecord, ReleaseResult } from "../types";
import { acceptableRefs, draftConfirmations, isPrintSpecField, needsConfirm, openQuestions, pendingMerges, questionField, reasonOk, reasonedQuestion, waiverReasonOk } from "../flags";
import { drawingBlock, drawingGate, hasOperationFor, manualOpQuestion, missingOperations, openDecisions } from "../decide";
import { DRAFTED_AT, HERO, draftId, heroDraft, heroFiles, heroFolders, heroRedraft } from "./sample";
import { guardApproverName, nameProblem } from "../names";
import { mockOps, recordMockRelease } from "../ops/mockOps";
import type { Affected, ReviewRule, ShopConfig } from "../shopTypes";
import { canonicalSha256, hash32 } from "./sha256";

const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));
const clone = <T,>(x: T): T => JSON.parse(JSON.stringify(x)) as T;
const now = () => new Date().toISOString();
const eq = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

const REVIEWED = "engineer confirmed";
const MERGE_REASON = "re-draft changed a value you reviewed; keep yours or take the re-draft";
const LOCAL_LABEL = "Local mode: no sign-in. Every action is recorded under the name you type.";
const OP_FIELDS = ["work_center_id", "description", "setup_min", "run_min_per_part", "machine_min_per_part"];
const CHAR_FIELDS = ["description", "nominal", "plus", "minus", "gauge", "sampling", "operation_seq", "critical"];

// ?independent=1 turns on independent approval (MFGR_INDEPENDENT_APPROVAL)
const INDEPENDENT = (() => { try { return new URLSearchParams(location.search).get("independent") === "1"; } catch { return false; } })();
const AUTHOR_ACTIONS = ["edit", "confirm", "merge_resolved", "answer", "drawing_attached", "drawing_detached"];
function authors(id: string): string[] {
  return [...new Set((audit.get(id) ?? []).filter((a) => AUTHOR_ACTIONS.includes(a.action) && a.actor && a.actor !== "system")
    .map((a) => String(a.actor)))].sort();
}

const voids = new Map<string, ApprovalVoid>();     // approvals an edit or answer made void
const ownDrawings = new Map<string, string>();      // draft id -> object URL of the attached shop drawing
const MAX_OWN_DRAWINGS = 64;
function revokeOwnDrawing(id: string) {
  const prev = ownDrawings.get(id);
  if (prev) {
    try { URL.revokeObjectURL(prev); } catch { /* SSR / already revoked */ }
    ownDrawings.delete(id);
  }
}
const withheld = new Map<string, boolean>();        // approved as "release without drawing"
const releases = new Map<string, ReleaseRecord>();  // what the release returned
const DRAWING_WITHHELD = "drawing: not released; the sheet has not passed the checker gate (STEP only)";

/** The API's draft view: the draft plus the review facts (app.view). */
function view(d: Draft): Draft {
  const v: Draft = { ...clone(d), decisions: undefined, drawing_gate: undefined, missing_operations: undefined };
  const gate = drawingGate(v);
  const dec = openDecisions(v);
  const open = v.status === "drafted" || v.status === "in_review";
  const drawing = open && !gate.attached && (gate.checks_failed.length > 0 || gate.checker.ok !== true) ? 1 : 0;
  return {
    ...v, independent_approval: INDEPENDENT, authors: INDEPENDENT ? authors(d.id) : [],
    // a drawing flagged as a line and failing the gate is one decision (open_decisions in service.py)
    drawing_gate: gate, decisions: { ...dec, drawing, lines: drawing ? dec.lines.filter((r) => r !== "drawing") : dec.lines,
      count: dec.count + drawing - (drawing && dec.lines.includes("drawing") ? 1 : 0) },
    missing_operations: missingOperations(v),
    approval_void: v.approved_by ? null : voids.get(d.id) ?? null,
    release_without_drawing: !!v.approved_by && !!withheld.get(d.id),
    release: v.status === "released" ? releases.get(d.id) ?? null : null,
    assets: assetsOf(d.id),
  };
}

function assetsOf(id: string): Draft["assets"] {
  const f = heroFiles[folder.get(id) ?? ""];
  return f ? { glb: f.glb, thumb_light: f.thumb.light, thumb_dark: f.thumb.dark } : undefined;
}

const AUTH = (() => { try { return new URLSearchParams(location.search).get("auth") ?? "local"; } catch { return "local"; } })();
function me(): Me {
  if (AUTH === "proxy") return { user: "j.smith", roles: ["approver", "reviewer"], mode: "proxy", label: null };
  if (AUTH === "reviewer") return { user: "r.lee", roles: ["reviewer"], mode: "proxy", label: null };
  const user = getUser() || "engineer";
  const roles: Me["roles"] = nameProblem(user) ? ["reviewer"] : ["approver", "reviewer"];
  return { user, roles, mode: "local", label: LOCAL_LABEL };
}
const who = () => me().user || "engineer";
const stamp = () => { const m = me(); return { mode: m.mode, roles: m.roles }; };

const drafts = new Map<string, Draft>();
const folder = new Map<string, string>(); // draft id -> hero folder (files)
const updated = new Map<string, string>();
const audit = new Map<string, AuditRow[]>();
let auditSeq = 0;
/** the store version GET /drafts and GET /queue report; every recorded change moves it */
let storeVersion = 1;

function log(id: string, actor: string, action: string, field: string | null, old: unknown, nw: unknown,
  at = now(), reason: string | null = null) {
  const rows = audit.get(id) ?? [];
  rows.push({ seq: ++auditSeq, at, actor, action, field, old, new: nw, reason,
    auth: actor === "system" ? null : stamp() });
  audit.set(id, rows);
  updated.set(id, at);
  storeVersion++;
}

const confirm = (c: Confidence): Confidence => ({ ...c, ready: true, reasons: [REVIEWED] });
const reviewed = (c: Confidence) => c.ready === true && c.reasons.includes(REVIEWED);

const HERO_PROJECT: Record<string, string> = {
  robot_elbow_bracket: "Bracket Kit",
  gearbox_housing: "Bracket Kit",
  quad_motor_mount: "Bracket Kit",
  spindle_shaft: "Bracket Kit",
  welded_bracket: "Bracket Kit",
  uav_motor_firewall: "Mini UAV Airframe",
  uav_wing_rib: "Mini UAV Airframe",
  uav_avionics_tray: "Mini UAV Airframe",
  sheet_enclosure: "Sheet-Metal Enclosure",
  heatsink_block: "Sheet-Metal Enclosure",
  pump_hub: "Sheet-Metal Enclosure",
};

interface SeedState {
  status: DraftStatus;
  by: string;
  at: string;
  sha?: string;
}

const SEED_STATE: Record<string, SeedState> = {
  quad_motor_mount: { status: "released", by: "m.chen", at: "2026-12-01T15:30:00Z", sha: "9a1e4c7f2d8b053a6e9c1f4b7d2a8e5c0f3b6d9a2c5e8f1b4d7a0c3e6f9b2d5a" },
  spindle_shaft: { status: "released", by: "m.chen", at: "2026-11-30T14:10:00Z", sha: "4e7b0d3a6c9f2158e0b3d6a9c2f5e8b1d4a7c0f3e6b9d2a5c8f1e4b7d0a3c6f9" },
  welded_bracket: { status: "approved", by: "m.chen", at: "2026-12-01T13:15:00Z", sha: "1c5e8f2a4b7d9063c8a1e4f7b0d3a6c9e2f5b8d1a4c7e0f3b6d9a2c5e8f1b4d7" },
  uav_avionics_tray: { status: "released", by: "r.patel", at: "2026-12-03T10:05:00Z", sha: "6d0f3a9e8b2c4175d9e3f0a1c6b8e2d4f7a9c1b3e5d0f2a4c6b8d0e2f4a6c8b0" },
  sheet_enclosure: { status: "approved", by: "a.lin", at: "2026-12-03T09:10:00Z", sha: "5f8a2c4e6b0d1937f5a8c1e4b7d0a3c6e9f2b5d8a1c4e7f0b3d6a9c2e5f8b1d4" },
  heatsink_block: { status: "released", by: "a.lin", at: "2026-12-02T17:10:00Z", sha: "2b7e91f4c8a30d6e5f1b4c9a2e7d803f1c6a5e4b9d20f7c3a8e1b6d4f90c2a5e" },
};

/** Seed: 3 synthetic projects (Bracket Kit, Mini UAV Airframe, Sheet-Metal Enclosure)
 * spanning in-review, approved, and mock-ERP released states so the demo reflects a live shop. */
for (const f of heroFolders) {
  const d = heroDraft(f);
  if (!d) continue;
  const at = DRAFTED_AT[f] ?? "2026-12-01T09:00:00Z";
  d.id = draftId(d, new Set(drafts.keys()));
  folder.set(d.id, f);
  d.part = { ...d.part, project: d.part.project || HERO_PROJECT[f] || "Bracket Kit" };
  d.status = "drafted";
  d.approved_by = null;
  d.approved_at = null;
  d.edits = [];
  log(d.id, "system", "drafted", null, null, `${d.geometry.source_file}: ${d.geometry.features.length} features, ${d.routing.operations.length} operations, ${d.inspection.characteristics.length} characteristics`, at);

  const st = SEED_STATE[f];
  if (st) {
    for (const op of d.routing.operations) {
      if (!op.confidence.ready) op.confidence = confirm(op.confidence);
    }
    for (const ch of d.inspection.characteristics) {
      if (!ch.confidence.ready) ch.confidence = confirm(ch.confidence);
    }
    d.routing.questions = [];
    d.inspection.confirmations = [];
    d.status = st.status;
    d.approved_by = st.by;
    d.approved_at = st.at;
    const sha = st.sha ?? "3f9c2b7e41d0a85c6e2f1b94d7a03c58e6b1f2a9d4c7e0b3a5f8d2c1e4b7a690";
    d.approval = { approved_by: st.by, approved_at: st.at, content_sha256: sha, accepted: [] };
    log(d.id, st.by, "approve", "status", "in_review", "approved", st.at, "Reviewed routing, tolerances, and checked drawing");
    if (st.status === "released") {
      const pnKey = d.part.part_number.replace(/\W/g, "").toLowerCase();
      releases.set(d.id, {
        backend: "mock",
        requested_by: st.by,
        at: st.at,
        carbon_item_id: `itm_${pnKey}_${d.part.revision.toLowerCase()}`,
        carbon_make_method_id: `mm_${pnKey}`,
        carbon_operation_ids: d.routing.operations.map((o) => `op_${pnKey}_${o.seq}`),
        carbon_inspection_plan_id: `ip_${pnKey}`,
        warnings: [],
        part_url: null,
      });
      log(d.id, "system", "released", "status", "approved", "released", st.at, "Released to mock ERP; read-back diff empty");
    }
  }
  drafts.set(d.id, d);
}

// ---------- synthetic parts and uploads (perf tests) ----------

const PARAMS = (() => { try { return new URLSearchParams(location.search); } catch { return new URLSearchParams(); } })();
const intParam = (v: unknown, max: number) => Math.max(0, Math.min(max, Math.floor(Number(v ?? 0)) || 0));
const SYNTH_N = intParam(PARAMS.get("mockParts") ?? import.meta.env.VITE_MOCK_PARTS, 20000);
const SYNTH_JOBS = intParam(PARAMS.get("mockJobs") ?? import.meta.env.VITE_MOCK_JOBS, 16);
const PREFIX: Record<string, string> = {
  robot_elbow_bracket: "BRACKET", sheet_enclosure: "ENCLOSURE", heatsink_block: "BLOCK", gearbox_housing: "HOUSING",
  quad_motor_mount: "MOUNT", welded_bracket: "FRAME", spindle_shaft: "SHAFT", pump_hub: "HUB",
};
const PROJECTS = ["Project A", "Project B", "Project C", "Project D", "Project E"];
const STAGES = ["queued", "analysing the model", "routing", "sectioning", "drawing the sheet", "making thumbnails"];
const JOBS_T0 = Date.now();

interface Synth { id: string; folder: string; part_number: string; description: string; status: DraftStatus; project: string; at: string }
const synth = new Map<string, Synth>();
{
  const t0 = Date.parse("2026-11-20T09:00:00Z");
  for (let i = 1; i <= SYNTH_N; i++) {
    const f = heroFolders[i % heroFolders.length];
    const pfx = PREFIX[f] ?? "PART";
    const s: Synth = { id: `s-${i}`, folder: f, part_number: `${pfx}-${String(i).padStart(4, "0")}`,
      description: `Synthetic ${pfx.toLowerCase()} ${i}`, status: "drafted",
      project: PROJECTS[i % PROJECTS.length], at: new Date(t0 - i * 7 * 60000).toISOString() };
    synth.set(s.id, s);
    updated.set(s.id, s.at);
  }
}

/** A synthetic part in full: a copy of its sample part under its own number. */
function materialize(s: Synth): Draft {
  const d = heroDraft(s.folder);
  if (!d) throw err(404, `not found: hero ${s.folder}`);
  d.id = s.id;
  d.part = { ...d.part, part_number: s.part_number, description: s.description, project: s.project };
  for (const x of [d.routing, d.inspection, d.drawing]) x.part_number = s.part_number;
  d.edits = [];
  d.status = s.status;
  d.approved_by = null;
  d.approved_at = null;
  folder.set(d.id, s.folder);
  drafts.set(d.id, d);
  log(d.id, "system", "drafted", null, null, `${d.geometry.source_file} (synthetic copy)`, s.at);
  return d;
}

/* End of seed. Below: list rows, filters and queries (they name every status). */

/** Each sample part's list row as first drafted (the synthetic rows copy it). */
const heroRows = new Map<string, DraftSummary>();
function heroRow(f: string): DraftSummary {
  let r = heroRows.get(f);
  if (!r) {
    const d = heroDraft(f);
    if (!d) throw err(404, `not found: hero ${f}`);
    d.id = draftId(d);
    d.status = "drafted"; d.edits = []; d.approved_by = null; d.approved_at = null;
    r = summarize(view(d) as unknown as Record<string, unknown>);
    heroRows.set(f, r);
  }
  return r;
}

function synthRow(s: Synth): DraftSummary {
  const open = s.status === "drafted" || s.status === "in_review";
  const b = heroRow(s.folder);
  return { ...b, id: s.id, part_number: s.part_number, description: s.description, status: s.status, project: s.project,
    updated_at: s.at, decisions: open ? b.decisions : 0, questions: open ? b.questions : 0, thumb: heroFiles[s.folder].thumb };
}

/** list rows, cached per draft until its audit moves */
const rowCache = new Map<string, { n: number; row: DraftSummary }>();
function rowOfDraft(d: Draft): DraftSummary {
  const n = audit.get(d.id)?.length ?? 0;
  const c = rowCache.get(d.id);
  if (c && c.n === n) return c.row;
  const row = summary(d);
  rowCache.set(d.id, { n, row });
  return row;
}

function allRows(): DraftSummary[] {
  const out: DraftSummary[] = [];
  for (const d of drafts.values()) out.push(rowOfDraft(d));
  for (const s of synth.values()) if (!drafts.has(s.id)) out.push(synthRow(s));
  return out;
}

const jobsVersion = () => (SYNTH_JOBS ? Math.floor((Date.now() - JOBS_T0) / 3000) : 0);
const version = () => storeVersion + jobsVersion();

function pendingRows(): DraftSummary[] {
  const step = Math.floor((Date.now() - JOBS_T0) / 3000);
  return Array.from({ length: SYNTH_JOBS }, (_, i) => pendingRow({
    id: `job-${i + 1}`, state: "running", filename: `UPLOAD-${String(i + 1).padStart(4, "0")}.step`,
    part_number: `UPLOAD-${String(i + 1).padStart(4, "0")}`, description: "Synthetic upload", project: null, make_buy: null,
    created_at: new Date(JOBS_T0 - i * 60000).toISOString(), stage: STAGES[(i + step) % STAGES.length], error: null,
  }));
}

const STATUS_OF: Record<string, (s: DraftStatus) => boolean> = {
  review: (s) => s === "drafted" || s === "in_review",
  approved: (s) => s === "approved" || s === "releasing",
  released: (s) => s === "released",
  failed: (s) => s === "failed",
};

function query(q: Omit<ListQuery, "limit" | "cursor" | "signal">, sourceRows?: DraftSummary[]): DraftSummary[] {
  const words = (q.q ?? "").toLowerCase().split(/\s+/).filter(Boolean);
  const st = q.status && q.status !== "all" ? STATUS_OF[q.status] : null;
  const rows = (sourceRows ?? allRows()).filter((r) => (!st || st(r.status)) && (!q.project || (r.project ?? "") === q.project)
    && (!q.make_buy || (r.make_buy ?? "make") === q.make_buy) && (!q.family || r.family === q.family)
    && (!q.drawing_failed || (r.drawing_checks_failed ?? 0) > 0 || ((r.drawing_checks_critical ?? 0) + (r.drawing_checks_major ?? 0)) > 0)
    && (!words.length || words.every((w) => [r.part_number, r.description, r.material ?? "", r.project ?? ""].some((x) => x.toLowerCase().includes(w)))));
  const byPart = (a: DraftSummary, b: DraftSummary) => a.part_number.localeCompare(b.part_number);
  const by: Record<string, (a: DraftSummary, b: DraftSummary) => number> = {
    updated: (a, b) => (b.updated_at ?? "").localeCompare(a.updated_at ?? "") || byPart(a, b),
    created: (a, b) => (b.updated_at ?? "").localeCompare(a.updated_at ?? "") || byPart(a, b),
    part: byPart,
    flags: (a, b) => (b.decisions ?? b.flags ?? -1) - (a.decisions ?? a.flags ?? -1) || byPart(a, b),
    project: (a, b) => (a.project ?? "").localeCompare(b.project ?? "") || byPart(a, b),
  };
  return rows.sort(by[q.sort ?? "updated"]);
}

function aborted(signal?: AbortSignal) {
  if (signal?.aborted) throw new DOMException("The request was aborted", "AbortError");
}

const RELEASE_STEPS = ["Part", "Make method", "Operations", "Inspection plan", "Activate", "Read-back"];

interface MockJob { draftId: string; started: number; by: string; finished?: boolean; settledResult?: ReleaseResult }
const jobs = new Map<string, MockJob>();
const STEP_MS = 620;

function err(status: number, msg: string, detail: unknown = null): Error {
  return new ApiError(status, `${status}: ${msg}`, detail);
}

function get(id: string): Draft {
  const s = drafts.has(id) ? null : synth.get(id);
  const d = drafts.get(id) ?? (s ? materialize(s) : undefined);
  if (!d) throw err(404, `not found: ${id}`);
  return d;
}

function need(role: "reviewer" | "approver", what: string) {
  const m = me();
  if (!m.roles.includes(role)) throw err(403, `${what} needs the ${role} role; ${m.user} has ${m.roles.join(", ") || "none"}`);
}

/** Same as Service._editable: approved drafts lose their approval on edit. */
function editable(d: Draft, actor: string) {
  if (d.status === "releasing") throw err(409, "draft is being released; wait for the release job to finish");
  if (d.status === "released") throw err(409, "draft is released; changes go into a new revision");
  if (d.status === "approved") {
    const why = "draft changed since it was approved";
    log(d.id, actor, "approval_revoked", "approved_by", d.approved_by, null, now(), why);
    voids.set(d.id, { approved_by: d.approved_by ?? null, approved_at: d.approved_at ?? null, reason: why, voided_at: now(), voided_by: actor });
    d.approved_by = null;
    d.approved_at = null;
    d.approval = null;
    withheld.delete(d.id);
  }
  d.status = "in_review";
}

function applyEdit(d: Draft, obj: Record<string, unknown>, path: string, ref: string,
  patch: Record<string, unknown>, actor: string) {
  const at = now();
  const reason = typeof patch.reason === "string" && reasonOk(patch.reason) ? patch.reason.trim() : null;
  const changes = Object.entries(patch).filter(([k]) => k !== "reason" && k !== "user" && k !== "accept");
  const diffs = changes.filter(([k, v]) => !eq(obj[k], v));
  const open = (d.edits as unknown as Merge[]).filter((e) => e.kind === "merge" && !e.resolved && e.ref === ref);
  if (!diffs.length && !open.length && !reason) {
    throw err(422, "confirming a line unchanged needs a reason (at least 3 characters): say what you checked");
  }
  for (const [k, v] of diffs) {
    if (["setup_min", "run_min_per_part", "machine_min_per_part", "plus", "minus"].includes(k) && (typeof v !== "number" || v < 0)) {
      throw err(422, `${k} must be a non-negative number`);
    }
  }
  for (const [k, v] of diffs) {
    const old = obj[k];
    obj[k] = v;
    log(d.id, actor, "edit", `${path}.${k}`, old, v, at, reason);
    d.edits.push({ at, by: actor, field: `${path}.${k}`, old, new: v, ...(reason ? { reason } : {}) });
  }
  // a merge is resolved by the fields sent (keep one value); a bare confirm keeps yours
  const sent = new Set(changes.map(([k]) => k));
  for (const m of open) {
    if (sent.size && !sent.has(m.field)) continue;
    const v = obj[m.field];
    const choice = eq(v, m.engineer) ? "engineer" : eq(v, m.redrafted) ? "redraft" : "other";
    m.resolved = { at, by: actor, value: v, choice };
    log(d.id, actor, "merge_resolved", `${path}.${m.field}`, { before: m.before, engineer: m.engineer, redrafted: m.redrafted }, v, at,
      reason ?? `kept the ${choice === "redraft" ? "re-drafted" : "reviewed"} value`);
  }
  const conf = obj.confidence as Confidence;
  if (open.some((m) => !m.resolved)) {
    obj.confidence = { ...conf, ready: false, reasons: [MERGE_REASON] };
  } else if (!conf.ready || conf.reasons[0] !== REVIEWED) {
    log(d.id, actor, "confirm", `${path}.confidence`, conf, confirm(conf), at, reason ?? (diffs.length ? "edited" : "kept the reviewed value"));
    obj.confidence = confirm(conf);
  }
}

const LINE_RE = /^(?:routing\.operations\[(\d+)\]|inspection\.characteristics\[([^\]]+)\])\.(\w+)$/;

/** Same idea as service.carry_review: a re-draft keeps what the engineer reviewed. */
function carry(d: Draft, red: { routing: Draft["routing"]; inspection: Draft["inspection"] }, actor: string, at: string) {
  const edited = new Map<string, Set<string>>();
  const before = new Map<string, unknown>();
  const add = (ref: string, f: string) => { const s = edited.get(ref) ?? new Set<string>(); s.add(f); edited.set(ref, s); };
  for (const e of d.edits as Record<string, unknown>[]) {
    if (e.kind === "merge") {
      const m = e as unknown as Merge;
      if (!m.resolved) { add(m.ref, m.field); before.set(`${m.ref}|${m.field}`, m.redrafted); }
      continue;
    }
    const x = LINE_RE.exec(String(e.field ?? ""));
    if (!x) continue;
    const ref = x[1] ? `op:${x[1]}` : `char:${x[2]}`;
    add(ref, x[3]);
    if (!before.has(`${ref}|${x[3]}`)) before.set(`${ref}|${x[3]}`, e.old);
  }
  const merges: Merge[] = [];
  let kept = 0, dropped = 0;
  const step = <T extends { confidence: Confidence }>(ref: string, ol: T | undefined, nl: T, fields: string[]) => {
    if (!ol || !reviewed(ol.confidence)) return;
    const o = ol as unknown as Record<string, unknown>, n = nl as unknown as Record<string, unknown>;
    const mine = edited.get(ref) ?? new Set<string>();
    const opened: Merge[] = [];
    let moved = false;
    for (const f of fields) {
      if (mine.has(f)) {
        const ev = o[f], rv = n[f], bv = before.has(`${ref}|${f}`) ? before.get(`${ref}|${f}`) : ev;
        n[f] = ev;
        if (!eq(rv, ev) && !eq(rv, bv)) {
          opened.push({ kind: "merge", id: "", ref, path: `${ref.startsWith("op:") ? `routing.operations[${ref.slice(3)}]` : `inspection.characteristics[${ref.slice(5)}]`}.${f}`,
            field: f, before: bv, engineer: ev, redrafted: rv, at, by: "system", resolved: null });
        }
      } else if (!eq(o[f], n[f])) moved = true;
    }
    if (opened.length) nl.confidence = { ...nl.confidence, ready: false, reasons: [MERGE_REASON] };
    else if (moved) dropped++;
    else { nl.confidence = ol.confidence; kept++; }
    merges.push(...opened);
  };
  for (const nl of red.routing.operations) step(`op:${nl.seq}`, d.routing.operations.find((o) => o.seq === nl.seq), nl, OP_FIELDS);
  for (const nl of red.inspection.characteristics) step(`char:${nl.id}`, d.inspection.characteristics.find((c) => c.id === nl.id), nl, CHAR_FIELDS);
  // open merges from an earlier re-draft are replaced by this one's
  d.edits = (d.edits as Record<string, unknown>[]).filter((e) => !(e.kind === "merge" && !(e as unknown as Merge).resolved));
  let n = (d.edits as Record<string, unknown>[]).filter((e) => e.kind === "merge").length;
  for (const m of merges) {
    m.id = `m${++n}`;
    d.edits.push(m as unknown as Record<string, unknown>);
    log(d.id, actor, "merge_needed", m.path ?? m.field, m.engineer, m.redrafted, at, MERGE_REASON);
  }
  return { kept, dropped, merges: merges.length };
}

/** Same as answers {datums} in service.py: "Datum A = F012 planar face" print notes, then the
 * re-draft. The sample data has no re-draft for datums: the ± locations confirmation and the
 * lines that waited on datums are settled by the named datums. */
function nameDatums(d: Draft, datums: Record<string, string>, user: string): Draft {
  const feats = new Map(d.geometry.features.map((f) => [f.id, f]));
  const named: Record<string, string> = {};
  for (const [letter, fid] of Object.entries(datums)) {
    const L = letter.trim().toUpperCase();
    if (!/^[A-HJ-NP-Z]$/.test(L)) throw err(422, `datum letter '${letter}': one capital letter (not I or O)`);
    const f = feats.get(String(fid).trim());
    if (!f) throw err(422, `datum ${L}: '${fid}' is not a feature of this part`);
    named[L] = `Datum ${L} = ${f.id} ${f.kind.replace(/_/g, " ")}`;
  }
  if (!Object.keys(named).length) throw err(422, "datums: send {letter: feature id}");
  editable(d, user);
  const at = now();
  const old = [...(d.part.notes ?? [])];
  const notes = [...old.filter((n) => !Object.keys(named).some((L) => new RegExp(`^\\s*datums?\\s+${L}\\s*=`, "i").test(n))),
    ...Object.keys(named).sort().map((L) => named[L])];
  d.part.notes = notes;
  log(d.id, user, "answer", "part.notes", old, notes, at);
  d.edits.push({ at, by: user, field: "part.notes", old, new: notes });
  const letters = Object.keys(named).sort().join(", ");
  d.inspection.confirmations = (d.inspection.confirmations ?? []).filter((c) => !/plus\/minus dimensions/i.test(c));
  for (const c of d.inspection.characteristics) {
    if (c.confidence.ready) continue;
    const rest = c.confidence.reasons.filter((r) => !/needs datums on the print/i.test(r));
    if (rest.length === c.confidence.reasons.length) continue;
    c.confidence = rest.length ? { ...c.confidence, reasons: rest } : { ...c.confidence, ready: true, reasons: [`placed on datums ${letters} named on the print`] };
  }
  log(d.id, user, "redraft", "routing,inspection,drawing", null, { datums: letters }, at);
  return d;
}

// ---------- review rules (src/mfgr/api/decisions.py) ----------

const rules: ReviewRule[] = [];
const RULE_LABEL: Record<ReviewRule["cause"], string> = {
  general_tolerance: "General tolerance block confirmations",
  no_history: "Time estimates with no shop history",
  estimate_gap: "Time estimate gaps up to {pct}%",
};
const fmtPct = (p: number) => String(Math.round(p * 1000) / 1000);

function reasonCause(text: string): [ReviewRule["cause"] | null, number | null] {
  if (/general toleranc/i.test(text)) return ["general_tolerance", null];
  if (/no similar past part at this work center|no history for this work center/i.test(text)) return ["no_history", null];
  const m = /disagree by (\d+(?:\.\d+)?)\s*%/i.exec(text);
  return m ? ["estimate_gap", Number(m[1])] : [null, null];
}

function ruleCovering(text: string): ReviewRule | null {
  const [cause, pct] = reasonCause(text);
  return rules.find((r) => r.cause === cause && (cause !== "estimate_gap" || (pct != null && r.max_gap_pct != null && pct <= r.max_gap_pct))) ?? null;
}

export const ruleNote = (r: ReviewRule) => `auto-confirmed by rule ${r.name} (set by ${r.created_by} ${r.created_at.slice(0, 10)})`;
const isOpen = (d: Draft) => d.status === "drafted" || d.status === "in_review";

/** Same as Decisions.apply: confirm what the rules cover on one open draft; the refs confirmed. */
function applyRules(d: Draft): string[] {
  if (!rules.length || !isOpen(d)) return [];
  const merged = new Set(pendingMerges(d).map((m) => m.ref));
  const pre = new Set((d.edits as Record<string, unknown>[]).filter((e) => e.kind === "confirmation").map((e) => e.text));
  const at = now(), done: string[] = [];
  const confirmCid = (text: string) => `cid:${hash32(text).toString(16).padStart(8, "0")}`;
  draftConfirmations(d).forEach((c, i) => {
    const r = pre.has(c) ? null : ruleCovering(c);
    if (r?.cause !== "general_tolerance") return;
    d.edits.push({ kind: "confirmation", id: confirmCid(c), index: i, text: c, by: "system", at, reason: ruleNote(r), rule: r.id });
    log(d.id, "system", "confirm", `confirmations[${i}]`, null, c, at, ruleNote(r));
    done.push(`confirm:${i}`);
  });
  const lines: [string, string, { confidence: Confidence }][] = [
    ...d.routing.operations.map((o): [string, string, { confidence: Confidence }] => [`op:${o.seq}`, `routing.operations[${o.seq}]`, o]),
    ...d.inspection.characteristics.map((c): [string, string, { confidence: Confidence }] => [`char:${c.id}`, `inspection.characteristics[${c.id}]`, c]),
  ];
  for (const [ref, path, ln] of lines) {
    if (ln.confidence.ready || merged.has(ref) || needsConfirm(d, ref)) continue;
    const covering = ln.confidence.reasons.map(ruleCovering);
    if (!covering.length || covering.some((r) => !r)) continue;
    const note = [...new Set(covering.map((r) => ruleNote(r!)))].join("; ");
    const conf = { ...ln.confidence, ready: true, reasons: [note] };
    log(d.id, "system", "confirm", `${path}.confidence`, ln.confidence, conf, at, note);
    ln.confidence = conf;
    done.push(ref);
  }
  if (done.length && d.status === "drafted") d.status = "in_review";
  return done;
}

function applyAll() {
  const out: { draft_id: string; refs: string[] }[] = [];
  for (const d of drafts.values()) { const refs = applyRules(d); if (refs.length) out.push({ draft_id: d.id, refs }); }
  return out;
}

/** Same as Decisions._confirm_one: one line confirmed as drafted with the shared reason. */
function confirmOne(id: string, ref: string, reason: string): { already?: boolean } {
  const d = get(id);
  if (!isOpen(d)) throw err(409, `draft is ${d.status}; only drafted or in-review drafts take a bulk confirm`);
  if (ref.startsWith("confirm:") || ref.startsWith("cid:")) {
    const allConfs = draftConfirmations(d);
    const i = ref.startsWith("confirm:")
      ? Number(ref.slice(8))
      : allConfs.findIndex((c) => `cid:${hash32(c).toString(16).padStart(8, "0")}` === ref);
    const text = Number.isInteger(i) && i >= 0 ? allConfs[i] : undefined;
    if (text === undefined) throw err(404, `confirmation ${ref}`);
    const cid = `cid:${hash32(text).toString(16).padStart(8, "0")}`;
    if ((d.edits as Record<string, unknown>[]).some((e) => e.kind === "confirmation" && (e.id === cid || e.text === text))) return { already: true };
    editable(d, who());
    const at = now();
    d.edits.push({ kind: "confirmation", id: cid, index: i, text, by: who(), at, reason });
    log(d.id, who(), "confirm", `confirmations[${i}]`, null, text, at, reason);
    return {};
  }
  if (ref === "drawing" || ref.startsWith("question:")) throw err(409, "questions and the drawing are never confirmed in bulk");
  if (pendingMerges(d).some((m) => m.ref === ref)) throw err(409, "this line has an open re-draft merge: keep a value on the line itself");
  if (needsConfirm(d, ref)) throw err(409, "critical and print lines are confirmed one at a time, with their own reason");
  const line = ref.startsWith("op:") ? d.routing.operations.find((o) => `op:${o.seq}` === ref)
    : d.inspection.characteristics.find((c) => `char:${c.id}` === ref);
  if (!line) throw err(404, ref);
  if (line.confidence.ready) return { already: true };
  editable(d, who());
  const path = ref.startsWith("op:") ? `routing.operations[${ref.slice(3)}]` : `inspection.characteristics[${ref.slice(5)}]`;
  applyEdit(d, line as unknown as Record<string, unknown>, path, ref, { reason }, who());
  return {};
}

// ---------- shop changes (src/mfgr/api/shop.py affected / redraft) ----------

const BUY_RE = /purchasing: choose the supplier for (.+?) and confirm/i;

function outsideFixes(d: Draft, shop: ShopConfig) {
  const out: { op: Draft["routing"]["operations"][number]; finish: ShopConfig["finishes"][number] }[] = [];
  for (const o of d.routing.operations) {
    if (o.confidence.ready || !o.confidence.reasons.some((r) => BUY_RE.test(r))) continue;
    const f = shop.finishes.find((x) => x.work_center_id === o.work_center_id);
    if (f && f.supplier && f.lead_days != null) out.push({ op: o, finish: f });
  }
  return out;
}

/** Open drafts whose outside-processing flags the shop now answers (supplier and lead time set). */
export function mockAffected(shop: ShopConfig, project?: string): Affected[] {
  const proj = (project ?? "").trim();
  return [...drafts.values()].filter((d) => isOpen(d) && (!proj || (d.part.project ?? "").trim() === proj)).flatMap((d) => {
    const hits = outsideFixes(d, shop);
    return hits.length ? [{ draft_id: d.id, part_number: d.part.part_number, revision: d.part.revision, project: d.part.project ?? null, status: d.status,
      fixes: [...new Set(hits.map((h) => `Set supplier, lead time and cost for ${h.finish.name}`))] }] : [];
  });
}

function emptyMockBucket(name: string): ProjectDashboard {
  return {
    name, readiness_pct: 0, updated_at: null,
    parts: { total: 0, drafted: 0, in_review: 0, review: 0, approved: 0, releasing: 0, released: 0, failed: 0, pending: 0, decisions: 0, questions: 0 },
    drawings: { total: 0, accepted: 0, attached: 0, not_required: 0, checking: 0, pending: 0, critical: 0, major: 0 },
    assemblies: { total: 0, drafted: 0, in_review: 0, approved: 0, released: 0, ops: 0, parts: 0, checks_total: 0, checks_passed: 0, checks_waived: 0, checks_failed: 0, checks_blocking: 0, open_questions: 0, items: [] },
    releases: { total: 0, released: 0, refused: 0, failed: 0, in_progress: 0 },
    shop: { work_centers: [], materials: [], finishes: [], families: [], work_center_counts: {}, material_counts: {}, finish_counts: {} },
  };
}

export function mockShopUsage(project?: string): ShopUsage {
  const projFilter = (project ?? "").trim() || null;
  const wc: Record<string, { count: number; parts: number; assemblies: number; projects: Set<string>; pc: number }> = {};
  const mat: Record<string, { count: number; parts: number; assemblies: number; projects: Set<string>; pc: number }> = {};
  const fin: Record<string, { count: number; parts: number; assemblies: number; projects: Set<string>; pc: number }> = {};
  const fam: Record<string, { count: number; parts: number; assemblies: number; projects: Set<string>; pc: number }> = {};
  const allProjects = new Set<string>();
  const add = (tbl: typeof wc, key: string | null | undefined, p: string) => {
    const k = (key ?? "").trim();
    if (!k) return;
    if (projFilter && p !== projFilter) return;
    const e = tbl[k] ?? (tbl[k] = { count: 0, parts: 0, assemblies: 0, projects: new Set(), pc: 0 });
    e.count++; e.parts++;
    if (p) e.projects.add(p);
    if (!projFilter || p === projFilter) e.pc++;
  };
  for (const d of drafts.values()) {
    const p = (d.part.project ?? "").trim();
    if (p) allProjects.add(p);
    const seenWc = new Set<string>();
    for (const op of d.routing.operations) if (op.work_center_id && !seenWc.has(op.work_center_id)) { seenWc.add(op.work_center_id); add(wc, op.work_center_id, p); }
    add(mat, d.part.material, p);
    add(fin, d.part.finish, p);
    add(fam, d.routing.family ?? "machined", p);
  }
  const ser = (tbl: typeof wc) => Object.fromEntries(
    Object.entries(tbl)
      .map(([k, v]) => [k, { count: v.count, parts: v.parts, assemblies: v.assemblies, projects: [...v.projects].sort(), ...(projFilter ? { project_count: v.pc } : {}) }]),
  );
  return { project: projFilter, projects: [...allProjects].sort(), work_centers: ser(wc), materials: ser(mat), finishes: ser(fin), families: ser(fam) };
}

/** The re-draft with the current shop: outside operations take the shop's supplier and lead time. */
export function mockShopRedraft(id: string, shop: ShopConfig): { flags_before: number; flags_after: number; cleared: string[] } {
  const d = get(id);
  if (!isOpen(d)) throw err(409, `only a drafted or in-review draft is re-drafted for a shop change (this one is ${d.status})`);
  const count = () => d.routing.operations.filter((o) => !o.confidence.ready).length + d.inspection.characteristics.filter((c) => !c.confidence.ready).length;
  const before = count();
  const cleared: string[] = [];
  const at = now();
  for (const { op, finish } of outsideFixes(d, shop)) {
    const rest = op.confidence.reasons.filter((r) => !BUY_RE.test(r));
    const note = `outside terms from the shop: ${finish.supplier}, ${finish.lead_days} days lead time`;
    op.confidence = rest.length ? { ...op.confidence, reasons: rest } : { ...op.confidence, ready: true, reasons: [note] };
    cleared.push(`op:${op.seq}`);
  }
  log(d.id, who(), "redraft", "routing,inspection,drawing", null, { shop: "finishes", cleared }, at, "shop change");
  applyRules(d);
  return { flags_before: before, flags_after: count(), cleared };
}

function summary(d: Draft) {
  const s = summarize(view(d) as unknown as Record<string, unknown>);
  s.updated_at = updated.get(d.id) ?? s.updated_at;
  const f = folder.get(d.id);
  s.thumb = f ? heroFiles[f].thumb : null;
  return s;
}

export const mockApi: Api = {
  async listDrafts() {
    await wait(420);
    return [...pendingRows(), ...query({ sort: "updated" })];
  },

  async listPage(q) {
    await wait(q.cursor ? 60 : 80);
    aborted(q.signal);
    const all = allRows();
    const rows = query(q, all);
    const off = q.cursor ? Number(q.cursor.replace(/^o:/, "")) || 0 : 0;
    const end = off + Math.max(1, q.limit);
    const showPending = !q.cursor && (!q.status || q.status === "all" || q.status === "review");
    const pending = showPending ? pendingRows() : [];
    return {
      rows: rows.slice(off, end), pending, next_cursor: end < rows.length ? `o:${end}` : null, total: rows.length,
      projects: [...new Set(all.map((r) => r.project).filter((x): x is string => !!x))].sort(),
      version: version(), pending_total: showPending ? pending.length : null,
    };
  },

  async summary(project, signal) {
    await wait(60);
    aborted(signal);
    const all = allRows();
    const rows = project ? all.filter((r) => (r.project ?? "") === project) : all;
    const by: Record<string, number> = {};
    for (const r of rows) by[r.status] = (by[r.status] ?? 0) + 1;
    const open = rows.filter((r) => r.status === "drafted" || r.status === "in_review");
    const s: DraftsSummary = {
      total: rows.length, by_status: by, review: open.length, approved: by.approved ?? 0, releasing: by.releasing ?? 0,
      released: by.released ?? 0, failed: by.failed ?? 0, decisions: open.reduce((a, r) => a + (r.decisions ?? r.flags ?? 0), 0),
      exact: open.every((r) => r.decisions != null), gate_pending: rows.filter((r) => r.gate_pending).length,
      projects: [...new Set(all.map((r) => r.project).filter((x): x is string => !!x))].sort(), pending: SYNTH_JOBS, version: version(),
    };
    return s;
  },

  async projects(opts) {
    await wait(50);
    aborted(opts?.signal);
    const totals = emptyMockBucket("");
    const map = new Map<string, ProjectDashboard>();
    const getB = (name: string) => {
      let b = map.get(name);
      if (!b) { b = emptyMockBucket(name); map.set(name, b); }
      return b;
    };
    const bump = (b: ProjectDashboard, ts: string | null) => {
      if (ts && (!b.updated_at || ts > b.updated_at)) b.updated_at = ts;
    };
    for (const r of allRows()) {
      const p = (r.project ?? "").trim();
      const targets = p ? [totals, getB(p)] : [totals];
      const full = drafts.get(r.id);
      const gate = full ? drawingGate(full) : null;
      const accepted = gate ? (!!gate.attached || (!gate.checks_failed.length && gate.checker.ok === true))
        : (r.drawing_checks_failed ?? 0) === 0;
      const wcs = full ? [...new Set(full.routing.operations.map((o) => o.work_center_id).filter(Boolean))] : [];
      for (const b of targets) {
        bump(b, r.updated_at);
        b.parts.total++;
        if (r.status === "drafted") { b.parts.drafted++; b.parts.review++; }
        else if (r.status === "in_review") { b.parts.in_review++; b.parts.review++; }
        else if (r.status === "approved" || r.status === "releasing") b.parts.approved++;
        else if (r.status === "released") b.parts.released++;
        else if (r.status === "failed") b.parts.failed++;
        if (r.status === "drafted" || r.status === "in_review") {
          b.parts.decisions += r.decisions ?? r.flags ?? 0;
          b.parts.questions += r.questions ?? 0;
        }
        b.drawings.total++;
        if (accepted) b.drawings.accepted++;
        else b.drawings.checking++;
        b.drawings.critical += r.drawing_checks_critical ?? 0;
        b.drawings.major += r.drawing_checks_major ?? 0;
        for (const w of wcs) b.shop.work_center_counts[w] = (b.shop.work_center_counts[w] ?? 0) + 1;
        if (r.material) b.shop.material_counts[r.material] = (b.shop.material_counts[r.material] ?? 0) + 1;
        if (full?.part.finish) b.shop.finish_counts[full.part.finish] = (b.shop.finish_counts[full.part.finish] ?? 0) + 1;
        if (r.family && !b.shop.families.includes(r.family)) b.shop.families.push(r.family);
      }
    }
    // Include mock assembly in its project
    try {
      const { asmMock } = await import("./asmMock");
      const asms = await asmMock.list();
      for (const a of asms) {
        const p = (a.project ?? "").trim();
        const targets = p ? [totals, getB(p)] : [totals];
        for (const b of targets) {
          bump(b, a.updated_at);
          b.assemblies.total++;
          if (a.status === "drafted") b.assemblies.drafted++;
          else if (a.status === "in_review") b.assemblies.in_review++;
          else if (a.status === "approved") b.assemblies.approved++;
          else if (a.status === "released") b.assemblies.released++;
          b.assemblies.ops += a.ops;
          b.assemblies.parts += a.parts;
          b.assemblies.open_questions += a.open_questions;
          b.assemblies.checks_total += a.checks_total ?? 0;
          b.assemblies.checks_passed += a.checks_passed ?? 0;
          b.assemblies.checks_waived += a.checks_waived ?? 0;
          b.assemblies.checks_blocking += a.checks_failed;
          b.assemblies.checks_failed += Math.max(0, (a.checks_total ?? 0) - (a.checks_passed ?? 0) - (a.checks_waived ?? 0));
          b.assemblies.items.push({
            id: a.id, root: a.root, revision: a.revision, description: a.description, project: a.project,
            status: a.status, ops: a.ops, parts: a.parts, open_questions: a.open_questions,
            checks_total: a.checks_total ?? 0, checks_passed: a.checks_passed ?? 0,
            checks_waived: a.checks_waived ?? 0, checks_failed: a.checks_failed,
            updated_at: a.updated_at, checks: a.checks ?? [],
          });
        }
      }
    } catch { /* assembly mock optional */ }
    // Include mock ERP release counts per project
    try {
      const relRes = await mockOps.listReleases();
      for (const rel of relRes.releases) {
        const p = (rel.project ?? "").trim();
        const targets = p ? [totals, getB(p)] : [totals];
        for (const b of targets) {
          bump(b, rel.requested_at);
          b.releases.total++;
          if (rel.result === "released") b.releases.released++;
          else if (rel.result === "refused") b.releases.refused++;
          else if (rel.result === "failed") b.releases.failed++;
          else if (rel.result === "in_progress") b.releases.in_progress++;
        }
      }
    } catch { /* ops mock optional */ }
    for (const b of [totals, ...map.values()]) {
      b.shop.work_centers = Object.keys(b.shop.work_center_counts).sort();
      b.shop.materials = Object.keys(b.shop.material_counts).sort();
      b.shop.finishes = Object.keys(b.shop.finish_counts).sort();
      b.shop.families.sort();
      const partsScore = b.parts.total > 0 ? [
        (100 * (b.parts.approved + b.parts.released)) / b.parts.total,
        (100 * b.drawings.accepted) / b.parts.total,
      ] : [];
      const asmScore = b.assemblies.checks_total > 0
        ? [(100 * (b.assemblies.checks_passed + b.assemblies.checks_waived)) / b.assemblies.checks_total]
        : b.assemblies.total > 0 ? [b.assemblies.checks_blocking === 0 ? 100 : 0] : [];
      const allScores = [...partsScore, ...asmScore];
      b.readiness_pct = allScores.length ? Math.round((allScores.reduce((x, y) => x + y, 0) / allScores.length) * 10) / 10 : 0;
    }
    const list = sortProjects(filterProjects([...map.values()], opts?.q ?? ""), opts?.sort ?? "name");
    const sel = opts?.project?.trim() ? (map.get(opts.project.trim()) ?? null) : null;
    return { projects: list, totals, unassigned: { parts: 0, assemblies: 0, releases: 0 }, selected: sel, count: list.length };
  },

  async queue(signal) {
    await wait(30);
    aborted(signal);
    return { runner: true, queue: { queued: 0, running: SYNTH_JOBS, done: 0, failed: 0 },
      workers: SYNTH_JOBS ? { busy: SYNTH_JOBS } : null, version: version() };
  },

  async getAsset(url: string, kind: "binary" | "text", signal?: AbortSignal) {
    const r = await fetch(url, { signal });
    if (!r.ok) throw err(r.status, url);
    return (kind === "binary" ? r.arrayBuffer() : r.text()) as never;
  },

  async getDraft(id) {
    await wait(120);
    if (/^job-\d+$/.test(id) && Number(id.slice(4)) <= SYNTH_JOBS) throw new DraftPending("running", null);
    return view(get(id));
  },

  async me() {
    await wait(40);
    return me();
  },

  async health(): Promise<HealthInfo> {
    await wait(30);
    return {
      ok: true,
      auth_mode: me().mode,
      erp_label: "ERP",
      independent_approval: INDEPENDENT,
      carbon: { backend: "mock", label: "ERP", is_mock: true },
    };
  },

  async compare(params): Promise<CompareResult> {
    await wait(80);
    const rows = allRows();
    const baseLabel = params.base_project || params.base_rev || "Rev A";
    const targetLabel = params.target_project || params.target_rev || "Rev B";
    const first = rows[0];
    const second = rows[1];
    return {
      base_label: baseLabel,
      target_label: targetLabel,
      summary: { added: 1, removed: 0, changed: first ? 1 : 0, unchanged: Math.max(0, rows.length - 1), mass_delta_kg: 0.045, cost_delta: 12.5 },
      parts: [
        ...(first ? [{
          part_number: first.part_number, change: "changed" as const,
          base_revision: first.revision || "A", target_revision: `${first.revision || "A"}.1`,
          base_family: first.family ?? "machined", target_family: first.family ?? "machined",
          base_mass_kg: 0.42, target_mass_kg: 0.445, mass_delta_kg: 0.025,
          base_cost: 48.0, target_cost: 52.5, cost_delta: 4.5,
          base_drawing_ok: false, target_drawing_ok: true,
          fields_changed: ["revision", "mass_kg", "drawing"],
        }] : []),
        {
          part_number: second ? `${second.part_number}-BRK` : "SYN-BRK-201", change: "added" as const,
          base_revision: null, target_revision: "A",
          base_family: null, target_family: "routed_panel",
          base_mass_kg: null, target_mass_kg: 0.02, mass_delta_kg: 0.02,
          base_cost: null, target_cost: 8.0, cost_delta: 8.0,
          base_drawing_ok: null, target_drawing_ok: true,
          fields_changed: ["added"],
        },
      ],
      assembly: {
        root: "EX-CART-100",
        base_mass_kg: 12.4, target_mass_kg: 12.445, mass_delta_kg: 0.045,
        base_cg_mm: [240, 0, 85], target_cg_mm: [241.2, 0, 85.4],
        gates_changed: [{ gate: "ASM-09", base: "blocked", target: "passed" }],
        clash_delta: -2, path_delta: -1, dfa_delta: -3,
      },
    };
  },

  exportUrl() { return null; },
  sourceFileUrl() { return null; },
  projectPackageUrl() { return null; },

  async uploadPart(f) {
    await wait(900);
    need("reviewer", "upload");
    const src = "quad_motor_mount";
    const d = heroDraft(src);
    if (!d) throw err(500, `missing hero template ${src}`);
    d.id = Math.random().toString(16).slice(2, 14);
    folder.set(d.id, src);
    const fname = f.file?.name ?? `${f.part_number || "item"}.meta`;
    d.part = {
      ...d.part, part_number: f.part_number, revision: f.revision || "A", description: f.description,
      material: f.material || null, quantity: f.quantity ? Number(f.quantity) : null,
      step_path: f.file ? `uploads/${fname}` : "",
      finish: f.finish || null,
      make_buy: f.make_buy ?? "make",
      process_family: f.process_family || null,
      project: f.project || null,
      supplier: f.supplier || null,
      mpn: f.mpn || null,
      mass_kg: f.mass_kg ? Number(f.mass_kg) : null,
      shell_thickness_mm: f.shell_thickness_mm ? Number(f.shell_thickness_mm) : null,
      spec: f.spec || null,
      facility: f.facility || null,
      unit_cost: f.unit_cost ? Number(f.unit_cost) : null,
      currency: f.currency || null,
      ply_schedule: f.ply_schedule || null,
      cure_cycle: f.cure_cycle || null,
      cut_dxf_path: f.cut_dxf ? f.cut_dxf.name : null,
      serialized: !!f.serialized,
      requirements: (f.requirements ?? []).map((r) => ({ ...r, source: "engineer" as const })), notes: f.notes ?? [],
    };
    d.geometry.source_file = fname;
    for (const x of [d.routing, d.inspection, d.drawing]) { x.part_number = f.part_number; x.revision = d.part.revision; }
    if (d.part.quantity != null) d.routing.questions = d.routing.questions.filter((q) => questionField(q) !== "quantity");
    if (!d.part.material) d.routing.questions.unshift("Material not given: choose one of AL6061-T6, AL7075-T6, SS304, CS1018, AS4140, A36, POM.");
    d.status = "drafted";
    d.edits = [];
    drafts.set(d.id, d);
    log(d.id, who(), "drafted", null, null, fname);
    applyRules(d);
    return { id: d.id };
  },

  async patchOperation(id, seq, patch) {
    await wait(120);
    need("reviewer", "editing");
    const d = get(id);
    const op = d.routing.operations.find((o) => o.seq === seq);
    if (!op) throw err(404, `not found: operation ${seq}`);
    editable(d, who());
    applyEdit(d, op as unknown as Record<string, unknown>, `routing.operations[${seq}]`, `op:${seq}`, patch, who());
    return view(d);
  },

  async patchCharacteristic(id, charId, patch) {
    await wait(120);
    need("reviewer", "editing");
    const d = get(id);
    const c = d.inspection.characteristics.find((x) => x.id === charId);
    if (!c) throw err(404, `not found: characteristic ${charId}`);
    editable(d, who());
    applyEdit(d, c as unknown as Record<string, unknown>, `inspection.characteristics[${charId}]`, `char:${charId}`, patch, who());
    return view(d);
  },

  async confirmConfirmation(id, index, reason) {
    await wait(120);
    need("reviewer", "confirming");
    const d = get(id);
    const text = draftConfirmations(d)[index];
    if (text === undefined) throw err(404, `not found: confirmation ${index}`);
    if (!reasonOk(reason)) throw err(422, "a confirmation needs a reason (at least 3 characters)");
    editable(d, who());
    const at = now();
    d.edits.push({ kind: "confirmation", text, by: who(), at, reason: reason.trim() });
    log(d.id, who(), "confirm", `confirmations[${index}]`, null, "confirmed", at, reason.trim());
    return view(d);
  },

  async withdraw(id, reason) {
    await wait(120);
    need("reviewer", "withdrawing a draft");
    const d = get(id);
    if (d.status === "released" || d.status === "releasing") throw err(409, "a released draft is never withdrawn; change it in a new revision");
    if ((reason ?? "").trim().length < 10) throw err(422, "withdrawing a draft needs a reason (at least 10 characters)");
    const at = now();
    log(d.id, who(), "withdraw", "status", d.status, "withdrawn", at, reason.trim());
    d.status = "withdrawn";
    d.approved_by = null; d.approved_at = null; d.approval = null;
    revokeOwnDrawing(d.id);
    return view(d);
  },

  async answerQuestion(id, index, reason) {
    await wait(120);
    need("reviewer", "answering a question");
    const d = get(id);
    const text = d.routing.questions[index];
    if (text === undefined) throw err(404, `not found: question ${index}`);
    if (!reasonedQuestion(text)) throw err(422, "this question is answered by a part field, not by a reason");
    if ((reason ?? "").trim().length < 10) throw err(422, "answering a question needs a reason the reviewer can read (at least 10 characters)");
    editable(d, who());
    const at = now();
    d.edits.push({ kind: "question_answer", index, text, by: who(), at, reason: reason.trim() });
    log(d.id, who(), "question_answered", `routing.questions[${index}]`, text, null, at, reason.trim());
    return view(d);
  },

  async attachDrawing(id, file) {
    await wait(260);
    need("reviewer", "attaching a drawing");
    const d = get(id);
    if (file && !/\.pdf$/i.test(file.name) && file.type !== "application/pdf") throw err(422, "attach a PDF file");
    editable(d, who());
    const at = now();
    const old = d.part.drawing_pdf ?? null;
    revokeOwnDrawing(id);
    if (file) {
      if (ownDrawings.size >= MAX_OWN_DRAWINGS) {
        const oldest = ownDrawings.keys().next().value;
        if (oldest !== undefined) revokeOwnDrawing(oldest);
      }
      ownDrawings.set(id, URL.createObjectURL(file));
    }
    d.part.drawing_pdf = file ? file.name : null;
    log(d.id, who(), file ? "drawing_attached" : "drawing_detached", "part.drawing_pdf", old, file?.name ?? null, at,
      file ? `the shop's own drawing ${file.name} is released in place of the generated sheet` : "the generated drawing is used again");
    d.edits.push({ at, by: who(), field: "part.drawing_pdf", old, new: file?.name ?? null });
    return view(d);
  },

  attachedDrawingUrl(id) {
    return ownDrawings.get(id) ?? null;
  },

  async bulkConfirm(items, reason) {
    await wait(260);
    need("reviewer", "a bulk confirm");
    if (!reasonOk(reason)) throw err(422, "a bulk confirm needs one reason (at least 3 characters), recorded on every line");
    if (!items.length) throw err(422, "send {items: [{draft_id, ref}], reason}");
    const results = items.map((it) => {
      try { return { draft_id: it.draft_id, ref: it.ref, ok: true, ...confirmOne(it.draft_id, it.ref, reason.trim()) }; }
      catch (e) { return { draft_id: it.draft_id, ref: it.ref, ok: false, error: e instanceof Error ? e.message.replace(/^\d+: /, "") : String(e) }; }
    });
    return { results, confirmed: results.filter((r) => r.ok).length };
  },

  async reviewRules() {
    await wait(80);
    return clone(rules);
  },

  async addReviewRule(cause, maxGapPct, reason) {
    await wait(220);
    need("approver", "a review rule");
    if (!(cause in RULE_LABEL)) throw err(422, "a review rule covers general tolerance, no history or estimate gaps; failed checks, missing print data, the drawing gate and approval are never covered");
    let pct: number | null = null;
    if (cause === "estimate_gap") {
      pct = Number(maxGapPct);
      if (maxGapPct == null || Number.isNaN(pct)) throw err(422, "an estimate-gap rule needs max_gap_pct, a number of percent");
      if (!(pct > 0 && pct <= 100)) throw err(422, "max_gap_pct is a percent between 0 and 100");
    }
    if (rules.some((r) => r.cause === cause && (r.max_gap_pct ?? null) === pct)) throw err(409, "the shop already has this rule");
    const rule: ReviewRule = { id: `rr_${Math.random().toString(16).slice(2, 10)}`, name: RULE_LABEL[cause].replace("{pct}", fmtPct(pct ?? 0)),
      cause, max_gap_pct: pct, created_by: who(), created_at: now(), reason: reasonOk(reason) ? reason!.trim() : null };
    rules.push(rule);
    return { rule: clone(rule), applied: applyAll() };
  },

  async deleteReviewRule(id) {
    await wait(160);
    need("approver", "a review rule");
    const i = rules.findIndex((r) => r.id === id);
    if (i < 0) throw err(404, `not found: review rule ${id}`);
    rules.splice(i, 1);
  },

  async answer(id, answers) {
    await wait(300);
    need("reviewer", "answering");
    const d = get(id);
    if ("quantity" in answers) {
      const q = answers.quantity;
      if (typeof q !== "number" || !Number.isInteger(q) || q < 1) throw err(422, "quantity must be a positive integer");
    }
    const user = who();
    editable(d, user);
    if (answers.datums) return view(nameDatums(d, answers.datums, user));
    const at = now();
    for (const [k, v] of Object.entries(answers)) {
      if (isPrintSpecField(k)) {
        const ps = { ...(d.part.print_spec ?? {}) } as Record<string, unknown>;
        const targetKey = k === "design_load_n" ? "load_n" : k;
        if (ps[targetKey] === v && ps[k] === v) continue;
        log(d.id, user, "answer", `part.print_spec.${k}`, ps[targetKey] ?? null, v, at);
        d.edits.push({ at, by: user, field: `part.print_spec.${k}`, old: ps[targetKey] ?? null, new: v });
        ps[targetKey] = v;
        if (k === "design_load_n") ps.design_load_n = v;
        d.part.print_spec = ps;
        d.routing.questions = d.routing.questions.filter((q) => questionField(q) !== k);
        continue;
      }
      const part = d.part as unknown as Record<string, unknown>;
      if (part[k] === v) continue;
      log(d.id, user, "answer", `part.${k}`, part[k], v, at);
      d.edits.push({ at, by: user, field: `part.${k}`, old: part[k], new: v });
      part[k] = v;
      d.routing.questions = d.routing.questions.filter((q) => {
        if (questionField(q) !== k) return true;
        const p = manualOpQuestion(q);
        // the finish still names a process with no operation: the question stays open
        if (p !== null && k === "finish" && String(v ?? "").toLowerCase().includes(p.toLowerCase())) return true;
        if (p !== null) {
          log(d.id, user, "question_closed", "routing.questions", q, null, at,
            hasOperationFor(d, p) ? "the routing has an operation for it" : "the finish no longer asks for it; no operation was added");
        }
        return false;
      });
    }
    const qty = answers.quantity;
    let result: Record<string, unknown> = { questions: d.routing.questions };
    if (typeof qty === "number") {
      const red = await heroRedraft(folder.get(d.id) ?? "", qty);
      if (red) {
        // the pipeline's own re-draft at this lot size, with the engineer's review carried over
        const c = carry(d, red, user, at);
        red.routing.questions = red.routing.questions.filter((q) => d.routing.questions.includes(q));
        d.routing = red.routing;
        d.inspection = red.inspection;
        result = { ...result, kept_lines: c.kept, confirmation_dropped: c.dropped, merges: c.merges };
      } else {
        const note = "Sample data: no re-draft at this lot size; times unchanged.";
        for (const x of [...d.routing.operations, ...d.inspection.characteristics]) {
          if (x.confidence.ready) continue;
          x.confidence = { ...x.confidence, reasons: [...x.confidence.reasons.filter((r) => !/lot quantity/i.test(r)), note] };
        }
      }
    }
    log(d.id, user, "redraft", "routing,inspection,drawing", null, result, at);
    return view(d);
  },

  async approve(id, accept, reason, withoutDrawing, waiverReason) {
    await wait(250);
    need("approver", "approval");
    if (AUTH !== "proxy") guardApproverName();
    const d = get(id);
    const user = who();
    if (d.status !== "drafted" && d.status !== "in_review") throw err(409, `cannot approve a draft that is ${d.status}`);
    if (INDEPENDENT && authors(id).includes(user)) {
      const msg = `independent approval is required: ${user} edited or confirmed items in this revision; another approver must approve it`;
      log(d.id, user, "approval_refused", "status", null, null, now(), "independent approval: approver authored edits in this revision");
      throw err(409, msg, { message: msg, independent_approval: true });
    }
    const gate = drawingGate(d);
    const block = drawingBlock(gate);
    const unmet = !gate.attached && (!!block || gate.checker.ok !== true || ((gate.checker.critical ?? 0) + (gate.checker.major ?? 0)) > 0);
    if (unmet && !withoutDrawing) {
      const why = block ? `its own checks failed: ${gate.checks_failed.map((k) => k.replace(/_/g, " ")).join(", ")}`
        : "it has not passed the checker gate (0 critical, 0 major, at most 2 minor)";
      const msg = `the generated drawing is not ready (${why}); release without drawing (STEP and inspection plan) or attach the shop's own drawing PDF`;
      throw err(409, msg, { message: msg, drawing_gate: gate, needs_without_drawing: true });
    }
    if (unmet && withoutDrawing && !waiverReasonOk(waiverReason)) {
      throw err(422, "releasing without a passing drawing requires a rationale of at least 20 characters");
    }
    const missingOps = missingOperations({ ...d, missing_operations: undefined });
    if (missingOps.length) {
      const msg = `the routing has no operation for ${missingOps.map((p) => `'${p}'`).join(", ")}: add the operation or correct the finish before approval`;
      throw err(409, msg, { message: msg, missing_operations: missingOps });
    }
    const items = new Map<string, AcceptItem>();
    for (const a of accept as (AcceptItem | string)[]) {
      const it = typeof a === "string" ? { ref: a } : a;
      items.set(it.ref, it);
    }
    const merged = new Set(pendingMerges(d).map((m) => m.ref));
    const refs = [...acceptableRefs(d), ...merged];
    const unknown = [...items.keys()].filter((r) => !refs.includes(r));
    if (unknown.length) throw err(422, `accepted refs are not flagged lines: ${unknown.join(", ")}`);
    if (openQuestions(d).length) throw err(409, "draft has open questions; answer them first");
    const open = refs.filter((r) => !items.has(r) || merged.has(r));
    if (open.length) throw err(409, `draft has flagged lines; edit them or accept them explicitly (${open.join(", ")})`);
    const shared = reasonOk(reason) ? reason!.trim() : null;
    const missing: string[] = [], unconfirmed: string[] = [];
    const accepted: { ref: string; reason: string; confirmed: boolean }[] = [];
    for (const ref of refs) {
      const it = items.get(ref)!;
      const own = reasonOk(it.reason) ? it.reason!.trim() : null;
      if (needsConfirm(d, ref)) {
        if (!it.confirm || !own) unconfirmed.push(ref);
        else accepted.push({ ref, reason: own, confirmed: true });
      } else if (own ?? shared) accepted.push({ ref, reason: (own ?? shared)!, confirmed: !!it.confirm });
      else missing.push(ref);
    }
    if (missing.length || unconfirmed.length) {
      const parts = [
        missing.length ? `${missing.length} accepted line(s) need a reason` : "",
        unconfirmed.length ? `${unconfirmed.length} critical or print line(s) need their own confirmation and reason` : "",
      ].filter(Boolean).join("; ");
      throw err(422, parts, { message: parts, missing_reason: missing, needs_confirmation: unconfirmed });
    }
    const at = now();
    for (const a of accepted) log(d.id, user, "accept", a.ref, null, a.confirmed ? "confirmed as drafted" : "accepted as drafted", at, a.reason);
    const contentSha256 = canonicalSha256({
      part: d.part,
      routing: d.routing,
      inspection: d.inspection,
      drawing: d.drawing,
      accepted,
    });
    d.status = "approved";
    d.approved_by = user;
    d.approved_at = at;
    d.approval = { approved_by: user, approved_at: at, content_sha256: contentSha256, accepted };
    log(d.id, user, "approve", "status", "in_review", "approved", at, shared);
    log(d.id, user, "sign", "content_sha256", null, d.approval.content_sha256, at);
    withheld.set(d.id, unmet);
    voids.delete(d.id);
    if (unmet) log(d.id, user, "release_without_drawing", "drawing", null, "withheld", at,
      waiverReason?.trim() || "the drawing has not passed the checker gate; the release carries the STEP only");
    return view(d);
  },

  async release(id) {
    await wait(150);
    need("approver", "release");
    const d = get(id);
    if (d.status !== "approved") throw err(409, `only an approved draft can be released (draft is ${d.status})`);
    d.status = "releasing";
    log(d.id, who(), "release_requested", "status", "approved", "releasing");
    const jobId = Math.random().toString(16).slice(2, 14);
    jobs.set(jobId, { draftId: id, started: Date.now(), by: who() });
    return { job_id: jobId };
  },

  async getJob(jobId): Promise<JobState> {
    await wait(60);
    const j = jobs.get(jobId);
    if (!j) throw err(404, `not found: ${jobId}`);
    const d = get(j.draftId);
    const total = RELEASE_STEPS.length;
    if (j.finished && j.settledResult) {
      return normalizeJob(jobId, {
        state: j.settledResult.ok ? "done" : "failed",
        step: total,
        total,
        message: j.settledResult.ok ? "Released" : (j.settledResult.error ?? "Release refused"),
        step_labels: RELEASE_STEPS,
        result: j.settledResult,
      });
    }
    const step = Math.min(total, Math.floor((Date.now() - j.started) / STEP_MS) + 1);
    const done = Date.now() - j.started >= STEP_MS * total;
    if (!done) return normalizeJob(jobId, { state: "running", step, total, message: RELEASE_STEPS[step - 1], step_labels: RELEASE_STEPS });
    j.finished = true;
    const pn = String(d.part?.part_number ?? "").trim();
    const rev = String(d.part?.revision ?? "A").trim() || "A";
    if (!pn) throw err(422, "part_number is required for release");
    if (d.status !== "releasing" || !d.approved_by || !d.approval?.content_sha256) {
      const error = `release refused: draft ${d.id} is '${d.status}' or missing active signed approval`;
      const refusedResult = {
        draft_id: d.id, ok: false,
        carbon_item_id: null, carbon_make_method_id: null, carbon_operation_ids: [] as string[], carbon_inspection_plan_id: null,
        calls: 0, error, readback_diff: [] as string[], warnings: [] as string[],
      };
      j.settledResult = refusedResult;
      const at = now();
      recordMockRelease({
        id: jobId, job_id: jobId, draft_id: d.id, part_number: pn, part_revision: rev,
        description: d.part.description ?? "", project: d.part.project ?? null, draft_revision: 1,
        requested_by: j.by, requested_at: at, approved_by: d.approved_by ?? null, approved_at: d.approved_at ?? null,
        approval_auth: me().mode, content_sha256: d.approval?.content_sha256 ?? null,
        released_at: null, finished_at: at,
        target: { backend: "mock", instance: "mock-carbon", app_url: null, recorded: true },
        carbon: { item_id: null, make_method_id: null, inspection_plan_id: null, operations: d.routing.operations.length },
        links: { part: null, make_method: null, inspection_plan: null },
        result: "refused", reason: error, state: "refused", readback_diff: [], warnings: [],
        attachments: { files: [], drawing: "none", drawing_withheld: null, notes: [] },
      });
      return normalizeJob(jobId, { state: "failed", step: total, total, message: error, step_labels: RELEASE_STEPS, result: refusedResult });
    }
    const n = d.routing.operations.length;
    const hex = (seed: string, len = 6) => hash32(seed).toString(16).padStart(8, "0").slice(0, len);
    // the in-page mock Carbon: its ids exist only in this browser tab
    const result = {
      draft_id: d.id, ok: true,
      carbon_item_id: `itm_${pn.replace(/\W/g, "").toLowerCase()}_${rev.toLowerCase()}`,
      carbon_make_method_id: `mm_${hex(`${pn}|mm`)}`,
      carbon_operation_ids: Array.from({ length: n }, (_, i) => `op_${hex(`${pn}|op|${i}`, 5)}`),
      carbon_inspection_plan_id: `ip_${hex(`${pn}|ip`)}`,
      calls: 9 + n + d.inspection.characteristics.length,
      error: null, readback_diff: [] as string[],
      warnings: withheld.get(d.id) ? [DRAWING_WITHHELD] : [],
    };
    j.settledResult = result;
    const at = now();
    d.status = "released";
    releases.set(d.id, {
      backend: "mock", requested_by: j.by, at, carbon_item_id: result.carbon_item_id,
      carbon_make_method_id: result.carbon_make_method_id, carbon_operation_ids: result.carbon_operation_ids,
      carbon_inspection_plan_id: result.carbon_inspection_plan_id, warnings: result.warnings, part_url: null,
    });
    recordMockRelease({
      id: jobId,
      job_id: jobId,
      draft_id: d.id,
      part_number: pn,
      part_revision: rev,
      description: d.part.description,
      project: d.part.project ?? null,
      draft_revision: 1,
      requested_by: j.by,
      requested_at: at,
      approved_by: d.approved_by,
      approved_at: d.approved_at ?? at,
      approval_auth: me().mode,
      content_sha256: d.approval.content_sha256,
      released_at: at,
      finished_at: at,
      target: { backend: "mock", instance: "mock-carbon", app_url: null, recorded: true },
      carbon: {
        item_id: result.carbon_item_id,
        make_method_id: result.carbon_make_method_id,
        inspection_plan_id: result.carbon_inspection_plan_id,
        operations: n,
      },
      links: { part: null, make_method: null, inspection_plan: null },
      result: "released",
      reason: null,
      state: "done",
      readback_diff: [],
      warnings: result.warnings,
      attachments: {
        files: [],
        drawing: withheld.get(d.id) ? "withheld" : "attached",
        drawing_withheld: withheld.get(d.id) ? DRAWING_WITHHELD : null,
        notes: [],
      },
    });
    log(d.id, "system", "released", "status", "releasing", "released", at);
    return normalizeJob(jobId, { state: "done", step: total, total, message: "Released", step_labels: RELEASE_STEPS, result });
  },

  async getAudit(id) {
    await wait(80);
    get(id);
    return clone(audit.get(id) ?? []);
  },

  async getFile(id: string, name: string, kind: "binary" | "text", signal?: AbortSignal) {
    await wait(100);
    aborted(signal);
    get(id);
    const f = heroFiles[folder.get(id) ?? HERO];
    if (name.endsWith(".glb")) return (await (await fetch(f.glb, { signal })).arrayBuffer()) as never;
    if (name.endsWith(".svg")) {
      const text = await f.svg();
      aborted(signal);
      return text as never;
    }
    throw err(404, `${name} not found (${kind})`);
  },
};
