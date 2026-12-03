// Pure helpers for the assembly page (no React, no DOM): what each step of the player
// shows, op owners, approval blockers, roll-up rows. Tested in tests/asm.test.ts.

import type { AsmOp, AssemblyView, CheckResult, Kit, Scene, SceneInstance, SceneStep } from "./types.ts";

/** Which sub-assembly each op builds: the parent of the first line it consumes, else of a
 * line it works on, else the op before's (the root for the first). */
export function opOwners(v: Pick<AssemblyView, "mbom" | "operations">): Map<number, string> {
  const parent = new Map(v.mbom.lines.map((l) => [l.id, l.parent]));
  const out = new Map<number, string>();
  let last = v.mbom.root;
  for (const op of [...v.operations].sort((a, b) => a.seq - b.seq)) {
    const ln = op.consumes.map((c) => parent.get(c.line)).find((p) => p) ?? op.works_on.map((w) => parent.get(w)).find((p) => p);
    last = ln ?? last;
    out.set(op.seq, last);
  }
  return out;
}

/** Instance-id prefix of the first occurrence of an assembly ("" for the root). */
export function ownerPrefix(v: Pick<AssemblyView, "mbom">, owner: string, instances: SceneInstance[]): string {
  if (owner === v.mbom.root) return "";
  const lines = new Set(v.mbom.lines.filter((l) => l.child === owner).map((l) => l.id));
  for (const inst of instances) {
    const parts = inst.id.split("/");
    for (let k = 0; k < parts.length - 1; k++) if (lines.has(parts[k])) return parts.slice(0, k + 1).join("/") + "/";
  }
  return "";
}

export type PieceState = "done" | "new" | "worked";

export interface StepView {
  seq: number;
  owner: string;
  /** instance id -> how it is drawn at this step; instances not listed are hidden */
  pieces: Map<string, PieceState>;
  /** the fixtures active at the step (listed, or carried from the op before) */
  fixtures: string[];
  /** product -> shop rotation (3 x 3 row-major) and its name */
  rotation: number[];
  orientation: string;
  orientationLabel: string;
  /** line -> what holds it when it goes in; line -> why nothing does */
  supportedBy: Record<string, string[]>;
  unsupported: Record<string, string>;
  restsOn: string[];
}

const IDENTITY3 = [1, 0, 0, 0, 1, 0, 0, 0, 1];

/** What the player shows at op ``seq``: the sub-assembly the op builds (its first occurrence),
 * parts fitted earlier grey, parts added now coloured, parts worked on amber. */
export function stepView(v: Pick<AssemblyView, "mbom" | "operations">, scene: Scene, seq: number): StepView {
  const owners = opOwners(v);
  const owner = owners.get(seq) ?? v.mbom.root;
  const prefix = ownerPrefix(v, owner, scene.instances);
  const op = v.operations.find((o) => o.seq === seq);
  const works = new Set(op?.works_on ?? []);
  // a finished sub-assembly consumed here goes in now, as one piece: it is new at this op too
  const consumed = new Set((op?.consumes ?? []).map((c) => c.line));
  const pieces = new Map<string, PieceState>();
  for (const inst of scene.instances) {
    if (inst.step == null || inst.step > seq) continue;
    if (prefix && !inst.id.startsWith(prefix)) continue;
    if (inst.step === seq || inst.id.split("/").some((x) => consumed.has(x))) pieces.set(inst.id, "new");
    else pieces.set(inst.id, works.has(inst.line) || inst.id.split("/").some((x) => works.has(x)) ? "worked" : "done");
  }
  const sup = scene.support?.ops[String(seq)];
  return {
    seq, owner, pieces, fixtures: sup?.fixtures ?? op?.fixtures ?? [],
    rotation: sup?.rotation ?? IDENTITY3, orientation: sup?.orientation ?? "upright",
    orientationLabel: sup?.orientation_label ?? "Upright", supportedBy: sup?.supported_by ?? {},
    unsupported: sup?.unsupported ?? {}, restsOn: sup?.rests_on ?? [],
  };
}

/** The finished pieces of a sub-assembly (for framing the camera on it). */
export function ownerPieces(v: Pick<AssemblyView, "mbom">, scene: Scene, owner: string): SceneInstance[] {
  const prefix = ownerPrefix(v, owner, scene.instances);
  return scene.instances.filter((i) => !prefix || i.id.startsWith(prefix));
}

/** line id -> the op that consumes it (first one; consumables may split). */
export function consumedBy(ops: AsmOp[]): Map<string, number> {
  const out = new Map<string, number>();
  for (const op of ops) for (const c of op.consumes) if (!out.has(c.line)) out.set(c.line, op.seq);
  return out;
}

export function blocking(checks: CheckResult[]): CheckResult[] {
  return checks.filter((c) => !c.ok && c.mode !== "warn" && !c.waived && (c.severity === "critical" || c.severity === "major"));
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
  return op.setup_min + op.fixed_min + op.fit_min_per_part * parts;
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
  if (ip.plus != null && ip.minus != null && ip.plus === ip.minus) return `${ip.nominal} ± ${ip.plus}${u}`;
  return `${ip.nominal} +${ip.plus ?? 0} / -${ip.minus ?? 0}${u}`;
}

export function money(n: number): string {
  return n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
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
    .map(([k, x]) => `${k.replace(/_/g, " ")}: ${show(x)}`).join(" · ");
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
