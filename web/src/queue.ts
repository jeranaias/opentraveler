// The Decisions queue: every open decision across the open parts, grouped by cause (not by
// part), so one answer can settle the same question on many parts. Built on the per-part
// "To decide" cards (resolve.ts); the API refuses the same lines the queue does not offer.

import type { Draft } from "./types";
import { decisionCards, type Card } from "./resolve";
import { needsConfirm } from "./flags";
import { withProjectHash } from "./projects";
import type { ReviewRule, ShopConfig, ShopFix } from "./shopTypes";

export interface QItem {
  key: string;
  draft: Draft;
  card: Card;
  /** "OT-1003 rev A" */
  part: string;
  /** can be confirmed as drafted from the queue (one reason for many lines) */
  bulk: boolean;
  /** why it cannot, when it cannot */
  oneByOne: string | null;
  /** an estimate gap, in % */
  gap: number | null;
}

export interface QGroup {
  key: string;
  title: string;
  why: string;
  items: QItem[];
  /** the shop data this cause comes from: when set, "Set in Shop" is the main action */
  shop: ShopFix | null;
  /** a secondary Shop link (the answer can also live there) */
  shopAlso: ShopFix | null;
  /** "Always accept this kind" */
  rule: ReviewRule["cause"] | null;
  /** a reason that fits the cause, offered in the reason field */
  suggest: string;
  /** "part" or "line": what the count in the title counts */
  unit: "part" | "line";
}

const pl = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const GAP = /disagree by (\d+(?:\.\d+)?)\s*%/i;
const NO_HIST = /no similar past part at this work center|no history for this work center/i;
const BUY = /purchasing: choose the supplier for (.+?) and confirm/i;

interface Cause { key: string; title: string; why: string; rule?: ReviewRule["cause"]; suggest?: string; shopFirst?: boolean; unit?: "part" | "line"; bulk?: boolean }

/** The cause one card belongs to. */
function causeOf(c: Card): Cause {
  switch (c.kind) {
    case "general":
      return { key: "general", title: "General tolerances: confirm the title-block tolerances", rule: "general_tolerance",
        why: "Dimensions with no tolerance on the print take the shop's general tolerance block.", suggest: "Title-block tolerances are the shop standard" };
    case "locations":
      return { key: "locations", title: "Locations drafted ± because the print names no datums",
        why: "Naming the datums on a part gives position tolerances instead; confirm to keep the ± locations.", suggest: "± locations match the print" };
    case "weld":
      return { key: "weld", title: "Weld procedure: confirm the cut, fit-up and weld route",
        why: "Check the WPS, welder qualification and weld sizes against the print.", suggest: "Route matches our weld procedure" };
    case "purchasing": {
      const rawProc = c.detail.map((r) => BUY.exec(r)?.[1]).find(Boolean) ?? "";
      const proc = rawProc.trim().replace(/\s+/g, " ").replace(/[.,;:!?]+$/, "") || "outside process";
      return { key: `purchasing:${proc.toLowerCase()}`, title: `Outside processing: ${proc} supplier and lead time`, shopFirst: true,
        why: "Set the supplier, price and lead time once in Shop; re-drafting then fills every part that uses it.", suggest: "Supplier terms confirmed with purchasing" };
    }
    case "workholding":
      return { key: "workholding", title: "Workholding on a flipped op (held on a machined profile)",
        why: "This side sits on a machined profile with no parallel flats; the draft assumes soft jaws.", suggest: "Soft jaws" };
    case "times": {
      const gap = c.detail.some((r) => GAP.test(r)), hist = c.detail.some((r) => NO_HIST.test(r));
      if (gap) return { key: "times:gap", title: "Time estimates: past parts and the time model disagree", rule: "estimate_gap", unit: "line",
        why: "Two estimates of the same op differ; the draft uses the higher one.", suggest: "Times checked against how we run it" };
      if (hist) return { key: "times:history", title: "Time estimates with no shop history", rule: "no_history", unit: "line",
        why: "No similar past part on this work center: the times come from the machining model.", suggest: "Model times are acceptable for a first run" };
      return { key: "times:lot", title: "Times that depend on the lot size", unit: "line",
        why: "The lot size is not known; answer it on the part, or confirm the times as drafted.", suggest: "Times fit our usual lot" };
    }
    case "gauge":
      return { key: "gauge", title: "Gauges: no listed gauge is fine enough", unit: "line",
        why: "The tolerance band is tight for every gauge in the shop's list.", suggest: "Checked on the CMM" };
    case "profile":
      return { key: "profile", title: "Angled outlines checked as a profile to the CAD model", unit: "line",
        why: "Plain dimensions cannot measure angled sides.", suggest: "Profile to CAD is acceptable" };
    case "char":
      return { key: "char", title: "Inspection lines to check against the print", unit: "line",
        why: "Rounded positions and print notes the draft turned into tolerances.", suggest: "Checked against the print" };
    case "op":
      return { key: "op", title: "Routing lines to check", unit: "line", why: "Operations the draft did not mark ready.", suggest: "Checked against how we run it" };
    case "confirmation":
      return { key: "confirmation", title: "Whole-part confirmations", why: "Draft-level notes to confirm once per part.", suggest: "Checked" };
    case "value":
    case "print_feature":
      return { key: "print", title: "Print data missing: which feature, what value", unit: "line", bulk: false,
        why: "The print gives a value or a callout the model does not place. Each needs the print in hand, on the part." };
    case "question":
      return { key: "question", title: "Questions about the part", bulk: false, why: "An answer re-drafts the part; answer on the part." };
    case "merge":
      return { key: "merge", title: "A re-draft changed values you edited", bulk: false, unit: "line", why: "Keep yours or take the new value, on the part." };
    case "missing_op":
      return { key: "missing_op", title: "Routing has no operation for a finish", bulk: false, why: "Add the operation, or change the finish on the part." };
    case "drawing":
      return { key: "drawing", title: "Drawing not ready (generator issue)", bulk: false,
        why: "Ours to fix. On each part choose: release without drawing, attach your own PDF, or wait." };
    default:
      return { key: "other", title: "Other items to review", bulk: false, unit: "line",
        why: "Review this item on the part." };
  }
}

