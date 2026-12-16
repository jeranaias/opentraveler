import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ApiError } from "../../api";
import { problemsOf, shopApi } from "../../shopApi";
import type { Affected, Problem, SaveResult, Section, ShopView } from "../../shopTypes";
import type { ShopSort, ShopUsage } from "../../projects";
import type { ProblemMap } from "./RowTable";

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

export function problemMap(probs: Problem[]): ProblemMap {
  const m: ProblemMap = new Map();
  for (const p of probs) {
    const rKey = p.row ?? "";
    const fKey = p.field ?? "";
    let byField = m.get(rKey);
    if (!byField) { byField = new Map(); m.set(rKey, byField); }
    const prev = byField.get(fKey);
    if (prev) prev.push(p);
    else byField.set(fKey, [p]);
  }
  return m;
}

/** Working copy of one section: edits, Save (with the loaded version), Discard, the
 * server's problems and a 409 when the shop changed underneath. */
export function useSection<V>(ctx: SectionCtx, section: Section, current: V) {
  const origJson = JSON.stringify(current ?? null) ?? "null";
  const [value, setValue] = useState<V>(() => JSON.parse(origJson) as V);
  const [serverProbs, setServerProbs] = useState<Problem[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [stale, setStale] = useState(false);
  const [savedVersion, setSavedVersion] = useState<string | null>(null);
  const lastOrigRef = useRef(origJson);
  const forceResetRef = useRef(false);
  const savingRef = useRef(false);

  // Sync working copy when server data changes unless local unsaved edits exist.
  useEffect(() => {
    if (origJson === lastOrigRef.current && !forceResetRef.current) return;
    const force = forceResetRef.current;
    forceResetRef.current = false;
    const prevOrig = lastOrigRef.current;
    lastOrigRef.current = origJson;
    setValue((prevVal) => {
      const wasDirty = JSON.stringify(prevVal) !== prevOrig;
      if (wasDirty && !force) {
        setStale(true);
        return prevVal;
      }
      setServerProbs(null);
      setStale(false);
      return JSON.parse(origJson) as V;
    });
  }, [origJson]);

  useEffect(() => {
    if (savedVersion != null && ctx.view.version !== savedVersion) {
      setSavedVersion(null);
    }
  }, [ctx.view.version, savedVersion]);

  const dirty = JSON.stringify(value) !== origJson;
  const { setDirty } = ctx;
  useEffect(() => { setDirty(section, dirty); }, [dirty, section, setDirty]);
  useEffect(() => () => { setDirty(section, false); }, [section, setDirty]);

  const save = useCallback(async (reason?: string) => {
    if (savingRef.current) return;
    savingRef.current = true;
    setBusy(true);
    try {
      const r = await (await shopApi()).saveSection(section, value, ctx.view.version, reason);
      setServerProbs(null);
      setStale(false);
      if (r.changed) {
        forceResetRef.current = true;
        setSavedVersion(ctx.view.version);
      }
      ctx.onSaved(r, section);
    } catch (e) {
      const probs = problemsOf(e);
      if (probs.length) { setServerProbs(probs); ctx.toast(`${probs.length} problem${probs.length > 1 ? "s" : ""}: nothing was saved`, true); }
      else if (e instanceof ApiError && e.status === 409) { setStale(true); ctx.toast("The shop changed since this page loaded it", true); }
      else ctx.toast(e instanceof Error ? e.message : String(e), true);
    } finally {
      savingRef.current = false;
      setBusy(false);
    }
  }, [ctx, section, value]);

  const discard = useCallback(() => {
    setValue(JSON.parse(origJson) as V);
    setServerProbs(null);
    setStale(false);
    setSavedVersion(null);
  }, [origJson]);

  const reload = useCallback(() => {
    forceResetRef.current = true;
    setStale(false);
    ctx.reload();
  }, [ctx]);

  // problems: server's last validation answer, else shop problems (suppressed while waiting for version bump after save)
  const problems = useMemo(() => {
    if (serverProbs) return serverProbs;
    if (savedVersion != null && ctx.view.version === savedVersion) return [];
    return (ctx.view.problems ?? []).filter((p) => p.section === section);
  }, [serverProbs, savedVersion, ctx.view.version, ctx.view.problems, section]);

  return { value, setValue, dirty, save, discard, reload, busy, problems, stale };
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
        <button type="button" className="btn small" disabled={props.busy} onClick={props.onDiscard}>Discard mine</button>
        <button type="button" className="btn small primary" disabled={props.busy} onClick={props.onReload}>Reload</button>
      </div>
    );
  }
  if (!props.dirty) return null;
  return (
    <div className="savebar" role="status">
      <span className="dot" />
      <b>Unsaved changes</b><span className="muted">in {props.what}</span>
      <input className="sf-in" placeholder="Why (optional, kept in the change history)" value={reason} disabled={props.busy}
        onChange={(e) => setReason(e.target.value)}
        onKeyDown={(e) => { e.stopPropagation(); if (e.key === "Enter" && !props.busy) props.onSave(reason || undefined); }} />
      <span className="spacer" />
      <button type="button" className="btn small" disabled={props.busy} onClick={props.onDiscard}>Discard</button>
      <button type="button" className="btn small primary" disabled={props.busy} onClick={() => props.onSave(reason || undefined)}>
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
            {p.row && <button type="button" className="linkish num" onClick={() => props.onPick?.(p)}>{p.row}</button>}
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
  const runningRef = useRef(false);
  const unmountedRef = useRef(false);
  useEffect(() => () => { unmountedRef.current = true; }, []);

  const done = props.affected.every((a) => !!state[a.draft_id]?.cleared);

  const run = useCallback(async () => {
    if (runningRef.current) return;
    runningRef.current = true;
    setRunning(true);
    let clearedFlags = 0;
    let redraftedCount = 0;
    let failedCount = 0;
    try {
      const api = await shopApi();
      for (const a of props.affected) {
        if (unmountedRef.current) return;
        if (state[a.draft_id]?.cleared) continue;
        setState((s) => ({ ...s, [a.draft_id]: { busy: true } }));
        try {
          const r = await api.redraft(a.draft_id);
          if (unmountedRef.current) return;
          clearedFlags += r.cleared.length;
          redraftedCount += 1;
          setState((s) => ({ ...s, [a.draft_id]: { cleared: r.cleared, after: r.flags_after } }));
        } catch (e) {
          if (unmountedRef.current) return;
          failedCount += 1;
          setState((s) => ({ ...s, [a.draft_id]: { err: e instanceof Error ? e.message : String(e) } }));
        }
      }
      if (!unmountedRef.current) {
        window.dispatchEvent(new Event("mfgr:decisions"));
        props.toast(
          failedCount > 0
            ? `Re-drafted ${redraftedCount} part${redraftedCount === 1 ? "" : "s"} (${clearedFlags} flag${clearedFlags === 1 ? "" : "s"} cleared); ${failedCount} failed`
            : `Re-drafted ${redraftedCount} part${redraftedCount === 1 ? "" : "s"}; ${clearedFlags} flag${clearedFlags === 1 ? "" : "s"} cleared`,
          failedCount > 0,
        );
      }
    } catch (e) {
      if (!unmountedRef.current) {
        const msg = e instanceof Error ? e.message : String(e);
        setState((s) => {
          const next = { ...s };
          for (const a of props.affected) {
            if (!next[a.draft_id]?.cleared) next[a.draft_id] = { err: msg };
          }
          return next;
        });
        props.toast(msg, true);
      }
    } finally {
      runningRef.current = false;
      if (!unmountedRef.current) setRunning(false);
    }
  }, [props, state]);

  // from the Decisions queue ("Set in Shop"), saving re-drafts the affected parts straight away
  const autoRanRef = useRef(false);
  useEffect(() => {
    if (props.auto && !autoRanRef.current && props.affected.length) {
      autoRanRef.current = true;
      void run();
    }
  }, [props.auto, props.affected.length, run]);

  if (!props.affected.length) return null;
  return (
    <div className="affected" role="status">
      <div className="aff-head">
        <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="M2.5 8a5.5 5.5 0 0 1 9.6-3.7M13.5 8a5.5 5.5 0 0 1-9.6 3.7" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /><path d="M12.4 1.8v2.8H9.6M3.6 14.2v-2.8h2.8" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" /></svg>
        <b>{props.affected.length} part{props.affected.length > 1 ? "s have" : " has"} flags this change addresses</b>
        <span className="spacer" />
        {!done && <button type="button" className="btn small primary" disabled={running} onClick={() => void run()}>{running ? "Re-drafting…" : "Re-draft affected parts"}</button>}
        <button type="button" className="btn small icon ghost" aria-label="Close" title="Close" onClick={props.onClose}>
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
