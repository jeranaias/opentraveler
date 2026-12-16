import type { CheckerVerdict, Decisions, Draft, DrawingGate } from "./types";
import { hasOwnDrawing, openConfirmations, openQuestions, pendingMerges, questionField } from "./flags";

/** What the engineer has to decide for a flag, from its reasons. First matching rule wins,
 * so the rules run from the most specific to the most general. */
const LINE_RULES: [RegExp, string][] = [
  [/material unknown/i, "Answer the material on the Part tab; the times follow from it."],
  [/lot quantity unknown|lot size/i, "Answer the lot size on the Part tab; setup and sampling follow from it."],
  [/weldment|multi-body/i, "Route it as a weldment (cut, fit, weld, finish) or as one machined part."],
  [/finish .* not routed/i, "Add the finish operation (in house or outside), or take the finish off the part."],
  [/outside processing/i, "Purchasing confirms the supplier, price and lead time."],
  [/soft jaws|fixture|holds the part/i, "Choose the workholding for this operation."],
  [/no similar past part|history model disagree/i, "Check the times against how your shop runs this kind of work."],
  [/time understated|incomplete/i, "Check the time: the feature size behind it is incomplete."],
  [/general tolerance/i, "The print's own tolerance, or the general tolerance block."],
  [/datum reference frame|plus\/minus dimensions|datum/i, "Confirm the datums against the print, or add them under Print requirements."],
  [/geometric tolerance from the print/i, "Attach this tolerance to its feature and datums."],
  [/not a design (dimension|value)|more than \d+ decimals/i, "Give the design value; the model value is not one."],
  [/gusset/i, "Check the fit-up against the weld symbols."],
  [/no routing operation makes/i, "Pick the operation that makes this feature."],
  [/not located on a model feature/i, "Pick the feature this print requirement belongs to."],
  [/no gauge meets/i, "Pick the gauge; none meets the accuracy rule without a measurement study."],
  [/profile of a surface/i, "Check the profile tolerance against the print."],
  [/matches no dimension/i, "Dimension it on a view, or keep it as a note."],
  [/same value with different tolerances/i, "Pick the tolerance that is right; the two lines disagree."],
  [/hidden/i, "Add a section view, or keep the hidden-line dimension."],
  [/sampling/i, "Check the sampling plan for this lot."],
];

export function lineDecision(reasons: string[]): string {
  for (const [re, text] of LINE_RULES) if (reasons.some((r) => re.test(r))) return text;
  return "Confirm the line as drafted, or edit it.";
}

export const isGeneralConfirmation = (text: string) => /general toleranc/i.test(text);

/** What the approver decides for one draft-level confirmation. */
export function confirmationDecision(text: string): string {
  if (isGeneralConfirmation(text)) return "Check that the print's general tolerance block (title block) is the one these lines use.";
  if (/history|times?\b|estimate/i.test(text)) return "Check the times against how your shop runs this kind of part.";
  if (/plus\/minus|±|location|datum/i.test(text)) return "Check that the print locates these features by ± dimensions, not position tolerances.";
  if (/sampl|aql|first article/i.test(text)) return "Check the sampling plan suits this lot.";
  return "Confirm this holds for the whole draft.";
}

/** Characteristics on the general tolerance block: ready, covered by one confirmation. */
export const generalLines = (d: Draft) => d.inspection.characteristics.filter((c) => c.source === "general");

/** Draft-level facts, no decision (routing first, then inspection). */
export const draftNotes = (d: Draft) => [...(d.routing.notes ?? []), ...(d.inspection.notes ?? [])];

/** True when a flag reason is caused by the open question (answering it re-drafts that line).
 * Mirrors question_covers in src/mfgr/api/service.py. */
export function questionCovers(q: string, reason: string): boolean {
  const r = reason.toLowerCase();
  const field = questionField(q);
  if (field === "quantity") return r.includes("lot quantity unknown") || r.includes("lot size");
  if (field === "material") return r.includes("material unknown") || /material .* not in the shop/.test(r);
  if (field === "finish") {
    const names = [...q.matchAll(/'([^']+)'/g)].map((m) => m[1].toLowerCase());
    if (names.length) return names.some((n) => r.includes(`'${n}'`));
    return /finish .* not routed/.test(r);
  }
  return false;
}

