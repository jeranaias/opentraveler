// The part's "To decide" list: every open decision as one card, in shop language, with the
// control that resolves it. Built from the draft view alone (the mock and the API alike).

import type { Characteristic, Draft, Operation } from "./types";
import { draftNotes } from "./decide";
import { drawingGate, drawingNotReady, isGeneralConfirmation, missingOperations, openDecisions } from "./decide";
import { flagFixes, questionFix, type ShopFix } from "./shopTypes";
import { isPrintSpecField, isShopQuestion, mergesFor, openConfirmations, questionField } from "./flags";
import { fmtTol } from "./format";

export type CardKind =
  | "question" | "general" | "locations" | "weld" | "confirmation"
  | "times" | "workholding" | "purchasing" | "op"
  | "value" | "print_feature" | "gauge" | "profile" | "char"
  | "merge" | "missing_op" | "drawing";

/** What the card's controls do. */
export interface Card {
  key: string;
  kind: CardKind;
  /** the API ref it resolves: question:<i>, confirm:<i>, op:<seq>, char:<id>, drawing */
  ref: string;
  /** what it is about, short: "Op 40 Mill", "Balloon 12" */
  subject: string;
  /** the question, one line */
  title: string;
  /** why it is asked, one line */
  why: string;
  /** the draft's own words, shown on "More" */
  detail: string[];
  /** a fix in the shop data, when that is where the answer lives */
  shop: ShopFix | null;
  /** option buttons that confirm with that choice as the reason */
  options?: string[];
  /** numbers the card edits in place */
  op?: Operation;
  char?: Characteristic;
  /** for a question: the part field it answers */
  field?: string;
  /** lines answering this question re-drafts */
  clears?: number;
  /** for "Name datums": the draft's suggested datums */
  datums?: string;
  /** for the drawing card: what is wrong with the generated sheet, in plain words */
  problems?: string[];
  /** for the drawing card: what the engineer has to tell us (a tap-drill size, ...) */
  asks?: string[];
}

const pl = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const first = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
const fmt = (n: number) => (Math.abs(n - Math.round(n)) < 1e-9 ? String(Math.round(n)) : String(Math.round(n * 1000) / 1000));

/** The shop page link for a section, when the API sent none (the mock, older APIs). */
function shopLink(section: ShopFix["section"], label: string, row: string | null = null): ShopFix {
  const q = row ? `?row=${encodeURIComponent(row)}` : "";
  return { section, row, action: "edit", field: null, label, href: `#/shop/${section}${q}`, prefill: null };
}

export const charName = (c: Characteristic) => c.label || c.description;

const balloonMapCache = new WeakMap<Draft, Map<string, number>>();

/** Balloon number of a characteristic on the sheet, or null (O(1) via memoized draft index). */
export function balloonOf(d: Draft, id: string): number | null {
  let map = balloonMapCache.get(d);
  if (!map) {
    map = new Map<string, number>();
    for (const x of d.drawing?.dimensions ?? []) {
      if (x.balloon != null && x.characteristic_id && !map.has(x.characteristic_id)) map.set(x.characteristic_id, x.balloon);
    }
    balloonMapCache.set(d, map);
  }
  return map.get(id) ?? null;
}

function opSubject(o: Operation) {
  return `Op ${o.seq} · ${o.description}`;
}

function charSubject(d: Draft, c: Characteristic) {
  const b = balloonOf(d, c.id);
  return b != null ? `Balloon ${b}` : c.id;
}

// ---------- confirmations ----------

