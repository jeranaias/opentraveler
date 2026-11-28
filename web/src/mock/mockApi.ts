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

import type { Api } from "../api";
import { ApiError, getUser, normalizeJob, summarize } from "../api";
import type { AcceptItem, AuditRow, Confidence, Draft, JobState, Me, Merge } from "../types";
import { acceptableRefs, needsConfirm, pendingMerges, questionField, reasonOk } from "../flags";
import { HERO, SCRIPT, draftId, heroDraft, heroFiles, heroFolders, heroRedraft } from "./sample";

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
const AUTHOR_ACTIONS = ["edit", "confirm", "merge_resolved", "answer"];
function authors(id: string): string[] {
  return [...new Set((audit.get(id) ?? []).filter((a) => AUTHOR_ACTIONS.includes(a.action) && a.actor && a.actor !== "system")
    .map((a) => String(a.actor)))].sort();
}

/** The API's draft view: the draft plus the independent-approval facts. */
function view(d: Draft): Draft {
  return { ...clone(d), independent_approval: INDEPENDENT, authors: INDEPENDENT ? authors(d.id) : [] };
}

const AUTH = (() => { try { return new URLSearchParams(location.search).get("auth") ?? "local"; } catch { return "local"; } })();
function me(): Me {
  if (AUTH === "proxy") return { user: "j.smith", roles: ["approver", "reviewer"], mode: "proxy", label: null };
  if (AUTH === "reviewer") return { user: "r.lee", roles: ["reviewer"], mode: "proxy", label: null };
  return { user: getUser(), roles: ["approver", "reviewer"], mode: "local", label: LOCAL_LABEL };
}
const who = () => me().user ?? "engineer";
const stamp = () => { const m = me(); return { mode: m.mode, roles: m.roles }; };

const drafts = new Map<string, Draft>();
const folder = new Map<string, string>(); // draft id -> hero folder (files)
const updated = new Map<string, string>();
const audit = new Map<string, AuditRow[]>();
let auditSeq = 0;

function log(id: string, actor: string, action: string, field: string | null, old: unknown, nw: unknown,
  at = now(), reason: string | null = null) {
  const rows = audit.get(id) ?? [];
  rows.push({ seq: ++auditSeq, draft_id: id, at, actor, action, field, old, new: nw, reason,
    auth: actor === "system" ? null : stamp() });
  audit.set(id, rows);
  updated.set(id, at);
}

const confirm = (c: Confidence): Confidence => ({ ...c, ready: true, reasons: [REVIEWED] });
const reviewed = (c: Confidence) => c.reasons.includes(REVIEWED) || c.reasons.includes(MERGE_REASON);
const minus = (iso: string, min: number) => new Date(new Date(iso).getTime() - min * 60_000).toISOString();
const SEED_REASONS = ["Checked against the print", "Matches shop standard", "Verified with the programmer"];

