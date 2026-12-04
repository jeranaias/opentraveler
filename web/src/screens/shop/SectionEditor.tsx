import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { ApiError } from "../../api";
import { problemsOf, shopApi } from "../../shopApi";
import type { Affected, Problem, SaveResult, Section, ShopView } from "../../shopTypes";
import type { ShopSort, ShopUsage } from "../../projects";
import { pkey } from "./RowTable";

export interface ShopFilterCtx {
  project: string;
  onlyUsed: boolean;
  q: string;
  sort: ShopSort;
  usage: ShopUsage | null;
}

export interface SectionCtx {
  view: ShopView;
  erpLabel: string;
  onSaved: (r: SaveResult, section: Section) => void;
  toast: (msg: string, err?: boolean) => void;
  reload: () => void;
  setDirty: (section: Section, dirty: boolean) => void;
  filter: ShopFilterCtx;
}

export function problemMap(probs: Problem[]): Map<string, Problem[]> {
  const m = new Map<string, Problem[]>();
  for (const p of probs) {
    const k = pkey(p.row, p.field);
    m.set(k, [...(m.get(k) ?? []), p]);
  }
  return m;
}

/** Working copy of one section: edits, Save (with the loaded version), Discard, the
 * server's problems and a 409 when the shop changed underneath. */
