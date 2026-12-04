// In-memory assembly backend for VITE_MOCK=1: the synthetic example cart (written by
// web/scripts/asm_sample.py from the real API). Same rules as src/mfgr/assembly/service.py
// where the page can see them: changes need a reason, an edit voids an approval, approval
// needs every question answered and no blocking check, sign-offs go in op order with
// every limit recorded. State lives in sessionStorage ("Reset sample data" clears it).

import { ApiError, getUser } from "../api";
import { MIN_WAIVER_REASON, waiverReasonOk } from "../flags";
import { guardApproverName } from "../names";
import type { AsmApi, OutputName } from "../asm/api";
import { approveBlock, limitLabel } from "../asm/logic";
import type { AsmSummary, AssemblyView, HistoryRow, Scene } from "../asm/types";
import drawingSvg from "./asm/drawing.svg?raw";
import kitsHtml from "./asm/kits.html?raw";

const MESHES = import.meta.glob("./asm/meshes/*.glb", { query: "?url", import: "default", eager: true }) as Record<string, string>;

const KEY = "mfgr.asm.sample";
const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));
const clone = <T,>(x: T): T => JSON.parse(JSON.stringify(x)) as T;
const now = () => new Date().toISOString();

interface State { view: AssemblyView; scene: Scene; history: HistoryRow[]; jobs: Record<string, { state: string; result: Record<string, unknown> }> }
const SAMPLE = import.meta.glob("./asm/sample.json", { eager: true, import: "default" });
const S = Object.values(SAMPLE)[0] as unknown as { view: AssemblyView; scene: Scene; sequenced: AssemblyView; sequenced_scene: Scene; history: HistoryRow[] };

function load(): State {
  try {
    const raw = sessionStorage.getItem(KEY);
    if (raw) return JSON.parse(raw) as State;
  } catch { /* storage blocked */ }
  return { view: { ...clone(S.view), project: !S.view.project || S.view.project === "Example" ? "Atlas Robotics" : S.view.project }, scene: clone(S.scene), history: clone(S.history), jobs: {} };
}
let st = load();
function save() { try { sessionStorage.setItem(KEY, JSON.stringify(st)); } catch { /* storage blocked */ } }

function find(id: string): AssemblyView {
  if (id !== st.view.id) throw new ApiError(404, `not found: ${id}`);
  return st.view;
}

function audit(action: string, field: string | null, old: unknown, nw: unknown, reason?: string | null) {
  st.history.push({ seq: st.history.length + 1, at: now(), actor: getUser(), action, field, old, new: nw, reason: reason ?? null });
}

function needReason(reason: string | undefined | null, what: string) {
  if (!(reason ?? "").trim()) throw new ApiError(422, `${what} needs a reason`);
}

/** an edit to an approved assembly voids the approval */
function edited(v: AssemblyView) {
  if (v.status === "released" || v.status === "releasing") throw new ApiError(409, `assembly is ${v.status}; start a new revision to change it`);
  if (v.status === "approved") audit("approval_void", "status", "approved", "in_review", "content changed after approval");
  v.status = "in_review";
  v.approved_by = null; v.approved_at = null; v.approval_sha256 = null; v.approval_valid = false;
}

async function done(v: AssemblyView): Promise<AssemblyView> { save(); await wait(120); return clone(v); }

function hash(v: AssemblyView): string {
  const s = JSON.stringify([v.mbom, v.operations]);
  let h1 = 0x811c9dc5, h2 = 0x1234567;
  for (let i = 0; i < s.length; i++) { h1 = Math.imul(h1 ^ s.charCodeAt(i), 16777619); h2 = Math.imul(h2 + s.charCodeAt(i), 2654435761); }
  return ((h1 >>> 0).toString(16).padStart(8, "0") + (h2 >>> 0).toString(16).padStart(8, "0")).repeat(4);
}

