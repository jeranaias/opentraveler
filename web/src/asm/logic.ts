// Pure helpers for the assembly page (no React, no DOM): what each step of the player
// shows, op owners, approval blockers, roll-up rows. Tested in tests/asm.test.ts.

import type { AsmOp, AssemblyView, CheckResult, GateWaiver, Kit, Scene, SceneClash, SceneInstance, SceneStep } from "./types.ts";

const POST_OP_RE = /\b(remove|removes|strip|strips|demould|demoulds|demold|demolds|unclamp|unclamps|release|releases|teardown|teardowns|clean|cleans|deburr|deburrs|trim|trims|inspect|inspects|weigh|weighs|cure|cures|flip|flips)\b/i;
const PREP_OP_RE = /\b(set\s+up|setup|stage|staging)\b/i;
const POST_OP_KINDS = new Set(["cure", "inspect", "test", "flip"]);

function isPostOp(op: AsmOp, mbom: AssemblyView["mbom"], prevOwner: string, nextOwner: string): boolean {
  if (op.fixtures && op.fixtures.length > 0) {
    const fxFor = new Set<string>();
    for (const f of op.fixtures) {
      const it = mbom.items[f] as { fixture_for?: string[] } | undefined;
      for (const a of it?.fixture_for ?? []) fxFor.add(a);
    }
    if (fxFor.has(nextOwner) && !fxFor.has(prevOwner)) return false;
    if (fxFor.has(prevOwner) && !fxFor.has(nextOwner)) return true;
  }
  if (POST_OP_KINDS.has(op.kind)) return true;
  const title = (op.title ?? "").trim();
  if (PREP_OP_RE.test(title)) return false;
  return POST_OP_RE.test(title);
}

/** The built assembly a line is consumed into (its parent, or the nearest non-phantom
 * ancestor when the parent is phantom). Mirrors mfgr.assembly.model.Bom.owner(). */
export function bomOwner(mbom: AssemblyView["mbom"], lineId: string): string | null {
  const ln = mbom.lines.find((l) => l.id === lineId);
  if (!ln) return null;
  let pn = ln.parent;
  const seen = new Set<string>();
  while (pn !== mbom.root && !seen.has(pn)) {
    seen.add(pn);
    const up = mbom.lines.filter((l) => l.child === pn);
    if (!up.length || !up.some((u) => u.phantom)) return pn;
    pn = up[0].parent;
  }
  return pn;
}

/** Which sub-assembly each op builds:
 * 1. Explicit op.assembly override when set;
 * 2. Else the owner of the first line it consumes or works on (walking past phantoms);
 * 3. Else for 0-part ops: keep the previous owner for post-ops (cure/inspect/test/teardown),
 *    or look ahead to the next op with a direct owner for setup/prep/jig-load ops.
 * Matches mfgr.assembly.support.op_owners() exactly. */
export function opOwners(v: Pick<AssemblyView, "mbom" | "operations">): Map<number, string> {
  const ops = [...v.operations].sort((a, b) => a.seq - b.seq);
  const anchored: (string | null)[] = ops.map((op) => {
    const explicit = op.assembly?.trim();
    if (explicit) return explicit;
    const votes = new Map<string, number>();
    for (const lid of [...op.consumes.map((c) => c.line), ...op.works_on]) {
      const own = bomOwner(v.mbom, lid);
      if (own) votes.set(own, (votes.get(own) ?? 0) + 1);
    }
    if (!votes.size) return null;
    let bestKey: string | null = null;
    let bestCount = -1;
    for (const k of [...votes.keys()].sort()) {
      const cnt = votes.get(k)!;
      if (cnt > bestCount) { bestCount = cnt; bestKey = k; }
    }
    return bestKey;
  });

  const n = ops.length;
  const resolved: string[] = new Array(n).fill(v.mbom.root);
  let i = 0;
  while (i < n) {
    if (anchored[i] != null) {
      resolved[i] = anchored[i]!;
      i += 1;
      continue;
    }
    let j = i;
    while (j < n && anchored[j] == null) j += 1;
    const prevOwner = i > 0 ? resolved[i - 1] : null;
    const nextOwner = j < n ? anchored[j] : null;
    if (prevOwner == null) {
      const owner = nextOwner ?? v.mbom.root;
      for (let k = i; k < j; k++) resolved[k] = owner;
    } else if (nextOwner == null || prevOwner === nextOwner) {
      for (let k = i; k < j; k++) resolved[k] = prevOwner;
    } else {
      let inNext = false;
      for (let k = i; k < j; k++) {
        if (!inNext && isPostOp(ops[k], v.mbom, prevOwner, nextOwner)) {
          resolved[k] = prevOwner;
        } else {
          inNext = true;
          resolved[k] = nextOwner;
        }
      }
    }
    i = j;
  }
  const out = new Map<number, string>();
  for (let k = 0; k < n; k++) out.set(ops[k].seq, resolved[k]);
  return out;
}