function scopedFix(fix: ShopFix | null, project?: string): ShopFix | null {
  if (!fix || !project?.trim()) return fix;
  return { ...fix, href: withProjectHash(fix.href, project) };
}

/** The Shop row for an outside process: the finish on that work center, when the shop has one. */
function outsideFix(c: Card, shop: ShopConfig | null, project?: string): ShopFix | null {
  if (c.shop?.row) return scopedFix(c.shop, project);
  const f = shop?.finishes.find((x) => x.work_center_id === c.op?.work_center_id);
  if (f) {
    const href = withProjectHash(`#/shop/finishes?row=${encodeURIComponent(f.id)}&field=supplier`, project ?? "");
    return { section: "finishes", row: f.id, action: "edit", field: "supplier", label: `Set in Shop: ${f.name}`, href, prefill: null };
  }
  return scopedFix(c.shop ?? null, project);
}

const ORDER = ["general", "purchasing", "workholding", "times:gap", "times:history", "times:lot", "locations", "weld", "gauge",
  "profile", "char", "op", "confirmation", "print", "question", "merge", "missing_op", "drawing", "other"];
const rank = (k: string) => { const i = ORDER.indexOf(k.split(":")[0] === "purchasing" ? "purchasing" : k); return i < 0 ? 99 : i; };

/** Every open decision on the open drafts, grouped by cause, biggest groups first within each kind. */
export function buildQueue(drafts: Draft[], shop: ShopConfig | null, project?: string): QGroup[] {
  const groups = new Map<string, QGroup>();
  for (const d of drafts) {
    const pn = d.part?.part_number?.trim() || d.id || "(unknown part)";
    const part = `${pn}${d.part?.revision ? ` rev ${d.part.revision}` : ""}`;
    for (const card of decisionCards(d)) {
      const cause = causeOf(card);
      const kindOk = cause.bulk !== false;
      const line = card.ref.startsWith("op:") || card.ref.startsWith("char:");
      const own = line && needsConfirm(d, card.ref);
      const oneByOne = !kindOk ? "on the part" : own ? (card.char?.critical ? "critical line: confirm on the part" : "print line: confirm on the part") : null;
      const gapM = card.detail.map((r) => GAP.exec(r)).find(Boolean);
      const candidateShopAlso = !cause.shopFirst && card.shop && card.kind !== "question" ? scopedFix(card.shop, project) : null;
      let g = groups.get(cause.key);
      if (!g) {
        const fix = cause.shopFirst ? outsideFix(card, shop, project) : null;
        g = { key: cause.key, title: cause.title, why: cause.why, items: [], shop: fix,
          shopAlso: candidateShopAlso,
          rule: cause.rule ?? null, suggest: cause.suggest ?? "", unit: cause.unit ?? "part" };
        groups.set(cause.key, g);
      } else {
        if (cause.shopFirst && !g.shop?.row) g.shop = outsideFix(card, shop, project) ?? g.shop;
        if (!cause.shopFirst && !g.shopAlso && candidateShopAlso) g.shopAlso = candidateShopAlso;
      }
      g.items.push({ key: `${d.id}|${card.ref}`, draft: d, card, part, bulk: kindOk && !own, oneByOne, gap: gapM ? Number(gapM[1]) : null });
    }
  }
  return [...groups.values()].sort((a, b) => rank(a.key) - rank(b.key) || b.items.length - a.items.length);
}

/** "8 parts" / "3 lines on 2 parts" */
export function groupCount(g: QGroup): string {
  const parts = new Set(g.items.map((i) => i.draft.id)).size;
  if (g.unit === "line" && g.items.length !== parts) return `${pl(g.items.length, "line")} on ${pl(parts, "part")}`;
  return pl(g.unit === "line" ? g.items.length : parts, g.unit === "line" ? "line" : "part");
}

export const queueCount = (gs: QGroup[]) => gs.reduce((a, g) => a + g.items.length, 0);

/** The smallest whole % that covers every gap in the group. */
export function gapCeiling(g: QGroup): number | null {
  let max: number | null = null;
  for (const item of g.items) {
    if (item.gap != null && Number.isFinite(item.gap)) {
      max = max == null ? item.gap : Math.max(max, item.gap);
    }
  }
  return max == null ? null : Math.ceil(max);
}