function confirmationCard(d: Draft, i: number, text: string): Card {
  const ref = `confirm:${i}`;
  const fixes = flagFixes(d, ref);
  if (isGeneralConfirmation(text)) {
    const n = Number(/applies to (\d+) line/i.exec(text)?.[1] ?? 0);
    const std = /title block \/ ([^)]+)\)/i.exec(text)?.[1]?.trim() ?? "the title block";
    return {
      key: ref, kind: "general", ref, subject: "General tolerances",
      title: `${n ? pl(n, "dimension") : "Dimensions"} have no tolerance on the print and will use your title-block tolerances (${std}).`,
      why: "Every dimension without its own tolerance takes the shop's general tolerance block.",
      detail: [text], shop: fixes[0] ?? shopLink("drafting", "Change in Shop"),
    };
  }
  const loc = /(\d+) location\(s\) are drafted as plus\/minus/i.exec(text);
  if (loc) {
    const sug = /suggested datums: ([^)]*)\)/i.exec(text)?.[1]?.trim() ?? "";
    return {
      key: ref, kind: "locations", ref, subject: "Locations",
      title: `${pl(Number(loc[1]), "location")} ${Number(loc[1]) === 1 ? "is" : "are"} dimensioned ± from the part edges because the print names no datums.`,
      why: sug && sug !== "none" ? `Name the print's datums to get position tolerances instead. Suggested: ${sug}.`
        : "Name the print's datums to get position tolerances instead.",
      detail: [text], shop: null, datums: sug && sug !== "none" ? sug : "",
    };
  }
  if (/^weldment/i.test(text)) {
    return {
      key: ref, kind: "weld", ref, subject: "Weld procedure",
      title: "The route is cut, fit-up and weld from the plates and beads found in the model. Is that how you build it?",
      why: "Confirm the weld procedure (WPS), welder qualification and weld sizes against the print.",
      detail: [text], shop: fixes[0] ?? null,
    };
  }
  if (/\b(setup|cycle|run) time\b|time estimate|no (?:similar past|history)/i.test(text)) {
    return { key: ref, kind: "confirmation", ref, subject: "Times", title: firstSentence(text),
      why: "Check the times against how your shop runs this kind of part.", detail: [text], shop: fixes[0] ?? shopLink("time_history", "Time history in Shop") };
  }
  return { key: ref, kind: "confirmation", ref, subject: "Whole part", title: firstSentence(text),
    why: "Applies to the whole draft.", detail: [text], shop: fixes[0] ?? null };
}

function firstSentence(t: string) {
  const s = t.split(/(?<=[.:;])\s/)[0];
  return s.length > 140 ? `${s.slice(0, 137)}…` : s;
}

// ---------- operations ----------

const LOT = /lot quantity unknown|lot size/i;
const NO_HIST = /no similar past part at this work center|no history for this work center/i;
const GAP = /disagree by (\d+(?:\.\d+)?)\s*%\s*\(([^)]+)\)/i;
const HOLD = /holds the part on its machined profile/i;
const BUY = /purchasing: choose the supplier for (.+?) and confirm/i;

function opCard(d: Draft, o: Operation, reasons: string[]): Card {
  const ref = `op:${o.seq}`;
  const fixes = flagFixes(d, ref);
  const rs = reasons.filter((r) => !LOT.test(r));
  const buy = rs.map((r) => BUY.exec(r)).find(Boolean);
  if (buy) {
    const proc = buy[1];
    return {
      key: ref, kind: "purchasing", ref, subject: opSubject(o),
      title: `${first(proc)}: which supplier, and what price and lead time?`,
      why: "An outside process: the release needs the supplier, price and lead time. Set them once in Shop for every part.",
      detail: reasons, shop: fixes[0] ?? shopLink("finishes", "Set in Shop"), op: o,
    };
  }
  if (rs.some((r) => HOLD.test(r))) {
    return {
      key: ref, kind: "workholding", ref, subject: opSubject(o),
      title: `How is the part held for op ${o.seq}?`,
      why: "This side sits on an already-machined profile with no parallel flats. The draft assumes soft jaws.",
      detail: reasons, shop: fixes[0] ?? null, op: o,
      options: ["Soft jaws", "Pin fixture through the bores", "Vise on a step block"],
    };
  }
  const gap = rs.map((r) => GAP.exec(r)).find(Boolean);
  if (gap || rs.some((r) => NO_HIST.test(r))) {
    const noHist = rs.some((r) => NO_HIST.test(r));
    return {
      key: ref, kind: "times", ref, subject: opSubject(o),
      title: `Are these times right? Setup ${fmt(o.setup_min)} min, run ${fmt(o.run_min_per_part)} min per part.`,
      why: noHist && gap ? `No similar past part on ${o.work_center_id}, and two estimates differ by ${gap[1]}% (${gap[2]}).`
        : noHist ? `No similar past part on ${o.work_center_id}: the time comes from the machining model, not your history.`
          : `Your past parts and the time model differ by ${gap![1]}% (${gap![2]}).`,
      detail: reasons, shop: fixes[0] ?? null, op: o,
    };
  }
  if (!rs.length && reasons.some((r) => LOT.test(r))) {
    return { key: ref, kind: "times", ref, subject: opSubject(o),
      title: `Are these times right for your lot size? Setup ${fmt(o.setup_min)} min, run ${fmt(o.run_min_per_part)} min per part.`,
      why: "The lot size is not known; setup and fixturing depend on it.", detail: reasons, shop: null, op: o };
  }
  return {
    key: ref, kind: "op", ref, subject: opSubject(o), title: `Check op ${o.seq}: ${first(plain(rs[0] ?? "not marked ready"))}`,
    why: rs.length > 1 ? `${rs.length - 1} more note${rs.length > 2 ? "s" : ""} under More.` : "Confirm it as drafted, or change the times.",
    detail: reasons, shop: fixes[0] ?? null, op: o,
  };
}