/** Instance-id prefix of the first occurrence of an assembly ("" for the root). */
export function ownerPrefix(v: Pick<AssemblyView, "mbom">, owner: string, instances: SceneInstance[]): string {
  if (owner === v.mbom.root) return "";
  const lines = new Set(v.mbom.lines.filter((l) => l.child === owner).map((l) => l.id));
  for (const inst of instances) {
    const parts = inst.id.split("/");
    for (let k = 0; k < parts.length - 1; k++) if (lines.has(parts[k].split("#")[0])) return parts.slice(0, k + 1).join("/") + "/";
  }
  return "";
}

export type PieceState = "done" | "new" | "worked";

export interface StepView {
  seq: number;
  owner: string;
  /** instance id -> how it is drawn at this step; instances not listed are hidden */
  pieces: Map<string, PieceState>;
  /** the fixtures active after the step (listed, or carried from the op before) */
  fixtures: string[];
  /** fixtures visible while parts animate in (excludes fixtures_after_insert) */
  fixturesDuringInsert: string[];
  /** post-seating clamps/cauls/push-rods revealed only after parts finish moving */
  fixturesAfterInsert: string[];
  /** product -> shop rotation (3 x 3 row-major) and its name */
  rotation: number[];
  orientation: string;
  orientationLabel: string;
  /** line -> what holds it when it goes in; line -> why nothing does */
  supportedBy: Record<string, string[]>;
  unsupported: Record<string, string>;
  restsOn: string[];
}

export const TURN_MS = 800;
export const MOVE_MS = 900 * 1.4; // FLY_MS * 1.4 = 1260 ms
export const MOVE_GAP_MS = 150;

/** Quadratic ease-out used identically by StepPlayer.tsx and mfgr.assembly.collide.player_frame_stations(). */
export function easeOutQuad(k: number): number {
  const c = Math.min(1, Math.max(0, k));
  return 1 - Math.pow(1 - c, 2);
}

export interface StepAnimTiming {
  flipDelayMs: number;
  moveStartMs: (moveIdx: number) => number;
  moveDurationMs: number;
  insertDoneMs: number;
}

/** Shared animation timeline: orientation turn completes before move 0 starts, moves run sequentially,
 * and fixtures_after_insert appear only once the final move seats at ``insertDoneMs``. */
export function stepAnimTiming(
  nMoves: number,
  turned: boolean,
  reduce: boolean,
): StepAnimTiming {
  const flipDelayMs = turned && !reduce ? TURN_MS : 0;
  const moveDurationMs = MOVE_MS;
  const moveStartMs = (moveIdx: number) => flipDelayMs + Math.max(0, moveIdx) * (MOVE_MS + MOVE_GAP_MS);
  const insertDoneMs = nMoves > 0 ? moveStartMs(nMoves - 1) + MOVE_MS : flipDelayMs;
  return { flipDelayMs, moveStartMs, moveDurationMs, insertDoneMs };
}

const IDENTITY3 = [1, 0, 0, 0, 1, 0, 0, 0, 1];

/** What the player shows at op ``seq``: the sub-assembly the op builds (its first occurrence),
 * parts fitted earlier grey, parts added now coloured, parts worked on amber.
 * Constituent bodies of a child sub-assembly stay hidden in the parent view until that
 * sub-assembly's join op (`join_seq <= seq`). */
