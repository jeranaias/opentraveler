import { useEffect, useRef, useState, type RefObject } from "react";
import type { Confidence, DraftStatus } from "../types";

/** Flagged-line actions behind the "Flagged" pill. Fixed-positioned so a table cell cannot clip it. */
function FlagMenu(props: {
  at: DOMRect; expanded?: boolean; locked?: boolean; triggerRef?: RefObject<HTMLElement | null>;
  onConfirm?: () => void; onEdit?: () => void; onToggle?: () => void; onClose: () => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const { onClose, onConfirm, locked, triggerRef } = props;
  useEffect(() => {
    ref.current?.querySelector<HTMLButtonElement>("button:not(:disabled)")?.focus();
    const away = (e: Event) => {
      const t = e.target as Node | null;
      if (t && (ref.current?.contains(t) || triggerRef?.current?.contains(t))) return;
      onClose();
    };
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") { e.stopPropagation(); onClose(); return; }
      if ((e.key === "a" || e.key === "A") && !locked && onConfirm) {
        e.preventDefault(); e.stopPropagation(); onClose(); onConfirm();
        return;
      }
      if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
      e.preventDefault(); e.stopPropagation();
      const items = [...(ref.current?.querySelectorAll<HTMLButtonElement>("button:not(:disabled)") ?? [])];
      if (items.length === 0) return;
      const cur = items.indexOf(document.activeElement as HTMLButtonElement);
      const next = cur < 0
        ? (e.key === "ArrowDown" ? 0 : items.length - 1)
        : (cur + (e.key === "ArrowDown" ? 1 : items.length - 1)) % items.length;
      items[next]?.focus();
    };
    document.addEventListener("pointerdown", away, true);
    document.addEventListener("keydown", key, true);
    window.addEventListener("scroll", onClose, true);
    window.addEventListener("resize", onClose);
    return () => {
      document.removeEventListener("pointerdown", away, true);
      document.removeEventListener("keydown", key, true);
      window.removeEventListener("scroll", onClose, true);
      window.removeEventListener("resize", onClose);
    };
  }, [onClose, onConfirm, locked, triggerRef]);
  const run = (fn?: () => void) => (e: React.MouseEvent) => { e.stopPropagation(); onClose(); fn?.(); };
  const left = Math.min(props.at.right - 176, window.innerWidth - 184);
  const below = props.at.bottom + 140 < window.innerHeight;
  return (
    <div ref={ref} className="flagmenu" role="menu" onClick={(e) => e.stopPropagation()}
      style={{ left: Math.max(8, left), top: below ? props.at.bottom + 4 : undefined, bottom: below ? undefined : window.innerHeight - props.at.top + 4 }}>
      <button role="menuitem" disabled={locked || !onConfirm} onClick={run(onConfirm)}>Confirm as drafted <kbd>a</kbd></button>
      <button role="menuitem" disabled={locked || !props.onEdit} onClick={run(props.onEdit)}>Edit <kbd>Enter</kbd></button>
      <button role="menuitem" disabled={!props.onToggle} onClick={run(props.onToggle)}>{props.expanded ? "Hide why" : "Show why"}</button>
    </div>
  );
}

export function ConfidenceChip(props: {
  c: Confidence; expanded?: boolean; onToggle?: () => void;
  /** with these the pill opens a menu (confirm / edit / why) instead of only toggling */
  onConfirm?: () => void; onEdit?: () => void; locked?: boolean;
}) {
  const { c } = props;
  const [menu, setMenu] = useState<DOMRect | null>(null);
  const triggerRef = useRef<HTMLSpanElement>(null);
  const score = Number.isFinite(c.score) ? c.score : 0;
  const isConfirmed = c.confirmed === true
    || (c.ready && (c.reason_codes?.includes("engineer_confirmed") || (c.reasons ?? []).includes("engineer confirmed")));
  if (isConfirmed) {
    return (
      <span className="chip ok confirmed" title={`Confirmed by the engineer · drafted score ${score.toFixed(2)}`}>
        <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M2 5.2l2 2L8 3" stroke="currentColor" strokeWidth="1.6" fill="none" strokeLinecap="round" strokeLinejoin="round" /></svg>
        Confirmed
      </span>
    );
  }
  if (c.ready) {
    return (
      <span className="chip ok" title={`Ready · score ${score.toFixed(2)}`}>
        <span className="dot" />Ready
      </span>
    );
  }
  const reasons = c.reasons ?? [];
  const tip = [`Flagged · score ${score.toFixed(2)}`, ...reasons].join("\n");
  const hasMenu = !!(props.onConfirm || props.onEdit);
  return (
    <>
      <span
        ref={triggerRef}
        className="chip warn"
        title={tip}
        role="button"
        tabIndex={0}
        aria-haspopup={hasMenu ? "menu" : undefined}
        aria-expanded={hasMenu ? !!menu : props.expanded}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault(); e.stopPropagation();
            if (hasMenu) setMenu((m) => (m ? null : (e.currentTarget as HTMLElement).getBoundingClientRect()));
            else props.onToggle?.();
          }
        }}
        onClick={(e) => {
          e.stopPropagation();
          if (hasMenu) setMenu((m) => (m ? null : (e.currentTarget as HTMLElement).getBoundingClientRect()));
          else props.onToggle?.();
        }}
      >
        <span className="dot" />Flagged{(hasMenu || reasons.length > 0) && (
          <svg className={`caret${(hasMenu ? menu : props.expanded) ? " up" : ""}`} width="8" height="8" viewBox="0 0 8 8" aria-hidden="true"><path d="M1.5 3l2.5 2.5L6.5 3" stroke="currentColor" strokeWidth="1.4" fill="none" strokeLinecap="round" /></svg>
        )}
      </span>
      {menu && (
        <FlagMenu at={menu} expanded={props.expanded} locked={props.locked} triggerRef={triggerRef}
          onConfirm={props.onConfirm} onEdit={props.onEdit} onToggle={props.onToggle} onClose={() => setMenu(null)} />
      )}
    </>
  );
}