export function useSection<V>(ctx: SectionCtx, section: Section, current: V) {
  const [value, setValue] = useState<V>(current);
  const [serverProbs, setServerProbs] = useState<Problem[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [stale, setStale] = useState(false);
  const origJson = JSON.stringify(current);
  // a reload (after any save) resets the working copy to the server's
  useEffect(() => { setValue(JSON.parse(origJson) as V); setServerProbs(null); setStale(false); }, [origJson]);
  const dirty = JSON.stringify(value) !== origJson;
  const { setDirty } = ctx;
  useEffect(() => { setDirty(section, dirty); }, [dirty, section, setDirty]);

  const save = useCallback(async (reason?: string) => {
    setBusy(true);
    try {
      const r = await (await shopApi()).saveSection(section, value, ctx.view.version, reason);
      setServerProbs(null);
      ctx.onSaved(r, section);
    } catch (e) {
      const probs = problemsOf(e);
      if (probs.length) { setServerProbs(probs); ctx.toast(`${probs.length} problem${probs.length > 1 ? "s" : ""}: nothing was saved`, true); }
      else if (e instanceof ApiError && e.status === 409) { setStale(true); ctx.toast("The shop changed since this page loaded it", true); }
      else ctx.toast(e instanceof Error ? e.message : String(e), true);
    } finally { setBusy(false); }
  }, [ctx, section, value]);

  const discard = useCallback(() => { setValue(JSON.parse(origJson) as V); setServerProbs(null); }, [origJson]);
  // problems: the server's answer to the last save, else what the shop has now in this section
  const problems = useMemo(() => serverProbs ?? ctx.view.problems.filter((p) => p.section === section), [serverProbs, ctx.view.problems, section]);
  return { value, setValue, dirty, save, discard, busy, problems, stale };
}

/** The sticky Save / Discard bar of a section, and the problems list under its table. */
export function SaveBar(props: {
  dirty: boolean; busy: boolean; stale: boolean; onSave: (reason?: string) => void; onDiscard: () => void; onReload: () => void;
  what: string; count?: number;
}) {
  const [reason, setReason] = useState("");
  if (props.stale) {
    return (
      <div className="savebar stale" role="status">
        <span>The shop was changed by someone else since this page loaded. Your edits are kept here; reload to see theirs, then make your change again.</span>
        <span className="spacer" />
        <button className="btn small" onClick={props.onDiscard}>Discard mine</button>
        <button className="btn small primary" onClick={props.onReload}>Reload</button>
      </div>
    );
  }
  if (!props.dirty) return null;
  return (
    <div className="savebar" role="status">
      <span className="dot" />
      <b>Unsaved changes</b><span className="muted">in {props.what}</span>
      <input className="sf-in" placeholder="Why (optional, kept in the change history)" value={reason}
        onChange={(e) => setReason(e.target.value)} onKeyDown={(e) => { e.stopPropagation(); if (e.key === "Enter") props.onSave(reason || undefined); }} />
      <span className="spacer" />
      <button className="btn small" disabled={props.busy} onClick={props.onDiscard}>Discard</button>
      <button className="btn small primary" disabled={props.busy} onClick={() => props.onSave(reason || undefined)}>
        {props.busy ? "Saving…" : "Save"}
      </button>
    </div>
  );
}

export function ProblemList(props: { problems: Problem[]; onPick?: (p: Problem) => void; label?: string }) {
  if (!props.problems.length) return null;
  return (
    <div className="shop-problems" role="alert">
      <div className="dh">{props.label ?? `${props.problems.length} problem${props.problems.length > 1 ? "s" : ""} to fix before saving`}</div>
      <ul>
        {props.problems.map((p, i) => (
          <li key={i}>
            {p.row && <button className="linkish num" onClick={() => props.onPick?.(p)}>{p.row}</button>}
            {p.row && " · "}{p.message}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function SectionHead(props: { title: string; sub?: ReactNode; children?: ReactNode }) {
  return (
    <div className="shop-sec-head">
      <div>
        <h2>{props.title}</h2>
        {props.sub && <div className="muted">{props.sub}</div>}
      </div>
      <span className="spacer" />
      {props.children}
    </div>
  );
}

/** "N parts have flags this change addresses" with a Re-draft button, after a save. */
export function AffectedBanner(props: { affected: Affected[]; onClose: () => void; toast: (m: string, err?: boolean) => void; auto?: boolean }) {
  const [state, setState] = useState<Record<string, { busy?: boolean; cleared?: string[]; after?: number; err?: string }>>({});
  const [running, setRunning] = useState(false);
  const done = props.affected.every((a) => state[a.draft_id]?.cleared || state[a.draft_id]?.err);
  const run = async () => {
    setRunning(true);
    const api = await shopApi();
    let cleared = 0;
    for (const a of props.affected) {
      if (state[a.draft_id]?.cleared) continue;
      setState((s) => ({ ...s, [a.draft_id]: { busy: true } }));
      try {
        const r = await api.redraft(a.draft_id);
        cleared += r.cleared.length;
        setState((s) => ({ ...s, [a.draft_id]: { cleared: r.cleared, after: r.flags_after } }));
      } catch (e) {
        setState((s) => ({ ...s, [a.draft_id]: { err: e instanceof Error ? e.message : String(e) } }));
      }
    }
    setRunning(false);
    window.dispatchEvent(new Event("mfgr:decisions")); // the header's Decisions count
    props.toast(`Re-drafted ${props.affected.length} part${props.affected.length > 1 ? "s" : ""}; ${cleared} flag${cleared === 1 ? "" : "s"} cleared`);
  };
  // from the Decisions queue ("Set in Shop"), saving re-drafts the affected parts straight away
  const [autoRan, setAutoRan] = useState(false);
  useEffect(() => {
    if (props.auto && !autoRan && props.affected.length) { setAutoRan(true); void run(); }
  });
  if (!props.affected.length) return null;
  return (
    <div className="affected" role="status">
      <div className="aff-head">
        <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="M2.5 8a5.5 5.5 0 0 1 9.6-3.7M13.5 8a5.5 5.5 0 0 1-9.6 3.7" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /><path d="M12.4 1.8v2.8H9.6M3.6 14.2v-2.8h2.8" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" /></svg>
        <b>{props.affected.length} part{props.affected.length > 1 ? "s have" : " has"} flags this change addresses</b>
        <span className="spacer" />
        {!done && <button className="btn small primary" disabled={running} onClick={run}>{running ? "Re-drafting…" : "Re-draft affected parts"}</button>}
        <button className="btn small icon ghost" aria-label="Close" title="Close" onClick={props.onClose}>
          <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M3 3l6 6M9 3l-6 6" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" /></svg>
        </button>
      </div>
      <ul>
        {props.affected.map((a) => {
          const s = state[a.draft_id];
          return (
            <li key={a.draft_id}>
              <a className="num" href={`#/drafts/${encodeURIComponent(a.draft_id)}`}>{a.part_number}</a>
              <span className="faint"> rev {a.revision}</span>
              {a.project && <span className="proj-badge" style={{ marginLeft: 6 }}>{a.project}</span>}
              <span className="muted"> · {a.fixes.join("; ")}</span>
              {s?.busy && <span className="chip accent">Re-drafting…</span>}
              {s?.cleared && <span className="chip ok">{s.cleared.length ? `${s.cleared.length} cleared` : "re-drafted"}{s.after != null ? ` · ${s.after} flagged` : ""}</span>}
              {s?.err && <span className="chip err" title={s.err}>failed</span>}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