export function stepView(v: Pick<AssemblyView, "mbom" | "operations">, scene: Scene, seq: number): StepView {
  const owners = opOwners(v);
  const owner = owners.get(seq) ?? v.mbom.root;
  const prefix = ownerPrefix(v, owner, scene.instances);
  const op = v.operations.find((o) => o.seq === seq);
  const works = new Set(op?.works_on ?? []);
  // a finished sub-assembly consumed here goes in now, as one piece: it is new at this op too
  const consumed = new Set((op?.consumes ?? []).map((c) => c.line));
  const joinSeq = consumedBy(v.operations);
  const phantomLines = new Set(v.mbom.lines.filter((l) => l.phantom).map((l) => l.id));
  const pieces = new Map<string, PieceState>();
  for (const inst of scene.instances) {
    if (inst.step == null || inst.step > seq) continue;
    if (prefix && !inst.id.startsWith(prefix)) continue;
    const rel = prefix ? inst.id.slice(prefix.length) : inst.id;
    const relSegs = rel.split("/").map((s) => s.split("#")[0]);
    // Every non-phantom ancestor sub-assembly inside this owner must already be joined at <= seq
    let unjoined = false;
    for (let k = 0; k < relSegs.length - 1; k++) {
      const anc = relSegs[k];
      if (phantomLines.has(anc)) continue;
      const joinedAt = joinSeq.get(anc);
      if (joinedAt == null || joinedAt > seq) { unjoined = true; break; }
    }
    if (unjoined) continue;
    if (inst.step === seq || relSegs.some((x) => consumed.has(x))) pieces.set(inst.id, "new");
    else pieces.set(inst.id, works.has(inst.line) || relSegs.some((x) => works.has(x)) ? "worked" : "done");
  }
  const sup = scene.support?.ops[String(seq)];
  const normFx = (f: string) => (f.startsWith("fx:") ? f.slice(3) : f);
  const fixtures = sup?.fixtures ?? op?.fixtures ?? [];
  const rawAfter = sup?.fixtures_after_insert ?? scene.ops?.find((o) => o.seq === seq)?.fixtures_after_insert ?? [];
  const afterSet = new Set(rawAfter.map(normFx));
  const fixturesDuringInsert = sup?.fixtures_during_insert ?? fixtures.filter((f) => !afterSet.has(normFx(f)));
  const duringSet = new Set(fixturesDuringInsert.map(normFx));
  const fixturesAfterInsert = sup?.fixtures_after_insert ?? fixtures.filter((f) => afterSet.has(normFx(f)) && !duringSet.has(normFx(f)));
  return {
    seq, owner, pieces, fixtures, fixturesDuringInsert, fixturesAfterInsert,
    rotation: sup?.rotation ?? IDENTITY3, orientation: sup?.orientation ?? "upright",
    orientationLabel: sup?.orientation_label ?? "Upright", supportedBy: sup?.supported_by ?? {},
    unsupported: sup?.unsupported ?? {}, restsOn: sup?.rests_on ?? [],
  };
}

export interface MoveResolution {
  colKey: string;
  leadKey: string;
  pathKey: string | undefined;
  stopFraction: number | null;
  blocked: boolean;
  isRed: boolean;
}

/** Resolve move_with leader for path waypoints, collision stop fraction, and red highlighting
 * so follower bodies stop and turn red together with their colliding leader. */