/** (ref, reasons) for every line that needs a decision, in review order. */
function flaggedWithReasons(d: Draft): [string, string[]][] {
  const merged = new Set(pendingMerges(d).map((m) => m.ref));
  const out: [string, string[]][] = [];
  for (const o of d.routing.operations) if (!o.confidence.ready || merged.has(`op:${o.seq}`)) out.push([`op:${o.seq}`, o.confidence.reasons]);
  for (const c of d.inspection.characteristics) if (!c.confidence.ready || merged.has(`char:${c.id}`)) out.push([`char:${c.id}`, c.confidence.reasons]);
  if (!d.drawing.confidence.ready && !hasOwnDrawing(d)) out.push(["drawing", d.drawing.confidence.reasons]);
  return out;
}

/** Distinct decisions left: each open question (with the lines answering it clears), each flagged
 * line no question explains, and each draft confirmation. The API's `decisions` when it sends them,
 * else computed the same way (open_decisions in src/mfgr/api/service.py). */
export function openDecisions(d: Draft): Decisions {
  if (d.decisions) return d.decisions;
  const lines = flaggedWithReasons(d);
  const absorbed = new Set<string>();
  const questions = openQuestions(d).map(([index, q]) => {
    const clears = lines.filter(([, rs]) => rs.length > 0 && rs.every((r) => questionCovers(q, r))).map(([ref]) => ref);
    const touches = lines.filter(([ref, rs]) => !clears.includes(ref) && rs.some((r) => questionCovers(q, r))).map(([ref]) => ref);
    clears.forEach((r) => absorbed.add(r));
    touches.forEach((r) => absorbed.add(r));
    return { index, text: q, clears, touches };
  });
  const rest = lines.map(([ref]) => ref).filter((r) => !absorbed.has(r));
  const confirmations = openConfirmations(d).length;
  return { questions, lines: rest, confirmations, flagged: lines.length, count: questions.length + rest.length + confirmations };
}

/** The drawing gate as the API reports it, or worked out from the draft (mock, older API). */
export function drawingGate(d: Draft): DrawingGate {
  if (d.drawing_gate) return d.drawing_gate;
  return {
    checks_failed: Object.entries(d.drawing.checks ?? {}).filter(([, v]) => !v).map(([k]) => k).sort(),
    checker: d.drawing_checker ?? { ok: null, error: "not checked" },
    attached: d.part.drawing_pdf ? d.part.drawing_pdf.split(/[\\/]/).pop() ?? null : null,
  };
}

/** True only when a generated drawing exists, checks actually ran, and zero checks or critical/major checker findings failed. */
export function drawingChecksPassed(d: Draft): boolean {
  const hasFile = !!(d.drawing.svg_path || d.assets?.svg);
  if (!hasFile) return false;
  const g = drawingGate(d);
  const checkEntries = Object.keys(d.drawing.checks ?? {});
  if (!d.drawing_gate && checkEntries.length === 0) return false;
  if (g.checks_failed.length > 0) return false;
  if (g.checker.ok !== true) return false;
  if (((g.checker.critical ?? 0) + (g.checker.major ?? 0)) > 0) return false;
  return !!d.drawing.confidence.ready;
}

/** The generated sheet cannot be released as it is (its own checks or the checker gate), and no
 * shop drawing replaces it: the approver releases without it or attaches the shop's own PDF. */
export function drawingNotReady(d: Draft): boolean {
  const g = drawingGate(d);
  if (g.attached || hasOwnDrawing(d)) return false;
  const sevFail = ((g.checker.critical ?? 0) + (g.checker.major ?? 0)) > 0;
  const missingFile = !d.drawing.svg_path && !d.assets?.svg && d.drawing.required !== false;
  return missingFile || sevFail || g.checks_failed.length > 0 || g.checker.ok !== true || !d.drawing.confidence.ready;
}

/** "Drawing checks failed: all characteristics dimensioned, no overlaps" or null. */
export function drawingBlock(g: DrawingGate): string | null {
  return g.checks_failed.length ? `Drawing checks failed: ${g.checks_failed.map((k) => k.replace(/_/g, " ")).join(", ")}` : null;
}

/** What the checker found on the sheet, in words: "1 critical, 2 major, 0 minor" or why it did not run. */
export function checkerText(c: CheckerVerdict): string {
  if ((c.ok === null || c.ok === undefined) && c.pending) return "checking the sheet…";
  if (c.ok === null || c.ok === undefined) return c.error ? `not checked (${c.error})` : "not checked";
  return `${c.critical ?? 0} critical, ${c.major ?? 0} major, ${c.minor ?? 0} minor`;
}