export const asmMock: AsmApi = {
  async list(q) {
    await wait(150);
    const v = st.view;
    const checksTotal = v.checks.length;
    const checksPassed = v.checks.filter((c) => c.ok).length;
    const checksWaived = v.checks.filter((c) => !c.ok && c.waived).length;
    const s: AsmSummary = {
      id: v.id, root: v.root, revision: v.revision, description: v.mbom.items[v.root]?.description ?? "", status: v.status,
      ops: v.operations.length, parts: v.mbom.lines.length, serials: v.serials.length,
      open_questions: v.questions.filter((x) => x.status !== "answered").length,
      checks_failed: v.checks.filter((c) => !c.ok && !c.waived && c.severity !== "info" && c.severity !== "minor").length,
      checks_total: checksTotal, checks_passed: checksPassed, checks_waived: checksWaived,
      checks: v.checks.map((c) => ({ id: c.id, name: c.name, ok: c.ok, waived: !!c.waived, severity: c.severity, findings: c.findings.length })),
      updated_at: st.history[st.history.length - 1]?.at ?? v.created_at, project: v.project || "Atlas Robotics", sequence_source: v.sequence_source,
    };
    let rows = [s];
    if (q?.project?.trim()) rows = rows.filter((r) => (r.project ?? "").trim() === q.project!.trim());
    if (q?.status && q.status !== "all") {
      rows = rows.filter((r) => q.status === "review" ? (r.status === "drafted" || r.status === "in_review")
        : q.status === "approved" ? (r.status === "approved" || r.status === "releasing")
          : r.status === q.status);
    }
    const words = (q?.q ?? "").trim().toLowerCase().split(/\s+/).filter(Boolean);
    if (words.length) {
      rows = rows.filter((r) => words.every((w) => `${r.root} ${r.description} ${r.project ?? ""} ${r.id}`.toLowerCase().includes(w)));
    }
    return rows;
  },
  async get(id) { await wait(150); return clone(find(id)); },
  async scene(id) { find(id); return clone(st.scene); },
  async mesh(_id, pn, _blob) {
    const url = MESHES[`./asm/meshes/${pn}.glb`];
    if (!url) throw new ApiError(404, `no mesh for ${pn}`);
    return (await fetch(url)).arrayBuffer();
  },
  async history(id) { find(id); await wait(80); return clone(st.history); },
  async importBom() { throw new ApiError(409, "The sample has one assembly. Run the server to import your own BOM."); },
  async mbom(id, action, body, reason) {
    const v = find(id);
    needReason(reason, "an MBOM change");
    edited(v);
    if (action === "phantom") {
      const ln = v.mbom.lines.find((l) => l.id === body.line);
      if (!ln) throw new ApiError(422, `no line ${String(body.line)}`);
      ln.phantom = body.on !== false;
      v.diff.push({ change: "changed", line: ln.id, parent: ln.parent, child: ln.child, reason, before: { phantom: !ln.phantom }, after: { phantom: ln.phantom } });
    } else if (action === "qty") {
      const ln = v.mbom.lines.find((l) => l.id === body.line);
      if (!ln) throw new ApiError(422, `no line ${String(body.line)}`);
      const before = ln.qty;
      ln.qty = Number(body.qty);
      v.diff.push({ change: "changed", line: ln.id, parent: ln.parent, child: ln.child, reason, before: { qty: before }, after: { qty: ln.qty } });
    } else {
      throw new ApiError(422, `the sample supports phantom and qty changes; run the server for ${action}`);
    }
    v.changes.push({ seq: v.changes.length + 1, at: now(), by: getUser(), action, target: String(body.line), reason });
    v.bom_rows.mbom = v.bom_rows.mbom.map((r) => {
      const ln = v.mbom.lines.find((l) => l.id === r.line);
      return ln ? { ...r, qty: ln.qty, phantom: ln.phantom } : r;
    });
    audit(`mbom_${action}`, String(body.line), null, body, reason);
    return done(v);
  },
  async editOp(id, seq, changes, reason) {
    const v = find(id);
    const op = v.operations.find((o) => o.seq === seq);
    if (!op) throw new ApiError(404, `no op ${seq}`);
    edited(v);
    const old: Record<string, unknown> = {};
    for (const [k, val] of Object.entries(changes)) { old[k] = (op as unknown as Record<string, unknown>)[k]; (op as unknown as Record<string, unknown>)[k] = val; }
    op.source = "edited";
    audit("edit_op", String(seq), old, changes, reason);
    return done(v);
  },
  async updateOpPath(id, seq, line, waypoints, reason) {
    const v = find(id);
    const op = v.operations.find((o) => o.seq === seq);
    if (!op) throw new ApiError(404, `no op ${seq}`);
    edited(v);
    op.paths = { ...(op.paths ?? {}), [line]: waypoints };
    op.source = "edited";
    if (st.scene.steps?.[String(seq)]) {
      st.scene.steps[String(seq)].paths = { ...st.scene.steps[String(seq)].paths, [line]: waypoints };
    }
    audit("update_op_path", `${seq}:${line}`, null, { waypoints }, reason ?? "Updated insertion path waypoints");
    return done(v);
  },
  async reorder(id, order, reason) {
    const v = find(id);
    needReason(reason, "reordering ops");
    const have = v.operations.map((o) => o.seq).sort((a, b) => a - b);
    if (JSON.stringify([...order].sort((a, b) => a - b)) !== JSON.stringify(have)) throw new ApiError(422, "order must list every op seq exactly once");
    edited(v);
    const by = new Map(v.operations.map((o) => [o.seq, o]));
    const map = new Map(order.map((s, i) => [s, (i + 1) * 10]));
    v.operations = order.map((s) => ({ ...by.get(s)!, seq: map.get(s)! }));
    for (const i of st.scene.instances) if (i.step != null) i.step = map.get(i.step) ?? i.step;
    st.scene.ops = v.operations.map((o) => ({ seq: o.seq, title: o.title, kind: o.kind, fixtures: o.fixtures, works_on: o.works_on, partner: o.partner }));
    for (const k of v.kits) k.seq = map.get(k.seq) ?? k.seq;
    v.kits.sort((a, b) => a.seq - b.seq);
    audit("reorder_ops", null, { order: have }, { order }, reason);
    return done(v);
  },
  async addOp() { throw new ApiError(409, "Adding ops needs the server (the sample keeps its scene fixed)."); },
  async deleteOp() { throw new ApiError(409, "Deleting ops needs the server (the sample keeps its scene fixed)."); },
  async moveConsume() { throw new ApiError(409, "Moving parts between ops needs the server."); },
  async redraft(id, _seq, reason) {
    find(id);
    needReason(reason, "re-drafting the routing");
    const keepSerials = st.view.serials;
    st.view = clone(S.sequenced);
    st.view.serials = keepSerials;
    st.scene = clone(S.sequenced_scene);
    audit("redraft_sequence", "operations", null, { ops: st.view.operations.length, source: "imported" }, reason);
    return done(st.view);
  },
  async propose() { throw new ApiError(409, "The deterministic proposer needs the server with the real meshes."); },
  async confirmSuggestion(id, sid, reason) {
    const v = find(id);
    const s = (v.suggestions ?? []).find((x) => x.id === sid);
    if (!s) throw new ApiError(422, `no suggestion ${sid}`);
    edited(v);
    s.status = "confirmed"; s.confirmed_by = getUser(); s.confirmed_at = now();
    audit("confirm_suggestion", sid, null, { status: "confirmed" }, reason);
    return done(v);
  },
  async confirmAllSuggestions(id, reason) {
    const v = find(id);
    edited(v);
    for (const s of v.suggestions ?? []) if (s.status === "suggested") { s.status = "confirmed"; s.confirmed_by = getUser(); s.confirmed_at = now(); }
    audit("confirm_suggestions", null, null, { status: "confirmed" }, reason);
    return done(v);
  },
  async rejectSuggestion(id, sid, reason) {
    needReason(reason, "rejecting a suggestion");
    const v = find(id);
    const s = (v.suggestions ?? []).find((x) => x.id === sid);
    if (!s) throw new ApiError(422, `no suggestion ${sid}`);
    edited(v);
    s.status = "rejected"; s.confirmed_by = getUser(); s.confirmed_at = now();
    audit("reject_suggestion", sid, null, { status: "rejected" }, reason);
    return done(v);
  },
  async answer(id, qid, value, reason, acceptProposal) {
    const v = find(id);
    const q = v.questions.find((x) => x.id === qid);
    if (!q) throw new ApiError(404, `no question ${qid}`);
    edited(v);
    const val = acceptProposal && q.proposal ? q.proposal.value : value ?? {};
    q.status = "answered";
    q.answer = { value: val, by: getUser(), at: now(), reason: reason ?? null };
    if (q.code === "never_consumed" && typeof val.op === "number") {
      const ln = v.mbom.lines.find((l) => `line:${l.id}` === q.ref || l.id === q.ref.split(":").pop());
      const op = v.operations.find((o) => o.seq === val.op);
      if (ln && op) {
        op.consumes.push({ line: ln.id, qty: ln.qty });
        // the check that flagged the line passes once nothing else is wrong
        for (const c of v.checks) {
          c.findings = c.findings.filter((f) => !f.startsWith(`${ln.id} `));
          c.ok = c.findings.length === 0;
        }
        const k = v.kits.find((x) => x.seq === op.seq);
        const it = v.mbom.items[ln.child];
        if (k && it) k.rows.push({ line: ln.id, find: ln.find, part_number: it.part_number, revision: it.revision, description: it.description, qty: ln.qty, unit: ln.unit, kind: it.kind, location: it.location ?? "stores" });
      }
    }
    audit("answer", qid, null, val, reason);
    return done(v);
  },
  async waiveGate(id, gate, reason, opts) {
    guardApproverName();
    if (!waiverReasonOk(reason)) throw new ApiError(422, `a gate waiver needs a rationale of at least ${MIN_WAIVER_REASON} characters`);
    const v = find(id);
    edited(v);
    const list = v.waivers ?? (v.waivers = []);
    const wid = `W${String(list.length + 1).padStart(3, "0")}`;
    const opSeq = opts?.op_seq ?? opts?.op ?? null;
    const partRef = (opts?.part_ref ?? opts?.ref ?? "") || null;
    const role = opts?.role ?? "approver";
    const w = { id: wid, gate, ref: partRef, op: opSeq, op_seq: opSeq, part_ref: partRef, role, reason: reason.trim(), by: getUser(), at: now() };
    list.push(w);
    for (const c of v.checks) {
      if (c.id === gate) {
        c.waivers = [...(c.waivers ?? []), wid];
        if (!c.ok) c.waived = true;
      }
    }
    audit("waive_gate", gate, null, w, reason.trim());
    return done(v);
  },
  async revokeWaiver(id, waiverId, reason) {
    guardApproverName();
    needReason(reason, "revoking a waiver");
    const v = find(id);
    edited(v);
    const old = (v.waivers ?? []).find((x) => x.id === waiverId);
    if (!old) throw new ApiError(422, `no waiver ${waiverId}`);
    v.waivers = (v.waivers ?? []).filter((x) => x.id !== waiverId);
    for (const c of v.checks) {
      if (c.id === old.gate) {
        c.waivers = (c.waivers ?? []).filter((x) => x !== waiverId);
        if (!c.ok && c.waivers.length === 0) c.waived = false;
      }
    }
    audit("revoke_waiver", old.gate, old, null, reason);
    return done(v);
  },
  async approve(id, reason) {
    guardApproverName();
    const v = find(id);
    const b = approveBlock(v);
    if (b) throw new ApiError(409, b);
    v.status = "approved"; v.approved_by = getUser(); v.approved_at = now(); v.approval_sha256 = hash(v); v.approval_valid = true;
    audit("approve", "status", "in_review", "approved", reason);
    return done(v);
  },
  async release(id) {
    const v = find(id);
    if (v.status !== "approved") throw new ApiError(409, `only an approved assembly is released; ${id} is ${v.status}`);
    const job = `job_${Math.random().toString(16).slice(2, 14)}`;
    const built = v.mbom.lines.filter((l) => v.mbom.lines.some((c) => c.parent === l.child)).map((l) => l.child);
    const asms = [...new Set([...built, v.root])];
    st.jobs[job] = { state: "done", result: { ok: true, methods: Object.fromEntries(asms.map((a, i) => [a, `mm_${i + 1}`])), readback_diff: [], calls: 40 } };
    v.status = "released";
    v.release = { backend: "mock", by: getUser(), at: now(), result: st.jobs[job].result };
    audit("released", "status", "releasing", "released");
    save();
    await wait(400);
    return { job_id: job };
  },
  async job(jobId) {
    const j = st.jobs[jobId];
    if (!j) throw new ApiError(404, `no job ${jobId}`);
    return clone(j);
  },
  async addSerials(id, serials) {
    const v = find(id);
    if (v.status !== "approved" && v.status !== "released") throw new ApiError(409, "serials are made from an approved assembly");
    for (const s of serials) {
      if (v.serials.some((u) => u.serial === s)) throw new ApiError(409, `serial ${s} exists`);
      v.serials.push({ serial: s, mbom_sha256: v.approval_sha256 ?? "", created_at: now(), created_by: getUser(), ops: {} });
    }
    audit("serials", null, null, { serials }, null);
    return done(v);
  },
  async signoff(id, serial, seq, status, values, ncr, actualMin) {
    const v = find(id);
    const unit = v.serials.find((s) => s.serial === serial);
    const op = v.operations.find((o) => o.seq === seq);
    if (!unit || !op) throw new ApiError(422, unit ? `no op ${seq}` : `no serial ${serial}`);
    const out: string[] = [];
    for (const ip of op.inspection) {
      const val = values[ip.id];
      if (val == null || val === "" || ip.nominal == null) continue;
      const x = Number(val);
      if (Number.isFinite(x) && (x > ip.nominal + (ip.plus ?? 0) + 1e-9 || x < ip.nominal - (ip.minus ?? 0) - 1e-9)) out.push(ip.id);
    }
    if (status === "done") {
      const missing = op.inspection.filter((ip) => ip.nominal != null && !values[ip.id]).map((ip) => `${ip.id} (${limitLabel(ip)})`);
      if (missing.length) throw new ApiError(422, `op ${seq}: record ${missing.join(", ")} before signing off`);
      if (out.length && !ncr) throw new ApiError(422, `op ${seq}: ${out.join(", ")} out of limit; raise an NCR and give its number`);
      const prior = v.operations.filter((o) => o.seq < seq && (unit.ops[String(o.seq)]?.status ?? "open") === "open").map((o) => o.seq);
      if (prior.length) throw new ApiError(422, `op ${seq}: ops ${prior.join(", ")} are not signed off yet`);
    }
    unit.ops[String(seq)] = { status: status as "open" | "done" | "ncr", by: status !== "open" ? getUser() : null, at: status !== "open" ? now() : null, actual_min: status !== "open" ? (actualMin ?? null) : null, values, out_of_limit: out, ncr: ncr || null };
    audit("signoff", `${serial}:${seq}`, null, unit.ops[String(seq)], null);
    return done(v);
  },
  outputUrl(_id, name: OutputName) {
    return name === "drawing-4.svg" ? `data:image/svg+xml;charset=utf-8,${encodeURIComponent(drawingSvg)}` : null;
  },
  dfaChangeRequestUrl(_id, _findingId) { return null; },
  async outputText(_id, name) {
    await wait(120);
    if (name.endsWith(".svg")) return drawingSvg;
    if (name === "kits.html") return kitsHtml;
    throw new ApiError(404, `The sample has no ${name}: run the server to generate it.`);
  },
};