export function resolveMoveLeader(
  instId: string,
  instLine: string,
  consumedNow: ReadonlySet<string>,
  moveWith: Readonly<Record<string, string>> | undefined,
  paths: Readonly<Record<string, number[][]>> | undefined,
  stopAt: ReadonlyMap<string, number>,
  redKeys: ReadonlySet<string>,
): MoveResolution {
  const segs = instId.split("/").map((s) => s.split("#")[0]);
  const colKey = segs.find((x) => consumedNow.has(x)) ?? instLine;
  let leadKey = colKey;
  const seen = new Set<string>();
  while (moveWith?.[leadKey] && !seen.has(leadKey)) {
    seen.add(leadKey);
    leadKey = moveWith[leadKey];
  }
  const ownPathKey = segs.find((x) => paths?.[x]);
  const pathKey = ownPathKey ?? (paths?.[leadKey] ? leadKey : undefined);
  const stops: number[] = [];
  for (const k of new Set([ownPathKey, pathKey, colKey, leadKey].filter((x): x is string => Boolean(x)))) {
    const frac = stopAt.get(k);
    if (frac != null) stops.push(frac);
  }
  const stopFraction = stops.length ? Math.min(...stops) : null;
  const blocked = stopFraction != null;
  const isRed = blocked
    || redKeys.has(instId)
    || redKeys.has(colKey)
    || redKeys.has(leadKey)
    || segs.some((s) => redKeys.has(s));
  return { colKey, leadKey, pathKey, stopFraction, blocked, isRed };
}

function parseWaiverOp(v: number | string | null | undefined): number | null {
  if (v == null) return null;
  if (typeof v === "number") return Number.isFinite(v) ? v : null;
  const s = String(v).trim().replace(/^op:/i, "");
  if (!s) return null;
  const n = Number(s);
  return Number.isFinite(n) ? n : null;
}

/** Waivers applying to op `seq`, matching mfgr.assembly.checks.waivers_for_op():
 * targeted op_seq/op, targeted op:<seq>[:part] ref/part_ref, or whole-gate waiver on a gate
 * that actually fails at op `seq`. */
export function waiversForOp(
  v: Pick<AssemblyView, "waivers" | "checks">,
  seq: number,
): GateWaiver[] {
  const waivers = v.waivers ?? [];
  if (!waivers.length) return [];
  const opRef = `op:${seq}`;
  const opPrefix = `op:${seq}:`;
  const gatesAtOp = new Set<string>();
  const failingGates = new Set<string>();
  for (const c of v.checks ?? []) {
    if (c.ok) continue;
    failingGates.add(c.id);
    if ((c.refs ?? []).some((r) => r === opRef || r.startsWith(opPrefix))) gatesAtOp.add(c.id);
  }
  return waivers.filter((w) => {
    if (!failingGates.has(w.gate)) return false;
    const wOp = parseWaiverOp(w.op_seq ?? w.op);
    const wRef = (w.part_ref ?? w.ref ?? "") || "";
    if (wOp != null) {
      if (wOp !== seq) return false;
      if (wRef.startsWith("op:") && wRef !== opRef && !wRef.startsWith(opPrefix)) return false;
      return true;
    }
    if (wRef) return wRef === opRef || wRef.startsWith(opPrefix);
    return gatesAtOp.has(w.gate);
  });
}

function leafRefSegment(id: string): string {
  const last = id.split("/").pop() ?? id;
  return last.split("#")[0];
}

/** Whether a StepPlayer clash is covered by one of the op's active waivers. */
export function isClashWaived(clash: SceneClash, opWaivers: GateWaiver[]): boolean {
  const gate = clash.kind === "path" ? "ASM-10" : "ASM-09";
  return opWaivers.some((w) => {
    if (w.gate !== gate) return false;
    const ref = (w.part_ref ?? w.ref ?? "") || "";
    if (!ref) return true;
    const refParts = ref.split(":");
    const tail = refParts[refParts.length - 1];
    return ref === clash.a || ref === clash.b || tail === clash.a || tail === clash.b
      || leafRefSegment(clash.a) === tail || leafRefSegment(clash.b) === tail;
  });
}

export interface FixtureDelta {
  added: string[];
  removed: string[];
  active: string[];
}

