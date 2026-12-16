import type { Draft, Merge } from "./types";

export type LineRef = { kind: "op"; seq: number } | { kind: "char"; id: string };

export const lineKey = (l: LineRef) => (l.kind === "op" ? `op:${l.seq}` : `char:${l.id}`);

/** Flagged review lines, in review order: routing first, then inspection. */
export function flaggedLines(d: Draft): LineRef[] {
  const out: LineRef[] = [];
  const merged = new Set(pendingMerges(d).map((m) => m.ref));
  for (const op of d.routing.operations)
    if (!op.confidence.ready || merged.has(`op:${op.seq}`)) out.push({ kind: "op", seq: op.seq });
  for (const c of d.inspection.characteristics)
    if (!c.confidence.ready || merged.has(`char:${c.id}`)) out.push({ kind: "char", id: c.id });
  return out;
}

/** Draft-level decisions the approver confirms once: routing first, then inspection.
 * Refs are `confirm:<index>`. Mirrors draft_confirmations in service.py. */
export function draftConfirmations(d: Draft): string[] {
  return [...(d.routing.confirmations ?? []), ...(d.inspection.confirmations ?? [])];
}

/** A confirmation confirmed before approval (on its own, in bulk or by a review rule). */
export interface ConfirmedConfirmation { kind: "confirmation"; text: string; by: string; at: string; reason?: string; rule?: string }

/** text -> the edit that confirmed it. Mirrors confirmed_confirmations in service.py. */
export function confirmedConfirmations(d: Draft): Map<string, ConfirmedConfirmation> {
  const out = new Map<string, ConfirmedConfirmation>();
  for (const e of (d.edits ?? []) as unknown as ConfirmedConfirmation[]) if (e && e.kind === "confirmation") out.set(e.text, e);
  return out;
}

/** [index, text] of the confirmations still to confirm; the index is the `confirm:<i>` ref.
 * Tracks per-text edit counts so duplicate confirmation prompts require separate edits (unless indexed). */
export function openConfirmations(d: Draft): [number, string][] {
  const edits = (d.edits ?? []) as unknown as (ConfirmedConfirmation & { index?: number })[];
  const byIdx = new Set<number>();
  const byText = new Map<string, number>();
  for (const e of edits) {
    if (!e || e.kind !== "confirmation") continue;
    if (typeof e.index === "number") byIdx.add(e.index);
    else if (typeof e.text === "string") byText.set(e.text, (byText.get(e.text) ?? 0) + 1);
  }
  const used = new Map<string, number>();
  return draftConfirmations(d)
    .map((c, i): [number, string] => [i, c])
    .filter(([i, c]) => {
      if (byIdx.has(i)) return false;
      const avail = byText.get(c) ?? 0;
      const seen = used.get(c) ?? 0;
      if (seen < avail) { used.set(c, seen + 1); return false; }
      return true;
    });
}

/** The engineer attached the shop's own drawing PDF (or gate reports attached): it replaces the generated sheet. */
export const hasOwnDrawing = (d: Draft) => !!(d.part?.drawing_pdf || d.drawing_gate?.attached);

/** Geometry and route questions: no part field answers them, a reviewer answers with a reason
 * (POST /drafts/{id}/questions/{i}/answer). Note: callers rendering UI must check isShopQuestion(q)
 * first because 'No work center for ...' questions belong on the Shop page unless reasoned. */
export const reasonedQuestion = (q: string) =>
  /^(geometry:|the part may not be one machined body|no work center for )/i.test(q.trim());

/** Questions answered with a reason, by their text (kept in the edits, as the API does). */
export function answeredQuestions(d: Draft): Map<string, { by?: string; at?: string; reason?: string }> {
  const m = new Map<string, { by?: string; at?: string; reason?: string }>();
  for (const e of d.edits ?? []) if (e && e.kind === "question_answer" && typeof e.text === "string") m.set(e.text, e as never);
  return m;
}

/** Routing questions still open: [index into routing.questions, text]. */
export function openQuestions(d: Draft): [number, string][] {
  const edits = (d.edits ?? []) as unknown as { kind?: string; text?: string; index?: number }[];
  const byIdx = new Set<number>();
  const byText = new Map<string, number>();
  for (const e of edits) {
    if (!e || e.kind !== "question_answer") continue;
    if (typeof e.index === "number") byIdx.add(e.index);
    else if (typeof e.text === "string") byText.set(e.text, (byText.get(e.text) ?? 0) + 1);
  }
  const used = new Map<string, number>();
  return (d.routing.questions ?? [])
    .map((q, i): [number, string] => [i, q])
    .filter(([i, q]) => {
      if (byIdx.has(i)) return false;
      const avail = byText.get(q) ?? 0;
      const seen = used.get(q) ?? 0;
      if (seen < avail) { used.set(q, seen + 1); return false; }
      return true;
    });
}