export const EST_LABEL: Record<string, string> = { physics: "Physics", history: "History", nearest: "Nearest", model: "Model" };

/** Independent estimates of one time (run or setup), from the routing's estimate keys. */
export interface EstimateSet { physics?: number; history?: number; nearest?: number; p10?: number; p90?: number; rows?: number }

/**
 * Reads `physics_cal_<t>` / `physics_<t>`, `model_<t>`, `nearest_<t>`, `p10_<t>`, `p90_<t>`
 * (the routing module's keys); plain `physics` / `history` / `nearest` / `p10` / `p90`
 * are accepted for the run time too.
 */
export function estimateSet(e: Record<string, number>, which: "run" | "setup"): EstimateSet {
  const g = (k: string) => (e[k] != null && Number.isFinite(e[k]) ? e[k] : undefined);
  const plain = which === "run";
  return {
    physics: g(`physics_cal_${which}`) ?? g(`physics_${which}`) ?? (plain ? g("physics") : undefined),
    history: g(`model_${which}`) ?? (plain ? g("history") ?? g("model") : undefined),
    nearest: g(`nearest_${which}`) ?? (plain ? g("nearest") : undefined),
    p10: g(`p10_${which}`) ?? (plain ? g("p10") : undefined),
    p90: g(`p90_${which}`) ?? (plain ? g("p90") : undefined),
    rows: g(`history_rows_${which}`),
  };
}

const NOT_BREAKDOWN = /^physics_(run|setup|cal_run|cal_setup)$/;
/** The physics model's time breakdown (`physics_<step>` keys), minutes per part. */
export function physicsBreakdown(e: Record<string, number>): { k: string; v: number }[] {
  return Object.entries(e)
    .filter(([k, v]) => k.startsWith("physics_") && !NOT_BREAKDOWN.test(k) && v > 0)
    .map(([k, v]) => ({ k: k.slice(8).replace(/_/g, " "), v }))
    .sort((a, b) => b.v - a.v);
}

export function Estimates(props: { s: EstimateSet; drafted: number }) {
  const { s } = props;
  const rows: [string, string, number | undefined][] = [
    ["p", "Physics", s.physics], ["h", "History", s.history], ["n", "Nearest", s.nearest],
  ];
  if (rows.every((r) => r[2] == null)) return <span className="faint">No estimates</span>;
  return (
    <span className="est">
      {rows.filter((r) => r[2] != null).map(([c, l, v]) => (
        <span key={c} className={`e ${c}`}><i />{l} <b className="num">{v!.toFixed(2)}</b></span>
      ))}
      {s.p10 != null && s.p90 != null && <span className="e"><span className="faint">P10–P90</span> <b className="num">{s.p10.toFixed(2)}–{s.p90.toFixed(2)}</b></span>}
      <span className="e"><span className="faint">Drafted</span> <b className="num">{props.drafted.toFixed(2)}</b></span>
      {s.rows != null && <span className="e faint">{s.rows} history rows</span>}
    </span>
  );
}

/** Stacked bar of the physics breakdown. */
export function Breakdown(props: { e: Record<string, number> }) {
  const parts = physicsBreakdown(props.e);
  const total = parts.reduce((a, p) => a + p.v, 0) || 1;
  if (!parts.length) return null;
  const shown = parts.slice(0, 8);
  const overflow = parts.length - shown.length;
  return (
    <div className="breakdown">
      <div className="bd-bar">
        {parts.map((p, i) => <span key={p.k} style={{ width: `${(p.v / total) * 100}%`, ["--i" as string]: i }} title={`${p.k}: ${p.v.toFixed(2)} min`} />)}
      </div>
      <div className="bd-legend">
        {shown.map((p, i) => <span key={p.k} style={{ ["--i" as string]: i }}><i />{p.k} <b className="num">{p.v.toFixed(2)}</b></span>)}
        {overflow > 0 && <span className="faint" title={parts.slice(8).map((p) => `${p.k} ${p.v.toFixed(2)}`).join(", ")}>+{overflow} more</span>}
      </div>
    </div>
  );
}