/** Compare active fixtures at `seq` against the previous op in the same owner sub-assembly. */
export function deltaFixtures(
  v: Pick<AssemblyView, "mbom" | "operations">,
  scene: Scene,
  seq: number,
): FixtureDelta {
  const owners = opOwners(v);
  const ops = [...v.operations].sort((a, b) => a.seq - b.seq);
  const idx = ops.findIndex((o) => o.seq === seq);
  const owner = owners.get(seq) ?? v.mbom.root;
  const sceneOpsBySeq = new Map((scene.ops ?? []).map((o) => [o.seq, o]));
  const fixturesFor = (s: number, op: AsmOp) =>
    scene.support?.ops[String(s)]?.fixtures ?? sceneOpsBySeq.get(s)?.fixtures ?? op.fixtures ?? [];
  const active = idx >= 0 ? fixturesFor(seq, ops[idx]) : [];
  let prev: string[] = [];
  for (let i = idx - 1; i >= 0; i--) {
    if ((owners.get(ops[i].seq) ?? v.mbom.root) === owner) {
      prev = fixturesFor(ops[i].seq, ops[i]);
      break;
    }
  }
  const prevSet = new Set(prev);
  const curSet = new Set(active);
  return {
    added: active.filter((f) => !prevSet.has(f)),
    removed: prev.filter((f) => !curSet.has(f)),
    active,
  };
}

/** The finished pieces of a sub-assembly (for framing the camera on it). */
export function ownerPieces(v: Pick<AssemblyView, "mbom">, scene: Scene, owner: string): SceneInstance[] {
  const prefix = ownerPrefix(v, owner, scene.instances);
  return scene.instances.filter((i) => !prefix || i.id.startsWith(prefix));
}

/** line id -> the op that consumes it (lowest seq first; consumables may split). */
export function consumedBy(ops: AsmOp[]): Map<string, number> {
  const out = new Map<string, number>();
  for (const op of [...ops].sort((a, b) => a.seq - b.seq)) {
    for (const c of op.consumes) if (!out.has(c.line)) out.set(c.line, op.seq);
  }
  return out;
}

const NON_BLOCKING_SEVERITIES = new Set<string>(["minor", "info", "note"]);

export function blocking(checks: CheckResult[]): CheckResult[] {
  return checks.filter((c) => !c.ok && c.mode !== "warn" && !c.waived && !NON_BLOCKING_SEVERITIES.has(c.severity));
}

/** Why approval is refused, or null. */
export function approveBlock(v: Pick<AssemblyView, "questions" | "checks" | "status" | "suggestions">): string | null {
  if (v.status !== "drafted" && v.status !== "in_review") return `Assembly is ${v.status}`;
  const open = v.questions.filter((q) => q.status !== "answered").length;
  if (open) return `${open} open question${open > 1 ? "s" : ""} to answer first`;
  const pending = (v.suggestions ?? []).filter((s) => s.status === "suggested").length;
  if (pending) return `${pending} proposer suggestion${pending > 1 ? "s" : ""} to confirm first`;
  const b = blocking(v.checks);
  if (b.length) return `${b.length} check${b.length > 1 ? "s" : ""} failing: ${b.map((c) => c.id).join(", ")}`;
  return null;
}

/** Move the op at ``from`` to index ``to``; returns the new order of seqs. */
export function moveOp(ops: AsmOp[], from: number, to: number): number[] {
  const order = [...ops].sort((a, b) => a.seq - b.seq).map((o) => o.seq);
  if (from < 0 || from >= order.length || to < 0 || to >= order.length || from === to) return order;
  const [x] = order.splice(from, 1);
  order.splice(to, 0, x);
  return order;
}

/** Kits grouped by partner, in op order; "Unassigned" last. */
export function kitsByPartner(kits: Kit[]): [string, Kit[]][] {
  const m = new Map<string, Kit[]>();
  for (const k of kits) {
    if (!k.rows.length && !k.fixtures.length) continue;
    const p = k.partner || "Unassigned";
    m.set(p, [...(m.get(p) ?? []), k]);
  }
  return [...m.entries()].sort((a, b) => (a[0] === "Unassigned" ? 1 : b[0] === "Unassigned" ? -1 : 0));
}

export function opMinutes(op: AsmOp, parts: number): number {
  return op.setup_min + op.fixed_min + op.fit_min_per_part * parts + (op.unattended_cure_min ?? 0);
}

