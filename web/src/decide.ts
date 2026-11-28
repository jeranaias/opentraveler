import type { Draft } from "./types";
import { countFlags, draftConfirmations } from "./flags";

/** What the engineer has to decide for a flag, from its reasons. First matching rule wins,
 * so the rules run from the most specific to the most general. */
const LINE_RULES: [RegExp, string][] = [
  [/material unknown/i, "Answer the material on the Questions tab; the times follow from it."],
  [/lot quantity unknown|lot size/i, "Answer the lot size on the Questions tab; setup and sampling follow from it."],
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

export interface ReviewSummary {
  lines: number;
  ready: number;
  /** flagged lines, the drawing and open questions */
  decisions: number;
  general: number;
  other: number;
  text: string;
}

/** "24 ready · 2 need a decision · 1 general-tolerance confirmation". */
export function reviewSummary(d: Draft): ReviewSummary {
  const f = countFlags(d);
  const lines = d.routing.operations.length + d.inspection.characteristics.length + 1;
  const flagged = f.ops + f.chars + f.drawing;
  const ready = lines - flagged;
  const decisions = flagged + f.questions;
  const conf = draftConfirmations(d);
  const general = conf.filter(isGeneralConfirmation).length;
  const other = conf.length - general;
  const pl = (n: number, s: string) => `${n} ${s}${n === 1 ? "" : "s"}`;
  const parts = [`${ready} ready`];
  if (decisions) parts.push(`${decisions} need${decisions === 1 ? "s" : ""} a decision`);
  if (general) parts.push(pl(general, "general-tolerance confirmation"));
  if (other) parts.push(pl(other, "draft confirmation"));
  return { lines, ready, decisions, general, other, text: parts.join(" · ") };
}