/**
 * Range bar for a drafted time: the P10-P90 band (from `p10`/`p90` in the
 * estimates when the model supplies them, else the spread of the estimates),
 * a marker per independent estimate and the drafted value as an ink needle.
 * Green when the line is ready, amber when it is flagged.
 */
export function RangeBar(props: { s: EstimateSet; value: number; ready: boolean; width?: number }) {
  const { s: e, value, ready } = props;
  const W = props.width ?? 112, H = 24;
  const pts = (["physics", "history", "nearest"] as const)
    .filter((k) => e[k] != null && Number.isFinite(e[k]))
    .map((k) => ({ k, v: e[k]! }));
  if (pts.length === 0 || !Number.isFinite(value)) return <span className="faint">—</span>;
  const vals = pts.map((p) => p.v);
  const rawLo = e.p10 != null && Number.isFinite(e.p10) ? e.p10 : Math.min(...vals);
  const rawHi = e.p90 != null && Number.isFinite(e.p90) ? e.p90 : Math.max(...vals);
  const lo = Math.min(rawLo, rawHi);
  const hi = Math.max(rawLo, rawHi);
  const all = [...vals, value, lo, hi];
  const min = Math.min(...all), max = Math.max(...all);
  const pad = (max - min) * 0.18 || Math.max(0.4, max * 0.12);
  const d0 = Math.max(0, min - pad), d1 = max + pad;
  const span = d1 - d0 || 1;
  const L = 5, R = W - 5;
  const x = (v: number) => L + ((v - d0) / span) * (R - L);
  const maxVal = Math.max(...vals);
  const spread = vals.length > 1 && maxVal > 0 ? ((maxVal - Math.min(...vals)) / maxVal) * 100 : 0;
  const title = [
    ...pts.map((p) => `${EST_LABEL[p.k]}: ${p.v.toFixed(2)} min`),
    `Drafted: ${value.toFixed(2)} min`,
    `${e.p10 != null && Number.isFinite(e.p10) ? "P10–P90" : "Spread"}: ${lo.toFixed(2)}–${hi.toFixed(2)} min${spread ? ` (estimates ${Math.round(spread)}% apart)` : ""}`,
  ].join("\n");
  const y = H / 2;
  const dp = hi < 10 ? 2 : 1;
  const inside = value >= lo && value <= hi;
  return (
    <span className={`rbar ${ready ? "ok" : "warn"}`} title={title}>
      <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={title}>
        <line className="axis" x1={L} x2={R} y1={y} y2={y} />
        <rect className="band" x={x(lo) - 3} y={y - 5} width={Math.max(6, x(hi) - x(lo) + 6)} height={10} rx={5} />
        {pts.map((p) => <circle key={p.k} className={`mk ${p.k[0]}`} cx={x(p.v)} cy={y} r={3.2} />)}
        <g className="needle" transform={`translate(${x(value)},0)`}>
          <rect x={-1} y={y - 9} width={2} height={18} rx={1} />
        </g>
      </svg>
      <span className="rbar-side">
        <span className="range num">{lo.toFixed(dp)}–{hi.toFixed(dp)}</span>
        <span className={`spread num${inside ? "" : " out"}`}>{inside ? (spread > 0 ? `±${Math.round(spread / 2)}%` : "in range") : "outside"}</span>
      </span>
    </span>
  );
}

/** Score as a small ring, 0..1. */
export function ScoreRing(props: { score: number; ready: boolean }) {
  const score = Math.max(0, Math.min(1, Number.isFinite(props.score) ? props.score : 0));
  const r = 7, c = 2 * Math.PI * r;
  return (
    <span className={`ring ${props.ready ? "ok" : "warn"}`} title={`Score ${score.toFixed(2)}`}>
      <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">
        <circle cx="9" cy="9" r={r} className="bg" />
        <circle cx="9" cy="9" r={r} className="fg" strokeDasharray={`${c * score} ${c}`} transform="rotate(-90 9 9)" />
      </svg>
      <span className="num">{score.toFixed(2)}</span>
    </span>
  );
}

const STATUS: Record<DraftStatus, { cls: string; label: string }> = {
  drafted: { cls: "neutral", label: "Drafted" },
  in_review: { cls: "accent", label: "In review" },
  approved: { cls: "ok", label: "Approved" },
  releasing: { cls: "accent", label: "Releasing" },
  released: { cls: "ok solid", label: "Released" },
  failed: { cls: "err", label: "Failed" },
  withdrawn: { cls: "neutral", label: "Withdrawn" },
};

export function StatusChip(props: { s: DraftStatus }) {
  const known = Object.prototype.hasOwnProperty.call(STATUS, props.s);
  const s = known
    ? STATUS[props.s]
    : { cls: "neutral unknown", label: String(props.s ?? "unknown").replace(/_/g, " ") };
  return (
    <span className={`chip status ${s.cls}`} title={known ? undefined : `Unknown state: ${String(props.s)}`}>
      <span className="dot" />{s.label}
    </span>
  );
}