/** Attended vs unattended cure hours derived from rollup (preferring unattended_cure_hours). */
export function hourSplit(v: Pick<AssemblyView, "rollup" | "operations">): { attended: number; unattended: number; total: number } {
  const r = v.rollup;
  const attended = r.labour_hours;
  const explicitCure = r.unattended_cure_hours;
  if (explicitCure != null) {
    const unattended = Math.max(0, explicitCure);
    const total = r.total_hours > 0 ? r.total_hours : attended + unattended;
    return { attended, unattended, total };
  }
  const fromOps = v.operations.reduce((s, o) => s + (o.unattended_cure_min ?? 0), 0) / 60;
  const unattended = fromOps > 0 ? fromOps : Math.max(0, r.total_hours - attended);
  return { attended, unattended, total: r.total_hours };
}

/** Signed mass delta percentage: negative when actual is below declared target. */
export function signedMassDeltaPct(actualKg: number, declaredKg: number | null | undefined): number | null {
  if (!declaredKg || declaredKg <= 0) return null;
  return ((actualKg - declaredKg) / declaredKg) * 100;
}

/** Parts an op fits (each counts its qty, consumables count once). */
export function opParts(op: AsmOp, v: Pick<AssemblyView, "mbom">): number {
  const byId = new Map(v.mbom.lines.map((l) => [l.id, l]));
  let n = 0;
  for (const c of op.consumes) {
    const ln = byId.get(c.line);
    const it = ln ? v.mbom.items[ln.child] : undefined;
    n += it?.kind === "consumable" ? 0 : c.qty;
  }
  return n;
}

export function limitLabel(ip: { nominal?: number | null; plus?: number | null; minus?: number | null; unit?: string | null; limit_text?: string | null }): string {
  if (ip.limit_text) return ip.limit_text;
  if (ip.nominal == null) return "no limit";
  const u = ip.unit ? ` ${ip.unit}` : "";
  const plus = ip.plus != null ? Math.abs(ip.plus) : null;
  const minus = ip.minus != null ? Math.abs(ip.minus) : null;
  if (plus != null && minus != null && plus === minus) return `${ip.nominal} \u00b1 ${plus}${u}`;
  return `${ip.nominal} +${plus ?? 0} / -${minus ?? 0}${u}`;
}

export function money(n: number): string {
  return n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

/** Format cost with the shop's ISO currency code (e.g. "AUD 1,234.50"), never assuming USD "$". */
export function formatMoney(n: number, currency?: string | null): string {
  const cur = (currency ?? "").trim().toUpperCase();
  const num = money(n);
  return cur ? `${cur} ${num}` : num;
}

/** One audit row's detail as a reader wants it: no empty fields, no repeat of who and when. */
export function historyDetail(o: unknown): string {
  if (o == null) return "";
  if (typeof o !== "object") return String(o);
  const show = (x: unknown): string => {
    if (Array.isArray(x)) return x.map(show).join(", ");
    if (x && typeof x === "object") return Object.entries(x as Record<string, unknown>).map(([k, y]) => `${k} ${show(y)}`).join(", ");
    return String(x);
  };
  return Object.entries(o as Record<string, unknown>)
    .filter(([k, x]) => !["at", "by"].includes(k) && x != null && x !== "" &&
      !(Array.isArray(x) && x.length === 0) && !(typeof x === "object" && !Array.isArray(x) && Object.keys(x as object).length === 0))
    .map(([k, x]) => `${k.replace(/_/g, " ")}: ${show(x)}`).join(" \u00b7 ");
}

/** the builder's default view: from the front-right, above the bench */
export const DEFAULT_DIR: [number, number, number] = [1, -1.25, 0.95];

export function stepCamera(st: SceneStep | undefined): [number, number, number] {
  if (st?.camera && st.camera.length === 3) return st.camera as [number, number, number];
  let x = 0, y = 0;
  for (const k of st?.given ?? []) {
    const p = st!.paths[k]?.[0];
    if (p) { const n = Math.hypot(p[0], p[1]); if (n > 1) { x += p[0] / n; y += p[1] / n; } }
  }
  const n = Math.hypot(x, y);
  if (n < 0.5) return DEFAULT_DIR;
  // stand on the side the parts come from, a little to the right of it, looking down at the work
  return [x / n + 0.35 * (y / n), y / n - 0.35 * (x / n), 0.9];
}