// ---------- characteristics ----------

const GAUGE = /no listed gauge reaches (\d+):1 on the ([\d.]+) band \(best ([^,]+), ([\d.]+):1\)/i;
const PRINT_CALL = /print calls for '([^']+)': pick the feature/i;
const NO_MATCH = /print requirement '([^']+)' ([\d.]+) matches no dimension of the model/i;
const BASIC = /basic location of (.+?) from the model is not a round design value/i;
const NOT_DESIGN = /not a (?:clean )?design (?:dimension|value)|more than \d+ decimals/i;
const PROFILE = /outline has angled sides/i;
const PRINT_NOTE = /print note '([^']+)': drafted as (?:a |an )?(.+?); confirm/i;

function charCard(d: Draft, c: Characteristic, reasons: string[]): Card {
  const ref = `char:${c.id}`;
  const fixes = flagFixes(d, ref);
  const name = charName(c);
  const base = { key: ref, ref, subject: charSubject(d, c), detail: reasons, shop: fixes[0] ?? null, char: c };
  const unit = c.unit === "deg" ? "°" : c.unit === "kg" ? "kg" : c.unit === "ea" ? "ea" : c.unit === "in" ? "in" : "mm";
  const g = reasons.map((r) => GAUGE.exec(r)).find(Boolean);
  const nm = reasons.map((r) => NO_MATCH.exec(r)).find(Boolean);
  if (nm) {
    return { ...base, kind: "value",
      title: `${name}: no dimension of the model measures ${nm[2]} ${unit}. What is the design value?`,
      why: "The print gives this value; the model has no face pair at that size. Enter the print value, or keep it as printed." };
  }
  if (reasons.some((r) => NOT_DESIGN.test(r))) {
    return { ...base, kind: "value", title: `${name}: the model measures ${fmt(c.nominal)} ${unit}. What is the design value?`,
      why: "The model value is not a round design number." };
  }
  const bl = reasons.map((r) => BASIC.exec(r)).find(Boolean);
  if (bl) {
    return { ...base, kind: "char", title: `${name}: the hole positions are rounded from the model. Do they match the print?`,
      why: "The model's positions are not round numbers; the drawing shows them rounded.",
      options: ["Positions match the print"] };
  }
  const pc = reasons.map((r) => PRINT_CALL.exec(r)).find(Boolean);
  if (pc) {
    return { ...base, kind: "print_feature", title: `${name}: which face or feature does it apply to?`,
      why: g ? `The print calls for it but does not say where. Also: no gauge in your list is ${g[1]}× finer than the ${g[2]} band.`
        : "The print calls for it but does not say where; the inspector applies it as the print shows.",
      options: ["Applies as the print shows"] };
  }
  if (g) {
    const best = g[3].trim();
    return { ...base, kind: "gauge", title: `${name}: which gauge checks it?`,
      why: `Tolerance band ${g[2]} ${unit}: no gauge in your list is ${g[1]}× finer (best: ${best}, ${g[4]}:1).`,
      options: [`Use ${best}`, "CMM", "Run a gauge study first"] };
  }
  if (reasons.some((r) => PROFILE.test(r))) {
    return { ...base, kind: "profile", title: `${name}: checked as a profile to the CAD model. Is that acceptable?`,
      why: "Angled sides cannot be measured with plain dimensions; placing the profile needs the print's datums." };
  }
  const pn = reasons.map((r) => PRINT_NOTE.exec(r)).find(Boolean);
  if (pn) {
    return { ...base, kind: "char", title: `${name}: drafted from the print note "${pn[1]}". Right feature and datum?`,
      why: `The note became ${pn[2]}.`, options: ["Matches the print"] };
  }
  return { ...base, kind: "char", title: `${name} ${fmtTol(c.plus, c.minus, c.unit)}: ${plain(reasons[0] ?? "check this line")}`,
    why: reasons.length > 1 ? `${reasons.length - 1} more note${reasons.length > 2 ? "s" : ""} under More.` : "Confirm it as drafted, or edit the value." };
}

