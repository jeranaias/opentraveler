import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, DraftPending } from "../api";
import { shopApi } from "../shopApi";
import type { Draft, DraftSummary, Me } from "../types";
import { pool } from "../paging";
import type { ReviewRule, ShopConfig } from "../shopTypes";
import { openDecisions } from "../decide";
import { buildQueue, gapCeiling, groupCount, queueCount, type QGroup, type QItem } from "../queue";
import { reasonOk, recentReason, rememberReason } from "../flags";
import { rememberReturn } from "../components/ShopFixLink";
import { ActiveProjectStrip } from "../components/ProjectDashboard";
import { projectOptionLabel, withProjectHash, type ProjectsOverview } from "../projects";
import "./decisions.css";

/** Tell the header count to refresh. */
export const decisionsChanged = () => window.dispatchEvent(new Event("mfgr:decisions"));

const pl = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const OPEN = new Set(["drafted", "in_review"]);
const CONCURRENCY = 6;
const RULE_HELP: Record<ReviewRule["cause"], string> = {
  general_tolerance: "Confirms the general tolerance block on every open and new draft.",
  no_history: "Confirms time estimates that only lack shop history, on every open and new draft.",
  estimate_gap: "Confirms time estimates whose two sources differ by at most this much.",
};

type Data = { drafts: Draft[]; shop: ShopConfig | null; me: Me | null; meFailed: boolean; failedIds: string[]; loading: boolean };

/** The open drafts that have something to decide (paged list rows; a row with no count yet is
 * fetched to find out). */
async function openWithDecisions(signal: AbortSignal, project?: string): Promise<DraftSummary[]> {
  const a = await api();
  const out: DraftSummary[] = [];
  let cursor: string | null = null;
  do {
    const p = await a.listPage({ limit: 500, cursor, status: "review", sort: "flags", project: project || undefined, signal });
    for (const r of p.rows) if (OPEN.has(r.status) && (r.pending || r.decisions == null || r.decisions > 0)) out.push(r);
    cursor = p.next_cursor;
  } while (cursor && !signal.aborted);
  return out;
}

/** Load the queue: the open drafts with decisions, at most CONCURRENCY at a time, handed to
 * `onData` as they arrive (batched, so a long list does not rebuild the queue per draft). */
async function loadAll(signal: AbortSignal, project: string, onData: (d: Data) => void, progressive: boolean): Promise<void> {
  const a = await api();
  const [rows, shop, meRes] = await Promise.all([
    openWithDecisions(signal, project),
    shopApi().then((s) => s.get()).then((v) => v.shop).catch(() => null),
    a.me().then((m) => ({ m, failed: false }), () => ({ m: null, failed: true })),
  ]);
  const drafts: Draft[] = [];
  const failedIds: string[] = [];
  const emit = (loading: boolean) => {
    if (signal.aborted) return;
    onData({
      drafts: [...drafts].sort((x, y) => x.part.part_number.localeCompare(y.part.part_number)),
      shop,
      me: meRes.m,
      meFailed: meRes.failed,
      failedIds: [...failedIds],
      loading,
    });
  };
  if (progressive) emit(rows.length > 0);
  let timer: number | undefined;
  await pool(
    rows,
    CONCURRENCY,
    async (r) => {
      try {
        return { id: r.id, draft: await a.getDraft(r.id), err: false };
      } catch (e) {
        if (e instanceof DraftPending) return { id: r.id, draft: null, err: false };
        return { id: r.id, draft: null, err: true };
      }
    },
    (res) => {
      if (res.draft) drafts.push(res.draft);
      else if (res.err) failedIds.push(res.id);
      if (progressive && timer == null) timer = window.setTimeout(() => { timer = undefined; emit(true); }, 120);
    },
    signal,
  );
  window.clearTimeout(timer);
  emit(false);
}

type DecisionSort = "count" | "project" | "part";

