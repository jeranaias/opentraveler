import type { Draft } from "../types";
import { flagFixes, type ShopFix } from "../shopTypes";

const RETURN_KEY = "mfgr.shop.return";

/** Where the Shop page's "Back to …" goes: the draft the fix link was followed from. */
export function readReturn(): { draftId: string; label: string; href: string } | null {
  try {
    const v = sessionStorage.getItem(RETURN_KEY);
    if (!v) return null;
    const r = JSON.parse(v) as { draftId: string; label: string; href?: string };
    return { ...r, href: r.href ?? `#/drafts/${encodeURIComponent(r.draftId)}` };
  } catch { return null; }
}

function remember(draftId: string, label: string) {
  try { sessionStorage.setItem(RETURN_KEY, JSON.stringify({ draftId, label })); } catch { /* storage unavailable */ }
}

/** "Back to Decisions" on the Shop page, after a "Set in Shop" from the queue. */
export function rememberReturn(href: string, label: string) {
  try { sessionStorage.setItem(RETURN_KEY, JSON.stringify({ draftId: "", label, href })); } catch { /* storage unavailable */ }
}

/** "Add AL7075-T6 to the shop's materials →": opens the Shop section and row, pre-filled. */
export function ShopFixLink(props: { fix: ShopFix; draftId?: string; partLabel?: string; compact?: boolean }) {
  const { fix } = props;
  return (
    <a className={`shop-fix${props.compact ? " compact" : ""}`} href={fix.href} title={fix.reason ?? "Opens the Shop page"}
      onClick={(e) => { e.stopPropagation(); if (props.draftId) remember(props.draftId, props.partLabel ?? props.draftId); }}>
      <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M2 3.5h8v6H2zM4 3.5V2.2h4v1.3" fill="none" stroke="currentColor" strokeWidth="1.2" strokeLinejoin="round" /></svg>
      <span>{fix.label}</span>
      <span aria-hidden="true">→</span>
    </a>
  );
}

/** The Shop fixes the API put on one review flag (by its ref), shown under that flag's Decide text. */
export function FlagShopFixes(props: { draft: Draft; flagRef: string }) {
  const fixes = flagFixes(props.draft, props.flagRef);
  if (!fixes.length) return null;
  return (
    <div className="shop-fixes">{fixes.map((fx) => (
      <ShopFixLink key={fx.href} fix={fx} draftId={props.draft.id} partLabel={props.draft.part.part_number} />
    ))}</div>
  );
}