/** Seed: every hero part, with the review state from SCRIPT. */
for (const f of heroFolders) {
  const d = heroDraft(f);
  const s = SCRIPT[f] ?? { stage: "drafted" as const, at: "2026-11-20T09:00:00Z" };
  d.id = draftId(d);
  folder.set(d.id, f);
  const t0 = minus(s.at, 240);
  log(d.id, "system", "drafted", null, null, `${d.geometry.source_file}: ${d.geometry.features.length} features, ${d.routing.operations.length} operations, ${d.inspection.characteristics.length} characteristics`, t0);
  d.status = "drafted";
  if (s.stage !== "drafted") {
    d.status = "in_review";
    // In review: the engineer has been through most of the inspection plan; the
    // routing waits for the open questions. Approved and released: everything.
    const review = s.stage === "in_review";
    const keep = review ? (s.keepFlags ?? 4) : 0;
    const flaggedOps = d.routing.operations.filter((o) => !o.confidence.ready);
    const flaggedChars = d.inspection.characteristics.filter((c) => !c.confidence.ready);
    const keepOps = new Set(review ? flaggedOps.map((o) => o.seq) : []);
    const critical = flaggedChars.filter((c) => c.critical);
    const keepChars = new Set([...critical, ...flaggedChars].slice(0, keep).map((c) => c.id));
    let k = 0;
    for (const o of flaggedOps) {
      if (keepOps.has(o.seq)) continue;
      const at = minus(s.at, 200 - (k++ % 180));
      log(d.id, "engineer", "confirm", `routing.operations[${o.seq}].confidence`, o.confidence, confirm(o.confidence), at, SEED_REASONS[k % 3]);
      o.confidence = confirm(o.confidence);
    }
    for (const c of flaggedChars) {
      if (keepChars.has(c.id)) continue;
      const at = minus(s.at, 200 - (k++ % 180));
      log(d.id, "engineer", "confirm", `inspection.characteristics[${c.id}].confidence`, c.confidence, confirm(c.confidence), at, SEED_REASONS[k % 3]);
      c.confidence = confirm(c.confidence);
    }
    if (!d.drawing.confidence.ready && s.stage !== "in_review") d.drawing.confidence = confirm(d.drawing.confidence);
    if (s.stage === "in_review" && f !== HERO) {
      for (const q of d.routing.questions.slice(1)) log(d.id, "engineer", "answer", "question", q, "resolved", minus(s.at, 30));
      d.routing.questions = d.routing.questions.slice(0, 1);
    }
    if (f === HERO) {
      // the engineer already corrected one run time; answering the lot size re-drafts it
      const op = d.routing.operations.find((o) => o.run_min_per_part > 0 && o.machine_min_per_part > 0 && o.seq >= 20);
      if (op) {
        const at = minus(s.at, 45);
        const path = `routing.operations[${op.seq}]`;
        const v = Math.round(op.run_min_per_part * 0.8 * 1000) / 1000;
        const why = "Timed on the last lot of rev A";
        log(d.id, "engineer", "edit", `${path}.run_min_per_part`, op.run_min_per_part, v, at, why);
        d.edits.push({ at, by: "engineer", field: `${path}.run_min_per_part`, old: op.run_min_per_part, new: v, reason: why });
        log(d.id, "engineer", "confirm", `${path}.confidence`, op.confidence, confirm(op.confidence), at, why);
        op.run_min_per_part = v;
        op.confidence = confirm(op.confidence);
      }
    }
  }
  if (s.stage === "approved" || s.stage === "released") {
    for (const q of d.routing.questions) log(d.id, "engineer", "answer", "question", q, "resolved", minus(s.at, 20));
    d.routing.questions = [];
    d.status = "approved";
    d.approved_by = "engineer";
    d.approved_at = minus(s.at, 10);
    log(d.id, "engineer", "approve", "status", "in_review", "approved", d.approved_at);
    log(d.id, "engineer", "sign", "content_sha256", null, "3f9c2b7e41d0a85c6e2f1b94d7a03c58e6b1f2a9d4c7e0b3a5f8d2c1e4b7a690", d.approved_at);
  }
  if (s.stage === "released") {
    d.status = "released";
    log(d.id, "engineer", "release_requested", "status", "approved", "releasing", minus(s.at, 2));
    log(d.id, "system", "released", "status", "releasing", "released", s.at);
  }
  updated.set(d.id, s.at);
  drafts.set(d.id, d);
}

const RELEASE_STEPS = ["Part", "Make method", "Operations", "Inspection plan", "Activate", "Read-back"];

interface MockJob { draftId: string; started: number }
const jobs = new Map<string, MockJob>();
const STEP_MS = 620;

function err(status: number, msg: string, detail: unknown = null): Error {
  return new ApiError(status, `${status}: ${msg}`, detail);
}