export function DecisionsPage(props: {
  toast: (m: string, err?: boolean) => void;
  project?: string;
  projectsOverview?: ProjectsOverview | null;
  onProjectChange?: (project: string) => void;
}) {
  const { toast } = props;
  const [data, setData] = useState<Data | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [localProject, setLocalProject] = useState("");
  const [q, setQ] = useState("");
  const [sort, setSort] = useState<DecisionSort>("count");
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [sel, setSel] = useState<Set<string>>(new Set());
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [focus, setFocus] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [failed, setFailed] = useState<Record<string, string>>({});
  const [ruleFor, setRuleFor] = useState<string | null>(null);
  const anchor = useRef<Record<string, number>>({});

  const project = props.project !== undefined ? props.project : localProject;
  const setProject = useCallback((next: string) => {
    if (props.onProjectChange) props.onProjectChange(next);
    else setLocalProject(next);
  }, [props.onProjectChange]);

  const ctl = useRef<AbortController | null>(null);
  const load = useCallback(async () => {
    ctl.current?.abort();
    const c = new AbortController();
    ctl.current = c;
    setFailed({});
    try { await loadAll(c.signal, project, setData, true); if (!c.signal.aborted) setErr(null); }
    catch (e) { if (!c.signal.aborted && (e as Error)?.name !== "AbortError") setErr(e instanceof Error ? e.message : String(e)); }
  }, [project]);
  useEffect(() => { void load(); return () => ctl.current?.abort(); }, [load]);

  const groups = useMemo(() => {
    if (!data) return [];
    const base = buildQueue(data.drafts, data.shop);
    const words = q.trim().toLowerCase().split(/\s+/).filter(Boolean);
    const filtered = base
      .map((g) => {
        let gItems = g.items;
        if (words.length) {
          gItems = gItems.filter((it) => {
            const hay = `${it.part} ${it.draft.part.description ?? ""} ${it.draft.part.project ?? ""} ${it.card.subject} ${it.card.title} ${g.title}`.toLowerCase();
            return words.every((w) => hay.includes(w));
          });
        }
        if (sort === "project") {
          gItems = [...gItems].sort((a, b) => (a.draft.part.project ?? "").localeCompare(b.draft.part.project ?? "") || a.part.localeCompare(b.part));
        } else if (sort === "part") {
          gItems = [...gItems].sort((a, b) => a.part.localeCompare(b.part));
        }
        return { ...g, items: gItems };
      })
      .filter((g) => g.items.length > 0);
    if (sort === "project") {
      filtered.sort((a, b) => (a.items[0]?.draft.part.project ?? "").localeCompare(b.items[0]?.draft.part.project ?? "") || (b.items.length - a.items.length));
    } else if (sort === "part") {
      filtered.sort((a, b) => (a.items[0]?.part ?? "").localeCompare(b.items[0]?.part ?? ""));
    }
    return filtered;
  }, [data, q, sort]);
  const activeDash = useMemo(
    () => (project ? props.projectsOverview?.projects.find((p) => p.name === project) ?? null : null),
    [project, props.projectsOverview],
  );
  const projectList = props.projectsOverview?.projects ?? [];
  const items = useMemo(() => new Map(groups.flatMap((g) => g.items.map((i) => [i.key, { g, i }] as const))), [groups]);
  // selections and focus that no longer exist after a reload drop out
  useEffect(() => {
    setSel((s) => { const n = new Set([...s].filter((k) => items.has(k))); return n.size === s.size ? s : n; });
    setFocus((f) => (f && !items.has(f) ? null : f));
  }, [items]);

  const approver = !!data?.me && !data.meFailed
    && (data.me.mode === "local" || (Array.isArray(data.me.roles) && data.me.roles.includes("approver")));
  const parts = data?.drafts.length ?? 0;
  const total = queueCount(groups);
  const rawTotal = useMemo(() => (data ? data.drafts.reduce((a, d) => a + openDecisions(d).count, 0) : 0), [data]);

  const toggleGroup = (k: string) => setOpen((s) => { const n = new Set(s); if (n.has(k)) n.delete(k); else n.add(k); return n; });
  const reasonOf = (g: QGroup) => reasons[g.key] ?? "";

  const pick = useCallback((g: QGroup, idx: number, shift: boolean) => {
    const it = g.items[idx];
    if (!it?.bulk) return;
    // read the anchor now: the state updater runs after it moves
    const from = shift && anchor.current[g.key] != null ? anchor.current[g.key] : idx;
    const [a, b] = from < idx ? [from, idx] : [idx, from];
    setSel((s) => {
      const n = new Set(s);
      const on = !n.has(it.key);
      for (let k = a; k <= b; k++) if (g.items[k]?.bulk) { if (on) n.add(g.items[k].key); else n.delete(g.items[k].key); }
      return n;
    });
    anchor.current[g.key] = idx;
  }, []);

  const confirm = useCallback(async (g: QGroup, list: QItem[]) => {
    const reason = (reasons[g.key] ?? "").trim();
    if (!reasonOk(reason)) {
      toast("Type one reason first (at least 3 characters); it is recorded on every line", true);
      setOpen((s) => new Set(s).add(g.key));
      setTimeout(() => document.getElementById(`reason-${g.key}`)?.focus(), 30);
      return;
    }
    const todo = list.filter((i) => i.bulk);
    if (!todo.length) return;
    setBusy(g.key);
    try {
      const a = await api();
      const r = await a.bulkConfirm(todo.map((i) => ({ draft_id: i.draft.id, ref: i.card.ref })), reason);
      rememberReason(reason);
      const bad: Record<string, string> = {};
      for (const x of r.results) if (!x.ok) bad[`${x.draft_id}|${x.ref}`] = x.error ?? "refused";
      setFailed((f) => ({ ...f, ...bad }));
      const okDraftIds = [...new Set(r.results.filter((x) => x.ok).map((x) => x.draft_id))];
      const nParts = okDraftIds.length;
      toast(`Confirmed ${pl(r.confirmed, "line")} on ${pl(nParts, "part")}${Object.keys(bad).length ? `; ${Object.keys(bad).length} refused` : ""} · reason recorded on each`,
        Object.keys(bad).length > 0);
      setSel((s) => new Set([...s].filter((k) => !todo.some((i) => i.key === k))));
      if (okDraftIds.length > 0) {
        const refreshed = await Promise.all(okDraftIds.map(async (id) => [id, await a.getDraft(id).catch(() => null)] as const));
        const byId = new Map<string, Draft | null>(refreshed);
        setData((cur) => {
          if (!cur) return cur;
          const nextDrafts: Draft[] = [];
          for (const d of cur.drafts) {
            const upd = byId.has(d.id) ? byId.get(d.id)! : d;
            if (upd && OPEN.has(upd.status) && openDecisions(upd).count > 0) nextDrafts.push(upd);
          }
          return { ...cur, drafts: nextDrafts };
        });
      }
      decisionsChanged();
    } catch (e) { toast(e instanceof Error ? e.message : String(e), true); }
    finally { setBusy(null); }
  }, [reasons, toast]);

  const addRule = async (g: QGroup, pct: number | null, reason: string) => {
    if (!g.rule) return;
    setBusy(`rule:${g.key}`);
    try {
      const r = await (await api()).addReviewRule(g.rule, pct, reason.trim() || null);
      const lines = r.applied.reduce((a, x) => a + x.refs.length, 0);
      toast(`Rule added: ${r.rule.name} · confirmed ${pl(lines, "line")} on ${pl(r.applied.length, "part")}`);
      setRuleFor(null);
      await load();
      decisionsChanged();
    } catch (e) { toast(e instanceof Error ? e.message : String(e), true); }
    finally { setBusy(null); }
  };

  // keys: n / Shift+N next / previous decision, space select, a confirm, Enter open the part
  const flat = useMemo(() => groups.flatMap((g) => g.items.map((i) => ({ g, i }))), [groups]);
  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable)) return;
      if (e.ctrlKey || e.metaKey || e.altKey || !flat.length) return;
      const at = flat.findIndex((x) => x.i.key === focus);
      if (e.key === "n" || e.key === "N") {
        e.preventDefault();
        const back = e.shiftKey;
        const nx = at < 0 ? (back ? flat.length - 1 : 0) : (at + (back ? -1 : 1) + flat.length) % flat.length;
        const { g, i } = flat[nx];
        setOpen((s) => (s.has(g.key) ? s : new Set(s).add(g.key)));
        setFocus(i.key);
        setTimeout(() => document.querySelector(`[data-qkey="${CSS.escape(i.key)}"]`)?.scrollIntoView({ block: "nearest" }), 20);
        return;
      }
      if (at < 0) return;
      const { g, i } = flat[at];
      if (e.key === " ") { e.preventDefault(); pick(g, g.items.indexOf(i), e.shiftKey); }
      else if (e.key === "a") {
        e.preventDefault();
        if (!i.bulk) { toast(`${i.part}: ${i.oneByOne ?? "decide on the part"}`, true); return; }
        void confirm(g, [i]);
      } else if (e.key === "Enter") { e.preventDefault(); location.hash = `#/drafts/${encodeURIComponent(i.draft.id)}`; }
    };
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  }, [flat, focus, confirm, pick, toast]);

  return (
    <div className="page decisions-page">
      <div className="page-head">
        <div className="ph-title">
          <h1>Decisions</h1>
          <div className="muted">
            {data ? (
              rawTotal > 0 && rawTotal !== total
                ? <>{pl(rawTotal, "open decision")} ({pl(total, "card")}) on {pl(parts, "open part")}{project ? <> in <b>{project}</b></> : null}, grouped by cause. </>
                : <>{pl(total, "open decision")} on {pl(parts, "open part")}{project ? <> in <b>{project}</b></> : null}, grouped by cause. </>
            ) : null}
            Confirm a group with one reason, or fix it once in Shop.
          </div>
        </div>
        <div className="spacer" />
        <div className="q-keys muted" aria-label="Keyboard">
          <span><kbd>n</kbd> next</span><span><kbd>⇧</kbd><kbd>n</kbd> back</span><span><kbd>space</kbd> select</span>
          <span><kbd>a</kbd> confirm</span><span><kbd>↵</kbd> open part</span>
        </div>
      </div>

      {activeDash && <ActiveProjectStrip dashboard={activeDash} onClear={() => setProject("")} />}

      <div className="toolbar">
        <div className="searchbox">
          <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><circle cx="7" cy="7" r="4.5" stroke="currentColor" strokeWidth="1.5" fill="none" /><path d="M10.5 10.5L14 14" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>
          <input
            value={q}
            placeholder={project ? `Search decisions in ${project}…` : "Part number, description, cause, project"}
            aria-label="Search open decisions"
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Escape") setQ(""); }}
          />
        </div>
        {projectList.length > 0 && (
          <select className="select" value={project} onChange={(e) => setProject(e.target.value)} aria-label="Filter decisions by project">
            <option value="">All projects ({props.projectsOverview?.totals.parts.decisions ?? 0})</option>
            {projectList.map((p) => <option key={p.name} value={p.name}>{projectOptionLabel(p, "decisions")}</option>)}
          </select>
        )}
        <select className="select" value={sort} onChange={(e) => setSort(e.target.value as DecisionSort)} aria-label="Sort decisions">
          <option value="count">Most decisions</option>
          <option value="project">Project (A–Z)</option>
          <option value="part">Part number</option>
        </select>
        {(project || q.trim()) && (
          <button type="button" className="btn small ghost" onClick={() => { setProject(""); setQ(""); }}>Clear filters</button>
        )}
      </div>

      {err && <div className="card q-err"><b>Could not load the decisions</b><div>{err}</div><button className="btn small" onClick={() => void load()}>Retry</button></div>}
      {data && data.failedIds.length > 0 && (
        <div className="card q-err" role="alert">
          <b>{pl(data.failedIds.length, "part")} could not be loaded</b>
          <div className="faint">Partial queue shown ({data.failedIds.slice(0, 5).join(", ")}{data.failedIds.length > 5 ? "…" : ""}).</div>
          <button className="btn small" onClick={() => void load()}>Retry</button>
        </div>
      )}
      {data?.meFailed && (
        <div className="warn-box" role="status">Could not verify your role — "Always accept this kind" rule creation is disabled.</div>
      )}
      {!data && !err && <div className="card shop-sk"><div className="sk-line" style={{ width: "40%" }} /><div className="sk-line" style={{ width: "70%" }} /><div className="sk-line" style={{ width: "55%" }} /></div>}
      {data?.loading && <div className="muted q-loading" aria-live="polite">Loading parts… {data.drafts.length ? `${pl(data.drafts.length, "part")} so far` : ""}</div>}
      {data && !data.loading && !groups.length && data.failedIds.length === 0 && <div className="card q-empty">Nothing to decide. Every open part is ready for approval.</div>}

      <div className="q-groups">
        {groups.map((g) => {
          const isOpen = open.has(g.key);
          const bulkItems = g.items.filter((i) => i.bulk);
          const picked = g.items.filter((i) => sel.has(i.key));
          const target = picked.length ? picked : bulkItems;
          const reason = reasonOf(g);
          const shopFirst = !!g.shop;
          const allPicked = bulkItems.length > 0 && bulkItems.every((i) => sel.has(i.key));
          const confirmLabel = picked.length ? `Confirm ${picked.length} selected` : bulkItems.length === g.items.length ? "Confirm all as drafted" : `Confirm ${bulkItems.length} as drafted`;
          return (
            <section key={g.key} className={`card q-group${isOpen ? " open" : ""}${shopFirst ? " shop-first" : ""}`} aria-label={g.title}>
              <div className="q-head">
                <button className="q-toggle" aria-expanded={isOpen} onClick={() => toggleGroup(g.key)}>
                  <svg className="caret" width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M4.5 2.5L8 6l-3.5 3.5" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" /></svg>
                  <span className="q-title">{g.title}</span>
                  <span className="chip neutral">{groupCount(g)}</span>
                </button>
                <div className="spacer" />
                <div className="q-actions">
                  {g.shop && (
                    <a className="btn small primary" href={g.shop.href} onClick={() => rememberReturn("#/decisions", "Decisions")}>
                      {g.shop.label.startsWith("Set in Shop") ? g.shop.label : `Set in Shop: ${g.shop.label}`} <span aria-hidden="true">→</span>
                    </a>
                  )}
                  {g.rule && approver && (
                    <button className="btn small" aria-pressed={ruleFor === g.key} onClick={() => { setRuleFor(ruleFor === g.key ? null : g.key); setOpen((s) => new Set(s).add(g.key)); }}>
                      Always accept this kind
                    </button>
                  )}
                  {bulkItems.length > 0 && (
                    <button className={`btn small${shopFirst ? "" : " primary"}`} disabled={busy === g.key}
                      onClick={() => { if (!isOpen || !reasonOk(reason)) { setOpen((s) => new Set(s).add(g.key)); } void confirm(g, target); }}>
                      {busy === g.key ? "Confirming…" : confirmLabel}
                    </button>
                  )}
                  {!bulkItems.length && <span className="muted q-onpart">Decide on each part</span>}
                </div>
              </div>
              <div className="q-why muted">{g.why}</div>

              {isOpen && (
                <div className="q-body">
                  {ruleFor === g.key && g.rule && (
                    <RuleForm group={g} busy={busy === `rule:${g.key}`} onCancel={() => setRuleFor(null)} onAdd={(pct, r) => void addRule(g, pct, r)} />
                  )}
                  {bulkItems.length > 0 && (
                    <div className="q-reason">
                      <label htmlFor={`reason-${g.key}`}>Reason, recorded on every line</label>
                      <input id={`reason-${g.key}`} value={reason} placeholder={g.suggest || "What you checked"}
                        onChange={(e) => setReasons((r) => ({ ...r, [g.key]: e.target.value }))}
                        onKeyDown={(e) => { if (e.key === "Enter") void confirm(g, target); if (e.key === "Escape") (e.target as HTMLInputElement).blur(); }} />
                      {g.suggest && reason !== g.suggest && <button className="btn small ghost" onClick={() => setReasons((r) => ({ ...r, [g.key]: g.suggest }))}>{g.suggest}</button>}
                      {recentReason() && recentReason() !== g.suggest && reason !== recentReason() && (
                        <button className="btn small ghost" onClick={() => setReasons((r) => ({ ...r, [g.key]: recentReason() }))}>{recentReason()}</button>
                      )}
                    </div>
                  )}
                  <div className="q-lines" role="list">
                    {bulkItems.length > 1 && (
                      <label className="q-all">
                        <input type="checkbox" checked={allPicked} ref={(el) => { if (el) el.indeterminate = !allPicked && picked.length > 0; }}
                          onChange={() => setSel((s) => { const n = new Set(s); for (const i of bulkItems) { if (allPicked) n.delete(i.key); else n.add(i.key); } return n; })} />
                        <span>Select all {bulkItems.length}</span>
                        <span className="faint">shift-click selects a range</span>
                      </label>
                    )}
                    {g.items.map((it, idx) => (
                      <div key={it.key} role="listitem" data-qkey={it.key}
                        className={`q-line${focus === it.key ? " focus" : ""}${sel.has(it.key) ? " picked" : ""}${it.bulk ? "" : " solo"}`}
                        onClick={() => setFocus(it.key)}>
                        <input type="checkbox" disabled={!it.bulk} checked={sel.has(it.key)} aria-label={`Select ${it.part} ${it.card.subject}`}
                          onClick={(e) => { e.stopPropagation(); pick(g, idx, e.shiftKey); setFocus(it.key); }} onChange={() => {}} />
                        <a className="num q-part" href={withProjectHash(`#/drafts/${encodeURIComponent(it.draft.id)}`, project)} onClick={(e) => e.stopPropagation()}>{it.part}</a>
                        {!project && it.draft.part.project && <span className="proj-badge">{it.draft.part.project}</span>}
                        <span className="q-subject">{it.card.subject}</span>
                        <span className="q-text">{it.card.title}</span>
                        {it.gap != null && <span className="chip neutral">gap {it.gap}%</span>}
                        {it.oneByOne && <span className="chip warn q-solo" title="Not confirmed in bulk">{it.oneByOne}</span>}
                        {failed[it.key] && <span className="chip err" title={failed[it.key]}>refused: {failed[it.key]}</span>}
                      </div>
                    ))}
                  </div>
                  {g.shopAlso && (
                    <div className="q-also muted">Or set it at the source: <a href={g.shopAlso.href} onClick={() => rememberReturn("#/decisions", "Decisions")}>{g.shopAlso.label} →</a></div>
                  )}
                </div>
              )}
            </section>
          );
        })}
      </div>
    </div>
  );
}