// a question that only an added operation (or a corrected finish) closes; mirrors service.manual_op_question
const MANUAL_OP = /not a process this shop routes|add the operation manually|add it as an outside operation/i;

export function manualOpProcesses(q: string): string[] {
  if (!MANUAL_OP.test(q)) return [];
  return [...q.matchAll(/'([^']+)'/g)].map((m) => m[1].trim()).filter(Boolean);
}

export function manualOpQuestion(q: string): string | null {
  return manualOpProcesses(q)[0] ?? null;
}

export function hasOperationFor(d: Draft, process: string): boolean {
  const want = process.toLowerCase().trim();
  if (!want) return false;
  const words = (want.match(/[a-z0-9]+/g) ?? []).filter((w) => w.length > 3);
  return d.routing.operations.some((o) => {
    const pid = (o.process_id ?? "").toLowerCase().trim();
    const text = `${o.description} ${pid}`.toLowerCase();
    return pid === want || text.includes(want) || (words.length > 0 && words.every((w) => text.includes(w)));
  });
}

/** Processes open questions ask for that the routing still has no operation for. */
export function missingOperations(d: Draft): string[] {
  if (d.missing_operations) return d.missing_operations;
  return (d.routing.questions ?? [])
    .flatMap(manualOpProcesses)
    .filter((p) => !hasOperationFor(d, p));
}

/** One stop of "Next decision": questions first (an answer re-drafts), then lines in review order. */
export type DecisionStep = { kind: "question"; index: number; key: string } | { kind: "line"; ref: string; key: string };

export function decisionSteps(dec: Decisions): DecisionStep[] {
  return [
    ...dec.questions.map((q): DecisionStep => ({ kind: "question", index: q.index, key: `question:${q.index}` })),
    ...dec.lines.map((ref): DecisionStep => ({ kind: "line", ref, key: ref })),
  ];
}

export interface ReviewSummary {
  lines: number;
  ready: number;
  /** open questions plus flagged lines no question explains (and the drawing) */
  decisions: number;
  general: number;
  other: number;
  /** the drawing's own checks that failed (approval is blocked) */
  checksFailed: number;
  /** the sheet has not passed the checker gate (approval needs "release without drawing") */
  checkerUnmet: boolean;
  text: string;
}

/** "24 ready · 2 need a decision · 1 general-tolerance confirmation". */
export function reviewSummary(d: Draft): ReviewSummary {
  const dec = openDecisions(d);
  const lines = d.routing.operations.length + d.inspection.characteristics.length + (hasOwnDrawing(d) ? 0 : 1);
  const ready = Math.max(0, Math.min(lines, lines - dec.flagged));
  // a question that clears several lines is one decision
  const decisions = dec.questions.length + dec.lines.length;
  const conf = openConfirmations(d).map(([, c]) => c);
  const general = conf.filter(isGeneralConfirmation).length;
  const other = conf.length - general;
  const gate = drawingGate(d);
  const own = !!gate.attached || hasOwnDrawing(d);
  const checksFailed = own ? 0 : gate.checks_failed.length;
  const checkerUnmet = !own && !checksFailed && drawingNotReady(d);
  const missingSheet = !d.drawing.svg_path && !d.assets?.svg && d.drawing.required !== false;
  const pl = (n: number, s: string) => `${n} ${s}${n === 1 ? "" : "s"}`;
  const parts = [`${ready} ready`];
  if (decisions) parts.push(`${decisions} need${decisions === 1 ? "s" : ""} a decision`);
  if (general) parts.push(pl(general, "general-tolerance confirmation"));
  if (other) parts.push(pl(other, "draft confirmation"));
  if (checksFailed) parts.push(`${pl(checksFailed, "drawing check")} failed`);
  else if (checkerUnmet) {
    parts.push(
      missingSheet
        ? "drawing not generated"
        : gate.checker.pending
          ? "checking the sheet…"
          : gate.checker.ok !== true
            ? "drawing not passed by the checker"
            : "drawing gate unmet",
    );
  }
  return { lines, ready, decisions, general, other, checksFailed, checkerUnmet, text: parts.join(" · ") };
}