function get(id: string): Draft {
  const d = drafts.get(id);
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
    log(d.id, actor, "approval_revoked", "approved_by", d.approved_by, null);
    d.approved_by = null;
    d.approved_at = null;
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
    d.edits.push({ at, by: actor, field: `${path}.${k}`, old, new: v, reason });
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

function summary(d: Draft) {
  const s = summarize(d as unknown as Record<string, unknown>);
  s.updated_at = updated.get(d.id) ?? s.updated_at;
  const f = folder.get(d.id);
  s.thumb = f ? heroFiles[f].thumb : null;
  return s;
}

export const mockApi: Api = {
  async listDrafts() {
    await wait(420);
    return [...drafts.values()].map(summary).sort((a, b) => (b.updated_at ?? "").localeCompare(a.updated_at ?? ""));
  },

  async getDraft(id) {
    await wait(220);
    return view(get(id));
  },

  async me() {
    await wait(40);
    return me();
  },

  async uploadPart(f) {
    await wait(900);
    need("reviewer", "upload");
    const src = "quad_motor_mount";
    const d = heroDraft(src);
    d.id = Math.random().toString(16).slice(2, 14);
    folder.set(d.id, src);
    d.part = {
      ...d.part, part_number: f.part_number, revision: f.revision || "A", description: f.description,
      material: f.material || null, quantity: f.quantity ? Number(f.quantity) : null, step_path: `uploads/${f.file.name}`,
      finish: f.finish || null, requirements: (f.requirements ?? []).map((r) => ({ ...r, source: "engineer" as const })), notes: f.notes ?? [],
    };
    d.geometry.source_file = f.file.name;
    for (const x of [d.routing, d.inspection, d.drawing]) { x.part_number = f.part_number; x.revision = d.part.revision; }
    if (d.part.quantity != null) d.routing.questions = d.routing.questions.filter((q) => questionField(q) !== "quantity");
    if (!d.part.material) d.routing.questions.unshift("Material not given: choose one of AL6061-T6, AL7075-T6, SS304, CS1018, AS4140, A36, POM.");
    d.status = "drafted";
    d.edits = [];
    drafts.set(d.id, d);
    log(d.id, who(), "drafted", null, null, f.file.name);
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
    const at = now();
    for (const [k, v] of Object.entries(answers)) {
      const part = d.part as unknown as Record<string, unknown>;
      if (part[k] === v) continue;
      log(d.id, user, "answer", `part.${k}`, part[k], v, at);
      d.edits.push({ at, by: user, field: `part.${k}`, old: part[k], new: v });
      part[k] = v;
      d.routing.questions = d.routing.questions.filter((q) => questionField(q) !== k);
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

  async approve(id, accept, reason) {
    await wait(250);
    need("approver", "approval");
    const d = get(id);
    const user = who();
    if (d.status !== "drafted" && d.status !== "in_review") throw err(409, `cannot approve a draft that is ${d.status}`);
    if (INDEPENDENT && authors(id).includes(user)) {
      const msg = `independent approval is required: ${user} edited or confirmed items in this revision; another approver must approve it`;
      log(d.id, user, "approval_refused", "status", null, null, now(), "independent approval: approver authored edits in this revision");
      throw err(409, msg, { message: msg, independent_approval: true });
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
    if (d.routing.questions.length) throw err(409, "draft has open questions; answer them first");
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
    d.status = "approved";
    d.approved_by = user;
    d.approved_at = at;
    d.approval = { approved_by: user, approved_at: at, content_sha256: "3f9c2b7e41d0a85c6e2f1b94d7a03c58e6b1f2a9d4c7e0b3a5f8d2c1e4b7a690", accepted };
    log(d.id, user, "approve", "status", "in_review", "approved", at, shared);
    log(d.id, user, "sign", "content_sha256", null, d.approval.content_sha256, at);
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
    jobs.set(jobId, { draftId: id, started: Date.now() });
    return { job_id: jobId };
  },

  async getJob(jobId): Promise<JobState> {
    await wait(60);
    const j = jobs.get(jobId);
    if (!j) throw err(404, `not found: ${jobId}`);
    const d = get(j.draftId);
    const total = RELEASE_STEPS.length;
    const step = Math.min(total, Math.floor((Date.now() - j.started) / STEP_MS) + 1);
    const done = Date.now() - j.started >= STEP_MS * total;
    if (!done) return normalizeJob(jobId, { state: "running", step, total, message: RELEASE_STEPS[step - 1], step_labels: RELEASE_STEPS });
    if (d.status !== "released") {
      d.status = "released";
      log(d.id, "system", "released", "status", "releasing", "released");
    }
    const n = d.routing.operations.length;
    const hex = (seed: number, len = 6) => ((seed * 2654435761) >>> 0).toString(16).padStart(8, "0").slice(0, len);
    const base = [...d.part.part_number].reduce((a, ch) => a * 31 + ch.charCodeAt(0), 7);
    return normalizeJob(jobId, {
      state: "done", step: total, total, message: "Released", step_labels: RELEASE_STEPS,
      result: {
        draft_id: d.id, ok: true,
        carbon_item_id: `itm_${d.part.part_number.replace(/\W/g, "").toLowerCase()}_${d.part.revision.toLowerCase()}`,
        carbon_make_method_id: `mm_${hex(base + 1)}`,
        carbon_operation_ids: Array.from({ length: n }, (_, i) => `op_${hex(base + 100 + i, 5)}`),
        carbon_inspection_plan_id: `ip_${hex(base + 2)}`,
        calls: 9 + n + d.inspection.characteristics.length,
        error: null, readback_diff: [],
      },
    });
  },

  async getAudit(id) {
    await wait(80);
    get(id);
    return clone(audit.get(id) ?? []);
  },

  async getFile(id: string, name: string, kind: "binary" | "text") {
    await wait(100);
    get(id);
    const f = heroFiles[folder.get(id) ?? HERO];
    if (name.endsWith(".glb")) return (await (await fetch(f.glb)).arrayBuffer()) as never;
    if (name.endsWith(".svg")) return (await f.svg()) as never;
    throw err(404, `${name} not found (${kind})`);
  },
};