/** Machine words out: feature ids, "the model's", trailing instructions. */
function plain(r: string) {
  return r.replace(/\bF\d{3}(?:\.\.F\d{3})?\b\s*/g, "").replace(/;\s*(confirm|enter|pick|choose)\b.*$/i, "").trim();
}

// ---------- drawing ----------

const CHECK_WORDS: Record<string, string> = {
  all_characteristics_dimensioned: "some inspection lines are not yet dimensioned on a view",
  no_overlaps: "some text overlaps lines or other text",
  fits_sheet: "the views do not fit the sheet",
  geometry_matches_features: "some features are not drawn where the model has them",
  title_block: "the title block is incomplete",
};

/** The generated sheet's problems in plain words, counted; and what it asks the engineer. */
export function drawingProblems(d: Draft): { problems: string[]; asks: string[] } {
  const gate = drawingGate(d);
  const reasons = d.drawing?.confidence?.reasons ?? [];
  const count = (re: RegExp) => reasons.filter((r) => re.test(r)).length;
  const out: string[] = [];
  const undimensioned = d.inspection.characteristics.filter((c) => !d.drawing.dimensions.some((x) => x.characteristic_id === c.id)).length;
  for (const k of gate.checks_failed) {
    if (k === "all_characteristics_dimensioned" && undimensioned) out.push(`${pl(undimensioned, "dimension")} not yet placed on a view`);
    else if (k === "all_characteristics_dimensioned" && count(/matches no dimension on the drawing/i)) continue; // counted below
    else out.push(first(CHECK_WORDS[k] ?? k.replace(/_/g, " ")));
  }
  const add = (n: number, one: string, many: string) => { if (n) out.push(n === 1 ? one : many.replace("#", String(n))); };
  add(count(/more than \d+ decimals/i), "1 dimension shows a construction value (more than 2 decimals)", "# dimensions show construction values (more than 2 decimals)");
  add(count(/is crossed by|finds no spot clear/i), "1 label is crossed by a line or view", "# labels are crossed by lines or views");
  add(count(/hidden in the .* view/i), "1 hole is dimensioned to hidden lines", "# holes are dimensioned to hidden lines");
  add(count(/matches no dimension on the drawing/i), "1 inspection line is shown as a note, not yet dimensioned on a view", "# inspection lines are shown as notes, not yet dimensioned on a view");
  add(count(/not found in the .* view geometry/i), "1 feature is missing from a view", "# features are missing from a view");
  add(count(/also locates with \+\/- limits/i), "1 feature is located twice (position and ± limits)", "# features are located twice (position and ± limits)");
  add(count(/same value with different tolerances/i), "2 lines give the same value different tolerances", "# pairs of lines give the same value different tolerances");
  add(count(/needs a datum reference; shown as a note/i), "1 geometric tolerance is shown as a note (no datum)", "# geometric tolerances are shown as notes (no datum)");
  const fitCount = !gate.checks_failed.includes("fits_sheet") ? count(/do not fit the sheet/i) : 0;
  if (fitCount > 0) out.push("The views do not fit the sheet");
  const c = gate.checker;
  if (c.ok === false) out.push(`Drawing check found ${c.critical ?? 0} critical, ${c.major ?? 0} major and ${c.minor ?? 0} minor problems`);
  if (c.ok == null && c.pending && !out.length) out.push("Checking the sheet…");
  else if (c.ok == null && !out.length) out.push("The sheet has not been checked yet");
  const asks = reasons.filter((r) => /tap drill/i.test(r)).map((r) => {
    const m = /([\u00d8\u2300])?([\d.]+) is the (M[\d.]+) tap drill size/.exec(r);
    return m ? `A Ø${m[2]} hole is the ${m[3]} tap-drill size. If it is tapped, name the thread on the print data.` : plain(r);
  });
  const noteCount = Math.max(0, reasons.length - asks.length);
  if (!out.length && noteCount > 0) out.push(`${pl(noteCount, "drafting note")} on the sheet`);
  return { problems: out, asks };
}

