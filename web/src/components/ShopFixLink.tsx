import { useMemo } from "react";
import type { Draft } from "../types";
import { readProjectFromUrl } from "../projects";
import { flagFixes, type ShopFix } from "../shopTypes";

const RETURN_KEY = "mfgr.shop.return";
const RETURN_TTL_MS = 24 * 60 * 60 * 1000;

interface StoredReturn {
  v: 1;
  kind: "draft" | "href";
  draftId: string;
  label: string;
  href: string;
  project: string;
  ts: number;
}

function strictSafeHref(raw: unknown): string | null {
  if (typeof raw !== "string") return null;
  const s = raw.trim();
  if (!s) return null;
  if (/^#\/[A-Za-z0-9_/?=&.%-]*$/.test(s)) return s;
  if (typeof window !== "undefined" && /^https:\/\//i.test(s)) {
    try {
      const u = new URL(s);
      if (u.protocol === "https:" && u.origin === window.location.origin) return u.toString();
    } catch { return null; }
  }
  return null;
}

function activeProjectScope(): string {
  if (typeof location === "undefined") return "";
  return readProjectFromUrl(location.hash, location.search);
}

/** Where the Shop page's "Back to …" goes: the draft the fix link was followed from. */
export function readReturn(currentProject?: string): { draftId: string; label: string; href: string } | null {
  try {
    const raw = sessionStorage.getItem(RETURN_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<StoredReturn> | null;
    if (!parsed || typeof parsed !== "object" || parsed.v !== 1) {
      sessionStorage.removeItem(RETURN_KEY);
      return null;
    }
    if (typeof parsed.draftId !== "string" || typeof parsed.label !== "string" || !parsed.label.trim()) {
      sessionStorage.removeItem(RETURN_KEY);
      return null;
    }
    const href = strictSafeHref(parsed.href);
    if (!href) {
      sessionStorage.removeItem(RETURN_KEY);
      return null;
    }
    if (typeof parsed.ts === "number" && Date.now() - parsed.ts > RETURN_TTL_MS) {
      sessionStorage.removeItem(RETURN_KEY);
      return null;
    }
    const scope = currentProject ?? activeProjectScope();
    if (scope && typeof parsed.project === "string" && parsed.project && parsed.project !== scope) {
      return null;
    }
    return { draftId: parsed.draftId, label: parsed.label, href };
  } catch { return null; }
}

export function clearReturn(): void {
  try { sessionStorage.removeItem(RETURN_KEY); } catch { /* storage unavailable */ }
}

function remember(draftId: string, label: string, project?: string) {
  const href = `#/drafts/${encodeURIComponent(draftId)}`;
  const rec: StoredReturn = {
    v: 1, kind: "draft", draftId, label, href, project: project ?? activeProjectScope(), ts: Date.now(),
  };
  try { sessionStorage.setItem(RETURN_KEY, JSON.stringify(rec)); } catch { /* storage unavailable */ }
}

/** "Back to Decisions" on the Shop page, after a "Set in Shop" from the queue. */
export function rememberReturn(href: string, label: string, project?: string) {
  const safe = strictSafeHref(href) ?? "#/decisions";
  const rec: StoredReturn = {
    v: 1, kind: "href", draftId: "", label, href: safe, project: project ?? activeProjectScope(), ts: Date.now(),
  };
  try { sessionStorage.setItem(RETURN_KEY, JSON.stringify(rec)); } catch { /* storage unavailable */ }
}

/** "Add AL7075-T6 to the shop's materials →": opens the Shop section and row, pre-filled. */
export function ShopFixLink(props: { fix: ShopFix; draftId?: string; partLabel?: string; project?: string; compact?: boolean }) {
  const { fix } = props;
  const href = strictSafeHref(fix.href);
  if (!href) {
    return (
      <span className={`shop-fix disabled${props.compact ? " compact" : ""}`} title="Blocked unsafe link target">
        <span>{fix.label}</span>
      </span>
    );
  }
  return (
    <a className={`shop-fix${props.compact ? " compact" : ""}`} href={href} title={fix.reason ?? "Opens the Shop page"}
      onClick={(e) => { e.stopPropagation(); if (props.draftId) remember(props.draftId, props.partLabel ?? props.draftId, props.project); }}>
      <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M2 3.5h8v6H2zM4 3.5V2.2h4v1.3" fill="none" stroke="currentColor" strokeWidth="1.2" strokeLinejoin="round" /></svg>
      <span>{fix.label}</span>
      <span aria-hidden="true">→</span>
    </a>
  );
}

/** The Shop fixes the API put on one review flag (by its ref), shown under that flag's Decide text. */
export function FlagShopFixes(props: { draft: Draft; flagRef: string }) {
  const fixes = useMemo(() => flagFixes(props.draft, props.flagRef), [props.draft, props.flagRef]);
  if (!fixes.length) return null;
  return (
    <div className="shop-fixes">{fixes.map((fx, i) => (
      <ShopFixLink key={`${fx.href}:${fx.label}:${i}`} fix={fx} draftId={props.draft.id}
        partLabel={props.draft.part.part_number} project={props.draft.part.project ?? undefined} />
    ))}</div>
  );
}