export function countFlags(d: Draft) {
  const ops = (d.routing.operations ?? []).filter((o) => !o.confidence.ready).length;
  const chars = (d.inspection.characteristics ?? []).filter((c) => !c.confidence.ready).length;
  const drawing = d.drawing.confidence.ready || hasOwnDrawing(d) ? 0 : 1;
  const questions = openQuestions(d).length;
  const confirmations = openConfirmations(d).length;
  return { ops, chars, drawing, questions, confirmations, total: ops + chars + drawing + confirmations + questions };
}

export type PrintSpecField = "orientation" | "load_direction" | "design_load_n" | "infill_pct";
export type AnswerField = "material" | "quantity" | "finish" | "description" | "revision" | PrintSpecField;
export const PRINT_SPEC_FIELDS: PrintSpecField[] = ["orientation", "load_direction", "design_load_n", "infill_pct"];
export const PRINT_ORIENTATIONS = ["+z", "-z", "+x", "-x", "+y", "-y"] as const;
export const LOAD_DIRECTIONS = ["x", "y", "z", "+x", "-x", "+y", "-y", "+z", "-z"] as const;

export const ANSWER_FIELDS: { value: AnswerField; label: string }[] = [
  { value: "material", label: "Material" },
  { value: "quantity", label: "Lot size" },
  { value: "finish", label: "Finish" },
  { value: "description", label: "Description" },
  { value: "revision", label: "Revision" },
  { value: "orientation", label: "Build orientation" },
  { value: "load_direction", label: "Load direction" },
  { value: "design_load_n", label: "Design load (N)" },
  { value: "infill_pct", label: "Infill (%)" },
];

export function isPrintSpecField(f: string | undefined | null): f is PrintSpecField {
  return f === "orientation" || f === "load_direction" || f === "design_load_n" || f === "infill_pct";
}

export function isPrintSpecQuestion(q: string): boolean {
  return isPrintSpecField(questionField(q));
}

/** A question only a shop change answers (a work center to add): it gets the Shop link, not a text box. */
export function isShopQuestion(q: string): boolean {
  return /^no (outside-processing )?work center for/i.test(q.trim());
}

/** The answer box's hint for a question: what to type, in the words the question uses. */
export function answerPlaceholder(q: string, field: AnswerField, family?: string | null): string {
  const s = q.toLowerCase();
  if (field === "quantity") return "Lot size, pcs";
  if (field === "finish") return /routes no|not specified/.test(s) ? "Finish, or 'none'" : "Finish as routed, e.g. clear anodize";
  if (field === "revision") return "Revision letter";
  if (field === "description") return "Part description";
  if (field === "orientation") return "Axis pointing up on plate (+z, -z, +x, -x, +y, -y)";
  if (field === "load_direction") return "Primary load axis (X, Y, Z)";
  if (field === "design_load_n") return "Design load in newtons, e.g. 250";
  if (field === "infill_pct") return "Infill percentage (0–100)";
  if (family && family !== "machined") return "Material as the shop names it (sheet, laminate or print material)";
  const m = s.match(/choose (?:the material|one of) \(?([^).]+)/);
  if (m) { const first = m[1].split(",")[0].trim(); if (first) return `Material, e.g. ${first.toUpperCase()}`; }
  return "Material as the shop names it";
}

/** Best guess of which part field answers a routing question. */
export function questionField(q: string): AnswerField {
  const s = q.toLowerCase();
  if (/build orientation|up on the plate|z-tension|re-orient/.test(s)) return "orientation";
  if (/load direction|main load direction/.test(s)) return "load_direction";
  if (/design load|proof load|load \(n\)/.test(s)) return "design_load_n";
  if (/\binfill\b/.test(s)) return "infill_pct";
  if (/lot size|quantity|qty|batch/.test(s)) return "quantity";
  if (/finish|anodi|plating|coat|paint/.test(s)) return "finish";
  if (/revision|\brev\b/.test(s)) return "revision";
  if (/description/.test(s)) return "description";
  return "material";
}

/** Re-draft merges still waiting for the engineer (the API's `merges`, else from edits). */
export function pendingMerges(d: Draft): Merge[] {
  if (d.merges) return d.merges;
  return ((d.edits ?? []) as unknown as Merge[]).filter((e) => e && e.kind === "merge" && !e.resolved);
}