function RuleForm(props: { group: QGroup; busy: boolean; onCancel: () => void; onAdd: (pct: number | null, reason: string) => void }) {
  const g = props.group;
  const ceil = gapCeiling(g);
  const [pct, setPct] = useState(String(ceil ?? 15));
  const [reason, setReason] = useState("");
  const gap = g.rule === "estimate_gap";
  const n = Number(pct);
  const pctOk = !gap || (n > 0 && n <= 100);
  const covered = gap ? g.items.filter((i) => i.bulk && i.gap != null && i.gap <= n).length : g.items.filter((i) => i.bulk).length;
  return (
    <div className="q-rule">
      <div className="q-rule-head"><b>Always accept this kind</b><span className="muted">{RULE_HELP[g.rule!]}</span></div>
      <div className="q-rule-row">
        {gap && (
          <label className="q-pct">Gaps up to
            <input type="number" min={1} max={100} step={1} value={pct} onChange={(e) => setPct(e.target.value)} aria-invalid={!pctOk} />%
          </label>
        )}
        <input className="q-rule-reason" value={reason} placeholder="Why (optional), kept with the rule" onChange={(e) => setReason(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && pctOk) props.onAdd(gap ? n : null, reason); if (e.key === "Escape") props.onCancel(); }} />
        <button className="btn small primary" disabled={!pctOk || props.busy} onClick={() => props.onAdd(gap ? n : null, reason)}>
          {props.busy ? "Adding…" : "Add rule"}
        </button>
        <button className="btn small ghost" onClick={props.onCancel}>Cancel</button>
      </div>
      <div className="faint q-rule-note">
        Covers {pl(covered, "line")} here when nothing else is open on the line. Never covers critical or print lines, failed checks, the drawing or approval. Delete it under Shop › Review rules.
      </div>
    </div>
  );
}