// ---------- the list ----------

const CLOSED_STATUSES = new Set(["approved", "releasing", "released", "failed", "withdrawn"]);

/** Every open decision on the draft as a card: questions first (an answer re-drafts), then the
 * whole-part confirmations, routing lines, inspection lines, and the drawing last. */
export function decisionCards(d: Draft): Card[] {
  const open = !CLOSED_STATUSES.has(d.status);
  if (!open) return [];
  const out: Card[] = [];
  const dec = openDecisions(d);
  for (const q of dec.questions) {
    const text = q.text;
    const shopQ = isShopQuestion(text);
    const qf = shopQ ? undefined : questionField(text);
    const lot = qf === "quantity";
    const mat = qf === "material" && /material/i.test(text);
    const printQ = !shopQ && isPrintSpecField(qf);
    out.push({
      key: `question:${q.index}`, kind: "question", ref: `question:${q.index}`, subject: shopQ ? "Shop" : printQ ? "Print spec" : "Question",
      title: lot ? "How many parts in a typical order?" : mat ? "What material is the part made from?" : firstSentence(text),
      why: shopQ ? "The shop has no work center for this step: add one on the Shop page, then re-draft."
        : q.clears.length ? `Answering re-drafts the part and settles ${pl(q.clears.length, "line")}.` : "Answering re-drafts the part.",
      detail: [text], shop: shopQ ? questionFix(d, text) : null, field: qf,
      clears: q.clears.length,
    });
  }
  for (const [i, text] of openConfirmations(d)) out.push(confirmationCard(d, i, text));
  const lines = new Set(dec.lines);
  for (const o of d.routing.operations) {
    const ref = `op:${o.seq}`;
    if (!lines.has(ref)) continue;
    if (mergesFor(d, ref).length) { out.push(mergeCard(d, ref, opSubject(o))); continue; }
    out.push(opCard(d, o, o.confidence.reasons));
  }
  for (const c of d.inspection.characteristics) {
    const ref = `char:${c.id}`;
    if (!lines.has(ref)) continue;
    if (mergesFor(d, ref).length) { out.push(mergeCard(d, ref, `${charSubject(d, c)} · ${charName(c)}`)); continue; }
    out.push(charCard(d, c, c.confidence.reasons));
  }
  for (const p of missingOperations(d)) {
    out.push({ key: `missing:${p}`, kind: "missing_op", ref: `missing:${p}`, subject: "Routing",
      title: `The routing has no operation for ${p}.`, why: "The finish asks for it. Add the operation, or change the finish on the part.",
      detail: [], shop: null });
  }
  if (drawingNotReady(d)) {
    const { problems, asks } = drawingProblems(d);
    out.push({ key: "drawing", kind: "drawing", ref: "drawing", subject: "Drawing",
      title: "Drawing not ready (generator issue)",
      why: "The generated sheet is not good enough to release yet. That is ours to fix; you choose how to release.",
      detail: d.drawing?.confidence?.reasons ?? [], shop: null, problems, asks });
  }
  return out;
}

function mergeCard(d: Draft, ref: string, subject: string): Card {
  const n = mergesFor(d, ref).length;
  return { key: ref, kind: "merge", ref, subject, title: `A re-draft changed ${n === 1 ? "a value" : `${n} values`} you edited. Keep yours or take the new one?`,
    why: "Answering a question re-drafted the part; your edits are kept until you choose.", detail: [], shop: null };
}

/** Facts about the draft that need no decision. */
export const draftFacts = (d: Draft) => draftNotes(d);