export function mergesFor(d: Draft, ref: string): Merge[] {
  return pendingMerges(d).filter((m) => m.ref === ref);
}

/** Critical (or print-required) lines and the drawing cannot be bulk-accepted:
 * each needs its own confirmation and reason. Mirrors needs_line_confirmation in service.py. */
export function needsConfirm(d: Draft, ref: string): boolean {
  const fallback = (): boolean => {
    if (ref === "drawing" || ref.startsWith("confirm:")) return true;
    if (ref.startsWith("char:")) {
      const c = d.inspection.characteristics.find((x) => `char:${x.id}` === ref);
      return !!c?.critical || !!(c as unknown as { print_required?: boolean })?.print_required;
    }
    if (ref.startsWith("op:")) {
      const o = d.routing.operations.find((x) => `op:${x.seq}` === ref);
      return !!(o as unknown as { print_required?: boolean })?.print_required;
    }
    return false;
  };
  const f = (Array.isArray(d.flags) ? d.flags : []).find((x) => x.ref === ref);
  if (f) return f.confirm_each === true || fallback();
  return fallback();
}

/** Flag refs the API accepts at approval: confirm:<i>, op:<seq>, char:<id>, drawing.
 * Lines with an open merge are left out: the engineer keeps one value first. */
export function acceptableRefs(d: Draft): string[] {
  const merged = new Set(pendingMerges(d).map((m) => m.ref));
  const refs = openConfirmations(d).map(([i]) => `confirm:${i}`);
  refs.push(...flaggedLines(d).map(lineKey).filter((r) => !merged.has(r)));
  if (!d.drawing.confidence.ready && !hasOwnDrawing(d)) refs.push("drawing");
  return refs;
}

/** A short label for a ref, for dialogs and lists. */
export function refLabel(d: Draft, ref: string): string {
  if (ref === "drawing") return "Drawing";
  if (ref.startsWith("confirm:")) return draftConfirmations(d)[Number(ref.slice(8))] ?? ref;
  if (ref.startsWith("op:")) {
    const o = d.routing.operations.find((x) => `op:${x.seq}` === ref);
    return o ? `Op ${o.seq} ${o.description}` : ref;
  }
  const c = d.inspection.characteristics.find((x) => `char:${x.id}` === ref);
  return c ? `${c.id} ${c.label ?? c.description}` : ref;
}

/** Reasons the engineer can pick with one key; the last reason typed comes first. */
export const QUICK_REASONS = [
  "Checked against the print",
  "Matches shop standard",
  "Verified with the programmer",
  "First article will confirm",
];
let lastReason = "";
try { lastReason = localStorage.getItem("mfgr.lastReason") ?? ""; } catch { /* storage blocked */ }
export function rememberReason(r: string) {
  lastReason = r.trim();
  try { localStorage.setItem("mfgr.lastReason", lastReason); } catch { /* storage blocked */ }
}
export function recentReason(): string { return lastReason; }
export const MIN_REASON = 3;
export const MIN_WAIVER_REASON = 20;
export const reasonOk = (r: string | null | undefined) => (r ?? "").trim().length >= MIN_REASON;
export const waiverReasonOk = (r: string | null | undefined) => (r ?? "").trim().length >= MIN_WAIVER_REASON;

/** Face ids to highlight for a selected line. */
export function facesFor(d: Draft, l: LineRef | null): number[] {
  if (!l) return [];
  const byId = new Map(d.geometry.features.map((f) => [f.id, f]));
  let fids: string[] = [];
  if (l.kind === "op") {
    const op = d.routing.operations.find((o) => o.seq === l.seq);
    fids = op?.feature_ids ?? [];
  } else {
    const c = d.inspection.characteristics.find((x) => x.id === l.id);
    fids = c?.feature_id ? [c.feature_id] : [];
  }
  return fids.flatMap((id) => byId.get(id)?.face_ids ?? []);
}

/** Why `user` may not approve this revision under independent approval, or null. */
export function independenceBlock(d: Draft, user: string | null | undefined): string | null {
  if (!d.independent_approval) return null;
  const actor = (user ?? "").trim();
  if (!actor) return "Independent approval is required: signer identity is unknown.";
  if (!Array.isArray(d.authors)) {
    return "Independent approval is required: revision author record is unavailable.";
  }
  if (!d.authors.includes(actor)) return null;
  return `Independent approval is required: ${actor} edited, confirmed or answered in this revision. Another approver must approve it.`;
}
