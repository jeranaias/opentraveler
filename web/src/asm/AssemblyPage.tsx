// One assembly: the step player on the left, review tabs on the right
// (To decide · Structure · Routing · Kits · Work instructions · Drawing · Travelers · History)
// and the roll-ups (hours by work centre, cost, critical-path lead time, mass and CG).

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ApiError } from "../api";
import { StatusChip } from "../components/Chips";
import { Dialog } from "../components/Dialog";
import { MIN_WAIVER_REASON, waiverReasonOk } from "../flags";
import { fmtTime } from "../format";
import { pokeQueue, useStoreVersion } from "../live";
import { shopApi } from "../shopApi";
import type { DraftStatus, Me } from "../types";
import { asmApi, asmOutputUrl, type OutputName } from "./api";
import {
  approveBlock, blocking, consumedBy, formatMoney, historyDetail, hourSplit,
  kitsByPartner, limitLabel, moveOp, opMinutes, opParts, signedMassDeltaPct,
} from "./logic";
import { StepPlayer } from "./StepPlayer";
import type { AsmQuestion, AssemblyView, CheckResult, DfaCategory, HistoryRow, Scene } from "./types";
import "./asm.css";

export type AsmTab = "decide" | "dfa" | "structure" | "routing" | "kits" | "wi" | "drawing" | "travelers" | "history";
const TABS: { id: AsmTab; label: string }[] = [
  { id: "decide", label: "To decide" }, { id: "dfa", label: "DFA" }, { id: "structure", label: "Structure" },
  { id: "routing", label: "Routing" }, { id: "kits", label: "Kits" }, { id: "wi", label: "Work instructions" },
  { id: "drawing", label: "Drawing" }, { id: "travelers", label: "Travelers" }, { id: "history", label: "History" },
];
const VALID_TABS = new Set<AsmTab>(TABS.map((t) => t.id));
const TAB_ALIASES: Record<string, AsmTab> = { gates: "decide", docs: "drawing" };

/** Parse ?tab= from hash or query string (mapping deep-link aliases like gates -> decide, docs -> drawing). */
export function parseAsmTab(hash: string, search = ""): AsmTab {
  const raw = (/[?&]tab=([a-z_]+)/i.exec(hash)?.[1] ?? /[?&]tab=([a-z_]+)/i.exec(search)?.[1] ?? "").toLowerCase();
  if (Object.prototype.hasOwnProperty.call(TAB_ALIASES, raw)) return TAB_ALIASES[raw];
  return VALID_TABS.has(raw as AsmTab) ? (raw as AsmTab) : "decide";
}

const KIND_LABEL: Record<string, string> = { bench: "Bench", bond: "Bond", cure: "Cure", paint: "Paint", kit_out: "Kit-out", test: "Test", inspect: "Inspect" };
const WAIVER_ROLES = ["approver", "chief_engineer", "qa_lead", "manufacturing_engineer"];

interface Props {
  id: string;
  me: Me | null;
  erpLabel?: string;
  toast: (m: string, err?: boolean) => void;
  initialView?: AssemblyView;
  initialScene?: Scene;
  initialCurrency?: string | null;
  initialTab?: AsmTab;
}

type Ask = { title: string; label: string; confirm: string; run: (reason: string) => Promise<unknown>; optional?: boolean };

export function AssemblyPage({ id, me, erpLabel: erpLabelProp, toast, initialView, initialScene, initialCurrency, initialTab }: Props) {
  const erpLabel = erpLabelProp || "ERP";
  const [v, setV] = useState<AssemblyView | null>(initialView ?? null);
  const [scene, setScene] = useState<Scene | null>(initialScene ?? null);
  const [shopCurrency, setShopCurrency] = useState<string | null>(initialCurrency ?? null);
  const [err, setErr] = useState<string | null>(null);
  const [tab, setTab] = useState<AsmTab>(() => initialTab ?? (typeof location !== "undefined" ? parseAsmTab(location.hash, location.search) : "decide"));
  const [seq, setSeq] = useState<number | null>(() =>
    initialView ? [...initialView.operations].sort((x, y) => x.seq - y.seq)[0]?.seq ?? null : null);
  const [ask, setAsk] = useState<Ask | null>(null);
  const [waiveCheck, setWaiveCheck] = useState<CheckResult | null>(null);
  const [releasing, setReleasing] = useState(false);

  const selectTab = useCallback((next: AsmTab) => {
    setTab(next);
    if (typeof window === "undefined") return;
    const base = `#/assemblies/${encodeURIComponent(id)}`;
    const target = next === "decide" ? base : `${base}?tab=${next}`;
    if (location.hash !== target) history.pushState(null, "", target);
  }, [id]);

  // Sync active tab with ?tab= on hashchange / browser Back & Forward
  useEffect(() => {
    if (typeof window === "undefined") return;
    const sync = () => setTab(parseAsmTab(location.hash, location.search));
    window.addEventListener("hashchange", sync);
    window.addEventListener("popstate", sync);
    return () => {
      window.removeEventListener("hashchange", sync);
      window.removeEventListener("popstate", sync);
    };
  }, []);

  const load = useCallback(async () => {
    if (initialView && initialScene) return;
    try {
      const a = await asmApi();
      const [view, sc] = await Promise.all([a.get(id), a.scene(id)]);
      setV(view); setScene(sc); setErr(null);
      setSeq((s) => (s != null && view.operations.some((o) => o.seq === s) ? s : [...view.operations].sort((x, y) => x.seq - y.seq)[0]?.seq ?? null));
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
  }, [id, initialView, initialScene]);
  useEffect(() => { void load(); }, [load]);

  // Fetch shop currency once unless supplied by view/props
  useEffect(() => {
    if (initialCurrency !== undefined) return;
    let off = false;
    void shopApi().then((s) => s.get()).then((sv) => {
      if (!off && sv.shop.currency) setShopCurrency(sv.shop.currency);
    }).catch(() => {});
    return () => { off = true; };
  }, [initialCurrency]);

  // the app's one /queue poller: when the store version moves (a release finished, another
  // reviewer changed something), fetch the view again; the scene only when the content changed
  const version = useStoreVersion();
  const seen = useRef<number | null>(null);
  const prevStatus = useRef<string | null>(null);
  const viewRef = useRef(v);
  viewRef.current = v;
  useEffect(() => {
    if (version == null) return;
    if (seen.current == null) { seen.current = version; return; }
    if (version === seen.current) return;
    seen.current = version;
    void (async () => {
      try {
        const a = await asmApi();
        const view = await a.get(id);
        const cur = viewRef.current;
        const mbomChanged = !cur || cur.revision !== view.revision
          || cur.mbom.lines.length !== view.mbom.lines.length
          || cur.operations.length !== view.operations.length
          || JSON.stringify(cur.mbom) !== JSON.stringify(view.mbom);
        const sc = mbomChanged ? await a.scene(id).catch(() => null) : null;
        if (sc) setScene(sc);
        setV((prev) => {
          if (prev && prev.revision === view.revision && prev.status === view.status
            && prev.approval_sha256 === view.approval_sha256 && !mbomChanged
            && prev.questions.length === view.questions.length
            && prev.questions.filter((q) => q.status === "answered").length === view.questions.filter((q) => q.status === "answered").length
            && (prev.waivers?.length ?? 0) === (view.waivers?.length ?? 0)
            && (prev.suggestions?.filter((s) => s.status !== "suggested").length ?? 0) === (view.suggestions?.filter((s) => s.status !== "suggested").length ?? 0)
            && prev.serials.length === view.serials.length
            && JSON.stringify(prev.checks) === JSON.stringify(view.checks)
            && JSON.stringify(prev.operations) === JSON.stringify(view.operations)) return prev;
          return view;
        });
      } catch { /* the next version change tries again */ }
    })();
  }, [version, id]);
  useEffect(() => {
    if (!v) return;
    const was = prevStatus.current;
    prevStatus.current = v.status;
    // done: it went through "releasing", or finished before the first refetch saw that
    if (v.status === "releasing" || !(was === "releasing" || (was === "approved" && releasing))) return;
    setReleasing(false);
    if (v.status === "released") toast("Released");
    else toast("Release did not finish: the reason is in History", true);
  }, [v, toast, releasing]);

  /** run a change; the view it returns replaces the page's, and the scene follows */
  const act = useCallback(async (f: () => Promise<AssemblyView | unknown>, ok?: string) => {
    try {
      const r = await f();
      if (r && typeof r === "object" && "operations" in r) {
        let sc: Scene | null = null;
        try {
          sc = await (await asmApi()).scene(id);
        } catch (se) {
          setV(r as AssemblyView);
          toast(`Saved change, but 3D scene refresh failed: ${se instanceof Error ? se.message : String(se)}`, true);
          return true;
        }
        setScene(sc);
        setV(r as AssemblyView);
      }
      if (ok) toast(ok);
      return true;
    } catch (e) {
      toast(e instanceof ApiError || e instanceof Error ? e.message : String(e), true);
      return false;
    }
  }, [id, toast]);

  if (err) return <div className="page"><div className="err-box">{err}</div><a href="#/assemblies" className="btn">Back to assemblies</a></div>;
  if (!v || !scene) return <div className="review"><div className="topbar"><div className="sk-line" style={{ width: 220 }} /></div><div className="split"><div className="left" /><div className="right" /></div></div>;

  const root = v.mbom.items[v.root];
  const block = approveBlock(v);
  const approver = !!me && (me.mode === "local" || (me.roles ?? []).includes("approver"));
  const openQ = v.questions.filter((q) => q.status !== "answered");
  const pendingSug = (v.suggestions ?? []).filter((s) => s.status === "suggested");
  const failing = blocking(v.checks);
  const dfaCount = v.dfa?.counts?.total ?? v.dfa?.findings?.length ?? 0;
  const count = (t: AsmTab) => (t === "decide" ? openQ.length + pendingSug.length + failing.length : t === "dfa" ? dfaCount : 0);
  const currency = v.currency ?? v.rollup.cost.currency ?? shopCurrency;

  return (
    <div className="review asm-page">
      <div className="topbar">
        <a href="#/assemblies" className="btn icon ghost" title="Back to assemblies" aria-label="Back to assemblies">
          <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><path d="M9 2L4 7l5 5" stroke="currentColor" strokeWidth="1.6" fill="none" strokeLinecap="round" /></svg>
        </a>
        <div className="title">
          <span className="pn"><span className="num">{v.root}</span><span className="rev-chip">rev {v.revision}</span><StatusChip s={v.status as DraftStatus} />
            <span className="rev-chip" title={v.sequence_source === "imported" ? "Routing seeded from the shop's build sequence" : "Build order drafted by rule: confirm or reorder"}>
              {v.sequence_source === "imported" ? "Shop sequence" : "Drafted order"}</span></span>
          <span className="sub">{root?.description}{v.project ? ` · ${v.project}` : ""} · {v.rollup.counts.lines} lines · {v.rollup.counts.sub_assemblies} sub-assemblies · {v.operations.length} ops</span>
        </div>
        <div className="spacer" />
        {(v.status === "drafted" || v.status === "in_review") && (
          <span className="tip" data-tip={block ?? (!me ? "Sign in required (identity unresolved)" : !approver ? "Approval needs the approver role" : undefined)}>
            <button className="btn primary" disabled={!!block || !approver} onClick={() => setAsk({
              title: "Approve assembly", label: "Note (optional)", confirm: "Approve", optional: true,
              run: (r) => act(async () => (await asmApi()).approve(id, r || undefined), "Approved"),
            })}>Approve…</button>
          </span>
        )}
        {v.status === "approved" && (
          <span className="tip" data-tip={!me ? "Sign in required (identity unresolved)" : !approver ? "Release needs the approver role" : undefined}>
            <button className="btn primary" disabled={!approver || releasing} onClick={async () => {
              setReleasing(true);
              // the release runs on the server; the /queue poller polls fast while it does and
              // the page refetches when it ends (see the version effect above)
              const ok = await act(async () => {
                const a = await asmApi();
                await a.release(id);
                pokeQueue();
                return a.get(id);
              });
              if (!ok) setReleasing(false);
            }}>{releasing ? "Releasing…" : `Release to ${erpLabel}`}</button>
          </span>
        )}
      </div>

      <div className="exports-bar" role="toolbar" aria-label="Assembly exports">
        <span className="eb-label">Exports</span>
        <Docs v={v} inline items={[
          ["ebom.csv", "EBOM CSV"],
          ["mbom.csv", "MBOM CSV"],
          ["kits.pdf", "Kit Pick List (PDF)"],
          ["kits.csv", "Kit Pick List (CSV)"],
          ["traveler-preview.pdf", "DRAFT Preview Traveler (PDF)"],
        ]} />
      </div>

      {v.status === "releasing" && (
        <div className="review-state"><div className="rs-row"><b>Releasing</b> to {v.release?.backend === "mock" ? `the mock ${erpLabel}` : erpLabel}: writing the make methods, then reading them back</div></div>
      )}
      {(v.status === "released" || v.status === "approved") && (
        <div className="review-state">
          {v.status === "approved" && <div className="rs-row ok"><b>Approved</b> by {v.approved_by} on {fmtTime(v.approved_at)} <span className="faint num">· content {v.approval_sha256?.slice(0, 12)}</span></div>}
          {v.status === "released" && v.release && (
            <div className="rs-row ok"><b>Released</b> {v.release.backend === "mock" ? `to the mock ${erpLabel}` : `to ${erpLabel}`} by {v.release.by} on {fmtTime(v.release.at)}
              <span className="faint"> · {Object.keys((v.release.result?.methods as Record<string, string>) ?? {}).length} make methods · {(() => {
                const rb = v.release.result?.readback_diff;
                if (!Array.isArray(rb)) return <span className="warn-text">read-back not verified</span>;
                return rb.length ? <span className="warn-text">read-back differs ({rb.length})</span> : "read-back clean";
              })()}</span></div>
          )}
          {v.release_summary && (
            <div className="rs-row">
              <b>Release gates</b>: <span className="num">{v.release_summary.gates_passed.length}</span> passed
              {v.release_summary.gates_waived.length > 0 && (
                <> · <span className="chip warn">{v.release_summary.gates_waived.length} waived</span> <span className="faint">({v.release_summary.waivers.map((w) => `${w.gate} by ${w.by}`).join(", ")})</span></>
              )}
              {v.release_summary.gates_warned.length > 0 && <> · <span className="faint">{v.release_summary.gates_warned.length} warn</span></>}
            </div>
          )}
        </div>
      )}

      <div className="split asm-split">
        <div className="left">
          <StepPlayer view={v} scene={scene} seq={seq} onStep={setSeq} />
        </div>
        <div className="right">
          <Rollups v={v} currency={currency} />
          <div className="tabs" role="tablist">
            {TABS.map((t) => {
              const c = count(t.id);
              return (
                <button key={t.id} role="tab" aria-selected={tab === t.id} className={`tab${tab === t.id ? " active" : ""}`} onClick={() => selectTab(t.id)}>
                  {t.label}{c ? <span className="count warn">{c}</span> : null}
                </button>
              );
            })}
          </div>
          <div className="tabbody asm-body">
            {tab === "decide" && <DecideTab v={v} act={act} block={block} approver={approver} setAsk={setAsk} onWaive={setWaiveCheck} />}
            {tab === "dfa" && <DfaTab v={v} onOp={(s) => { setSeq(s); }} />}
            {tab === "structure" && <StructureTab v={v} act={act} setAsk={setAsk} onOp={(s) => { setSeq(s); }} />}
            {tab === "routing" && <RoutingTab v={v} seq={seq} onSeq={setSeq} act={act} setAsk={setAsk} />}
            {tab === "kits" && <KitsTab v={v} />}
            {tab === "wi" && <WiTab v={v} seq={seq} onSeq={setSeq} />}
            {tab === "drawing" && <DrawingTab v={v} />}
            {tab === "travelers" && <TravelersTab v={v} act={act} />}
            {tab === "history" && <HistoryTab id={id} v={v} />}
          </div>
        </div>
      </div>
      {ask && <AskDialog ask={ask} onClose={() => setAsk(null)} />}
      {waiveCheck && <WaiveGateDialog check={waiveCheck} v={v} me={me} act={act} onClose={() => setWaiveCheck(null)} />}
    </div>
  );
}

// ---------------------------------------------------------------- roll-ups

function Rollups({ v, currency }: { v: AssemblyView; currency?: string | null }) {
  const r = v.rollup;
  const hrs = Object.entries(r.hours).filter(([, h]) => h.hours > 0).sort((a, b) => b[1].hours - a[1].hours);
  const tot = hrs.reduce((a, [, h]) => a + h.hours, 0) || 1;
  const split = hourSplit(v);
  const mass = r.mass.kg;
  const declared = v.declared_mass_kg;
  const massDelta = signedMassDeltaPct(mass, declared);
  const massDeltaText = massDelta != null ? `${massDelta >= 0 ? "+" : ""}${massDelta.toFixed(1)}%` : null;
  const cur = currency ?? v.currency ?? r.cost.currency ?? null;
  return (
    <div className="asm-roll">
      <div className="ar-hours" title="Hours by work centre (attended touch labour separated from unattended cure), for one product">
        <div className="ar-k">
          Attended labour <b className="num">{split.attended.toFixed(1)} h</b>
          <span className="faint"> · Unattended cure <span className="num">{split.unattended.toFixed(1)} h</span> · Total <span className="num">{split.total.toFixed(1)} h</span></span>
        </div>
        <div className="ar-bar">
          {hrs.map(([wc, h], i) => {
            const cureH = h.cure_hours ?? Math.max(0, h.hours - h.labour_hours);
            return (
              <span key={wc} className={`ar-seg c${i % 6}`} style={{ width: `${(h.hours / tot) * 100}%` }}
                title={`${wc} ${h.name}: ${h.hours.toFixed(2)} h total (attended ${h.labour_hours.toFixed(2)} h, unattended cure ${cureH.toFixed(2)} h)`} />
            );
          })}
        </div>
        <div className="ar-legend">{hrs.slice(0, 5).map(([wc, h], i) => <span key={wc}><i className={`c${i % 6}`} />{h.name || wc} <span className="num">{h.hours.toFixed(1)}</span></span>)}</div>
      </div>
      <div className="ar-fact" title={`Parts ${formatMoney(r.cost.parts, cur)} + labour ${formatMoney(r.cost.labour, cur)} + consumables ${formatMoney(r.cost.consumables, cur)}${r.cost.unpriced.length ? `; unpriced: ${r.cost.unpriced.join(", ")}` : ""}`}>
        <span className="ar-l">Cost{cur ? ` (${cur.toUpperCase()})` : ""}</span><b className="num">{formatMoney(r.cost.total, cur)}</b>
        <span className="faint">{r.cost.unpriced.length ? `${r.cost.unpriced.length} unpriced` : "all priced"}</span>
      </div>
      <div className="ar-fact" title={`Longest material lead ${r.lead.material_days} d${r.lead.material_item ? ` (${r.lead.material_item})` : ""} + build ${r.lead.build_hours.toFixed(1)} h along ${r.lead.critical_path.join(" → ")}`}>
        <span className="ar-l">Lead time</span><b className="num">{r.lead.total_days.toFixed(1)} d</b>
        <span className="faint">critical: {r.lead.critical_path.slice(0, 2).join(" → ")}{r.lead.critical_path.length > 2 ? " …" : ""}</span>
      </div>
      <div className={`ar-fact${massDelta != null && Math.abs(massDelta) > v.mass_tol_pct ? " warn" : ""}`} title={r.mass.cg_mm ? `CG x ${r.mass.cg_mm[0]}, y ${r.mass.cg_mm[1]}, z ${r.mass.cg_mm[2]} mm${r.mass.missing.length ? `; no mass: ${r.mass.missing.join(", ")}` : ""}` : "No CG"}>
        <span className="ar-l">Mass</span><b className="num">{mass.toFixed(2)} kg</b>
        <span className="faint">{declared ? `declared ${declared} kg (${massDeltaText})` : r.mass.missing.length ? `${r.mass.missing.length} item${r.mass.missing.length > 1 ? "s" : ""} without mass` : "CG " + (r.mass.cg_mm ?? []).map((x) => x.toFixed(0)).join(", ")}</span>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- To decide

const WAIVABLE_GATES = new Set(["ASM-08", "ASM-09", "ASM-10", "ASM-11", "ASM-12", "ASM-13"]);

function DecideTab({ v, act, block, approver, setAsk, onWaive }: {
  v: AssemblyView; act: (f: () => Promise<unknown>, ok?: string) => Promise<boolean>;
  block: string | null; approver: boolean; setAsk: (a: Ask) => void; onWaive: (c: CheckResult) => void;
}) {
  const open = v.questions.filter((q) => q.status !== "answered");
  const answered = v.questions.filter((q) => q.status === "answered");
  const pendingSugs = (v.suggestions ?? []).filter((s) => s.status === "suggested");
  const failing = blocking(v.checks);
  const minor = v.checks.filter((c) => !c.ok && !failing.includes(c));
  const waivers = v.waivers ?? [];
  const editable = v.status === "drafted" || v.status === "in_review";
  return (
    <div className="asm-decide">
      {v.status === "approved" && (
        <div className="dc-empty muted">Approved (hash-bound) — suggestions, waivers, MBOM, and routing are locked until reopened.</div>
      )}
      {open.length === 0 && pendingSugs.length === 0 && failing.length === 0 && (
        <div className="dc-empty"><b>Nothing to decide.</b> <span className="muted">{block ? block : v.status === "drafted" || v.status === "in_review" ? "Every check passes: review the routing and approve." : `Assembly is ${v.status}.`}</span></div>
      )}
      {open.map((q) => <QuestionCard key={q.id} q={q} v={v} editable={editable} act={act} />)}
      {pendingSugs.length > 0 && (
        <div className="asm-checks asm-sugs">
          <div className="asm-sugs-h">
            <span className="ar-k">Suggested by proposer ({pendingSugs.length}) — confirm before release</span>
            {editable && (
              <button className="btn small primary" onClick={() => void act(async () => (await asmApi()).confirmAllSuggestions(v.id), `Confirmed ${pendingSugs.length} suggestion(s)`)}>Confirm all</button>
            )}
          </div>
          {pendingSugs.map((s) => (
            <div key={s.id} className="asm-srow">
              <span className="chip accent">{s.kind}</span>
              <div className="asm-smain">
                <div><b>{s.summary}</b> <span className="rchip">{s.confidence}</span></div>
                {s.reason && <div className="faint">{s.reason}</div>}
              </div>
              {editable && (
                <div className="asm-sacts">
                  <button className="btn small primary" onClick={() => void act(async () => (await asmApi()).confirmSuggestion(v.id, s.id), "Suggestion confirmed")}>Confirm</button>
                  <button className="btn small" onClick={() => setAsk({
                    title: `Reject suggestion`, label: "Reason (clears the guessed value on the op)", confirm: "Reject",
                    run: (reason) => act(async () => (await asmApi()).rejectSuggestion(v.id, s.id, reason), "Suggestion rejected"),
                  })}>Reject</button>
                </div>
              )}
            </div>
          ))}
        </div>
      )}
      {failing.map((c) => (
        <div key={c.id} className="dcard asm-check bad">
          <div className="dc-h">
            <span className="chip err">{c.id}</span><b>{c.name}</b>
            <span className="spacer" />
            {editable && approver && WAIVABLE_GATES.has(c.id) && (
              <button className="btn small" onClick={() => onWaive(c)}>Waive gate…</button>
            )}
          </div>
          <ul>{c.findings.map((f, i) => <li key={i}>{f}</li>)}</ul>
        </div>
      ))}
      {waivers.length > 0 && (
        <div className="asm-checks asm-waivers">
          <div className="ar-k">Release gate waivers ({waivers.length})</div>
          {waivers.map((w) => {
            const wOp = w.op_seq ?? w.op;
            const wRef = w.part_ref ?? w.ref;
            return (
              <div key={w.id} className="asm-wrow">
                <span className="chip warn">{w.gate}</span>
                <span className="num">{w.id}</span>
                <span>{wOp != null ? `Op ${wOp}: ` : ""}{wRef ? `[${wRef}] ` : ""}{w.reason}</span>
                <span className="faint">by <b>{w.by}</b>{w.role ? ` (${w.role})` : ""} · {fmtTime(w.at)}</span>
                {editable && approver && (
                  <button className="linkbtn" onClick={() => setAsk({
                    title: `Revoke waiver ${w.id}`, label: "Reason for revoking", confirm: "Revoke",
                    run: (reason) => act(async () => (await asmApi()).revokeWaiver(v.id, w.id, reason), `Waiver ${w.id} revoked`),
                  })}>Revoke</button>
                )}
              </div>
            );
          })}
        </div>
      )}
      <div className="asm-checks">
        <div className="ar-k">Checks{v.process_pack ? ` · pack: ${v.process_pack}` : ""}</div>
        {v.checks.map((c) => (
          <div key={c.id} className={`asm-crow${c.ok ? " ok" : c.waived ? " waived" : minor.includes(c) ? " info" : " bad"}`} title={c.findings.join("\n")}>
            <span className="dot" /><span className="num">{c.id}</span><span>{c.name}</span>
            {c.waived && <span className="chip warn">waived</span>}
            {!c.ok && !c.waived && c.mode === "warn" && <span className="rchip">warn</span>}
            {!c.ok && c.findings[0] && <span className="faint">· {c.findings[0]}</span>}
          </div>
        ))}
      </div>
      {answered.length > 0 && (
        <details className="asm-answered">
          <summary>{answered.length} answered</summary>
          {answered.map((q) => <div key={q.id} className="faint">{q.text} → <b>{JSON.stringify(q.answer?.value)}</b> by {q.answer?.by}{q.answer?.reason ? ` (${q.answer.reason})` : ""}</div>)}
        </details>
      )}
    </div>
  );
}

function parsePathRef(ref: string): { opSeq: number | null; line: string } {
  const parts = ref.split(":");
  if (parts[0] === "op" && parts.length >= 2) {
    const n = Number(parts[1]);
    return { opSeq: Number.isFinite(n) ? n : null, line: parts[2] ?? "" };
  }
  return { opSeq: null, line: parts[parts.length - 1] ?? "" };
}

function PathWaypointEditor({ v, q, act, onDone }: {
  v: AssemblyView; q: AsmQuestion; act: (f: () => Promise<unknown>, ok?: string) => Promise<boolean>; onDone: () => void;
}) {
  const parsed = parsePathRef(q.ref);
  const ops = [...v.operations].sort((a, b) => a.seq - b.seq);
  const [opSeq, setOpSeq] = useState<number>(parsed.opSeq ?? ops[0]?.seq ?? 10);
  const curOp = v.operations.find((o) => o.seq === opSeq);
  const [line, setLine] = useState<string>(parsed.line || curOp?.consumes[0]?.line || "");
  const initialPts = curOp?.paths?.[line] ?? [[0, 0, 120], [0, 0, 0]];
  const [rows, setRows] = useState<[string, string, string][]>(() =>
    initialPts.map((p) => [String(p[0] ?? 0), String(p[1] ?? 0), String(p[2] ?? 0)]));
  const loadedOpRef = useRef<number>(opSeq);
  useEffect(() => {
    const nextOp = v.operations.find((o) => o.seq === opSeq);
    const nextLine = (parsed.opSeq === opSeq && parsed.line ? parsed.line : "") || nextOp?.consumes[0]?.line || "";
    const nextPts = nextOp?.paths?.[nextLine] ?? [[0, 0, 120], [0, 0, 0]];
    setLine(nextLine);
    setRows(nextPts.map((p) => [String(p[0] ?? 0), String(p[1] ?? 0), String(p[2] ?? 0)]));
    loadedOpRef.current = opSeq;
  }, [opSeq, v.id]); // eslint-disable-line react-hooks/exhaustive-deps
  const pathStale = loadedOpRef.current !== opSeq;
  const rowsValid = rows.length >= 2 && rows.every((r) => r.every((c) => c.trim() !== "" && Number.isFinite(Number(c))));
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);

  const waypoints = rows.map(([x, y, z]) => [Number(x), Number(y), Number(z)]);
  const validPts = waypoints.length >= 2 && waypoints.every((p) => p.every((n) => Number.isFinite(n)));
  const canSave = validPts && !!line.trim() && !busy;

  const setCell = (idx: number, col: 0 | 1 | 2, val: string) =>
    setRows((r) => r.map((row, i) => (i === idx ? (row.map((c, j) => (j === col ? val : c)) as [string, string, string]) : row)));

  return (
    <div className="path-editor" role="region" aria-label="Edit path waypoints">
      <div className="pe-head">
        <b>Edit Path Waypoints (mm offsets from final seat)</b>
        <button type="button" className="btn small ghost" onClick={onDone}>Close</button>
      </div>
      <div className="pe-meta">
        <label>
          <span>Op</span>
          <select className="select" value={opSeq} onChange={(e) => setOpSeq(Number(e.target.value))}>
            {ops.map((o) => <option key={o.seq} value={o.seq}>Op {o.seq} · {o.title}</option>)}
          </select>
        </label>
        <label>
          <span>MBOM line</span>
          <input className="reason-in num" value={line} placeholder="e.g. L005" onChange={(e) => setLine(e.target.value)} />
        </label>
      </div>
      <div className="pe-rows">
        {rows.map((row, i) => (
          <div key={i} className="pe-row">
            <span className="faint num">#{i + 1}</span>
            <input className="reason-in num" aria-label={`Waypoint ${i + 1} X`} value={row[0]} placeholder="X" onChange={(e) => setCell(i, 0, e.target.value)} />
            <input className="reason-in num" aria-label={`Waypoint ${i + 1} Y`} value={row[1]} placeholder="Y" onChange={(e) => setCell(i, 1, e.target.value)} />
            <input className="reason-in num" aria-label={`Waypoint ${i + 1} Z`} value={row[2]} placeholder="Z" onChange={(e) => setCell(i, 2, e.target.value)} />
            <button type="button" className="btn small ghost" disabled={rows.length <= 2} onClick={() => setRows((r) => r.filter((_, k) => k !== i))}>Remove</button>
          </div>
        ))}
      </div>
      <div className="pe-foot">
        <button type="button" className="btn small" onClick={() => setRows((r) => [...r.slice(0, -1), ["0", "0", "40"], r[r.length - 1] ?? ["0", "0", "0"]])}>+ Add waypoint</button>
        <input className="reason-in grow" placeholder="Reason for updated path" value={reason} onChange={(e) => setReason(e.target.value)} />
        <button type="button" className="btn small primary" disabled={!canSave || pathStale || !rowsValid} onClick={async () => {
          if (pathStale || !rowsValid) return;
          setBusy(true);
          try {
            const ok = await act(async () => (await asmApi()).updateOpPath(v.id, opSeq, line.trim(), waypoints, reason.trim() || undefined), "Insertion path updated");
            if (ok) onDone();
          } finally { setBusy(false); }
        }}>{busy ? "Saving…" : "Save waypoints"}</button>
      </div>
    </div>
  );
}

function QuestionCard({ q, v, editable, act }: { q: AsmQuestion; v: AssemblyView; editable: boolean; act: (f: () => Promise<unknown>, ok?: string) => Promise<boolean> }) {
  const [val, setVal] = useState<string>("");
  const [extra, setExtra] = useState<Record<string, string>>({});
  const [reason, setReason] = useState("");
  const [editPath, setEditPath] = useState(false);
  const send = (value: Record<string, unknown> | null, accept = false) =>
    act(async () => (await asmApi()).answer(v.id, q.id, value, reason || undefined, accept), "Answer recorded");
  const ops = [...v.operations].sort((a, b) => a.seq - b.seq);
  const isPathBlocked = q.code === "path_blocked" || q.code === "feasibility_blocked";
  let control: ReactNode = null;
  if (q.answer_kind === "confirm") {
    control = <button className="btn primary small" onClick={() => void send({ confirm: true })}>Confirm</button>;
  } else if (q.answer_kind === "op") {
    control = <>
      <select className="select" value={val} onChange={(e) => setVal(e.target.value)}>
        <option value="">Pick the op…</option>
        {ops.map((o) => <option key={o.seq} value={o.seq}>Op {o.seq} · {o.title}</option>)}
      </select>
      <button className="btn primary small" disabled={!val} onClick={() => void send({ op: Number(val) })}>{isPathBlocked ? "Move to op" : "Consume there"}</button>
      {!isPathBlocked && (
        <button className="btn small" disabled={!reason.trim()} title="Remove the line from the MBOM (needs a reason)" onClick={() => void send({ remove: true })}>Remove from MBOM</button>
      )}
    </>;
  } else if (q.answer_kind === "work_center") {
    control = <>
      <select className="select" value={val} onChange={(e) => setVal(e.target.value)}>
        <option value="">Pick a work centre…</option>
        {v.shop_work_centers.map((w) => <option key={w.id} value={w.id}>{w.id} · {w.name}</option>)}
      </select>
      <button className="btn primary small" disabled={!val} onClick={() => void send({ work_center_id: val })}>Use it</button>
    </>;
  } else if (q.answer_kind === "fixture") {
    control = <>
      <input className="reason-in" placeholder="Fixture part number" value={val} onChange={(e) => setVal(e.target.value)} list={`fx-${q.id}`} />
      <datalist id={`fx-${q.id}`}>{q.options.map((o) => <option key={o} value={o} />)}</datalist>
      <button className="btn primary small" disabled={!val.trim()} onClick={() => void send({ fixture: val.trim() })}>Add fixture</button>
      {q.code === "no_fixture" && <button className="btn small" onClick={() => void send({ freehand: true })}>Free-hand</button>}
    </>;
  } else if (q.answer_kind === "support") {
    // a part nothing holds when it goes in: a fixture that holds it, a later op, or held by hand
    const at = Number(q.ref.split(":")[1]);
    control = <>
      <select className="select" value={val} onChange={(e) => setVal(e.target.value)}>
        <option value="">Fit it at a later op…</option>
        {ops.filter((o) => o.seq > at).map((o) => <option key={o.seq} value={o.seq}>Op {o.seq} · {o.title}</option>)}
      </select>
      <button className="btn primary small" disabled={!val} onClick={() => void send({ op: Number(val) })}>Move it</button>
      {q.options.length > 0 && (
        <select className="select" value={extra.fx ?? ""} onChange={(e) => setExtra({ ...extra, fx: e.target.value })}>
          <option value="">or a fixture that holds it…</option>
          {q.options.map((o) => <option key={o} value={o}>{v.mbom.items[o]?.description || o}</option>)}
        </select>
      )}
      {extra.fx && <button className="btn small" onClick={() => void send({ fixture: extra.fx })}>Add fixture</button>}
      <button className="btn small" disabled={!reason.trim()} title="Someone or a clamp holds it until it is fixed (needs a reason)" onClick={() => void send({ held: true })}>Held until fixed</button>
    </>;
  } else if (q.answer_kind === "cure_min") {
    control = <>
      <input className="reason-in num" style={{ width: 90 }} inputMode="decimal" placeholder="min" value={val} onChange={(e) => setVal(e.target.value)} />
      <button className="btn primary small" disabled={!(Number(val) > 0)} onClick={() => void send({ cure_min: Number(val) })}>Set cure time</button>
    </>;
  } else if (q.answer_kind === "limit") {
    const f = (k: string, ph: string, w = 80) => <input className="reason-in" style={{ width: w }} placeholder={ph} value={extra[k] ?? ""} onChange={(e) => setExtra({ ...extra, [k]: e.target.value })} />;
    control = <>
      {f("method", "method", 120)}{f("nominal", "nominal")}{f("plus", "+")}{f("minus", "-")}{f("unit", "unit", 60)}{f("limit_text", "or a limit in words", 160)}
      {(() => {
        const out: Record<string, unknown> = {};
        let numInvalid = false;
        for (const [k, x] of Object.entries(extra)) {
          const t = x.trim();
          if (!t) continue;
          if (k === "nominal" || k === "plus" || k === "minus") {
            const n = Number(t);
            if (!Number.isFinite(n)) { numInvalid = true; break; }
            out[k] = n;
          } else {
            out[k] = t;
          }
        }
        const canSubmit = !numInvalid && Object.keys(out).length > 0;
        return (
          <button className="btn primary small" disabled={!editable || !canSubmit}
            title={numInvalid ? "Nominal, +tol, and -tol must be finite numbers" : undefined}
            onClick={() => { if (editable && canSubmit) void send(out); }}>Set limit</button>
        );
      })()}
    </>;
  } else if (q.answer_kind === "part_number") {
    control = <>
      <input className="reason-in" placeholder="Part number" value={val} onChange={(e) => setVal(e.target.value)} />
      <button className="btn primary small" disabled={!val.trim()} onClick={() => void send({ part_number: val.trim() })}>Map</button>
      <button className="btn small" onClick={() => void send({ ignore: true })}>Ignore</button>
    </>;
  }
  return (
    <div className="dcard asm-q">
      <div className="dc-h"><span className="chip warn">{q.code.replace(/_/g, " ")}</span><b>{q.text}</b></div>
      {q.hint && <div className="muted dc-note">{q.hint}</div>}
      {editable && q.status === "proposed" && q.proposal && (
        <div className="asm-prop">
          <span>Proposed by <b>{q.proposal.by}</b>: <code>{JSON.stringify(q.proposal.value)}</code>{q.proposal.reason ? <span className="faint"> · {q.proposal.reason}</span> : null}</span>
          <button className="btn small primary" onClick={() => void send(null, true)}>Accept proposal</button>
        </div>
      )}
      {editable ? (
        <>
          <div className="asm-qrow">
            {control}
            {isPathBlocked && (
              <button type="button" className={`btn small${editPath ? " on" : ""}`} onClick={() => setEditPath((s) => !s)}>
                Edit Path Waypoints
              </button>
            )}
            <input className="reason-in grow" placeholder="Reason (recorded with the answer)" value={reason} onChange={(e) => setReason(e.target.value)} />
          </div>
          {isPathBlocked && editPath && <PathWaypointEditor v={v} q={q} act={act} onDone={() => setEditPath(false)} />}
        </>
      ) : (
        <div className="faint">Read-only while assembly is {v.status}.</div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- Design for assembly (DFA)

const DFA_CATS: { id: DfaCategory; label: string }[] = [
  { id: "overlap", label: "Overlaps" },
  { id: "blocked_path", label: "Blocked paths" },
  { id: "no_access", label: "No access" },
  { id: "no_locator", label: "No locator" },
  { id: "no_fixture_hold", label: "Needs hold / fixture" },
];

function DfaTab({ v, onOp }: { v: AssemblyView; onOp: (s: number) => void }) {
  const [catFilter, setCatFilter] = useState<DfaCategory | "all">("all");
  const [crBase, setCrBase] = useState<((fid: string) => string | null) | null>(null);
  useEffect(() => {
    let off = false;
    void (async () => {
      const a = await asmApi();
      if (!off) setCrBase(() => (fid: string) => a.dfaChangeRequestUrl(v.id, fid));
    })();
    return () => { off = true; };
  }, [v.id]);

  const dfa = v.dfa ?? {
    schema_version: "opentraveler.dfa/1", assembly_id: v.id, root: v.root, revision: v.revision,
    process_pack: v.process_pack ?? "default",
    counts: { overlap: 0, blocked_path: 0, no_access: 0, no_locator: 0, no_fixture_hold: 0, total: 0 },
    findings: [],
  };
  const findings = catFilter === "all" ? dfa.findings : dfa.findings.filter((f) => f.category === catFilter);

  return (
    <div className="asm-dfa">
      <Docs v={v} items={[["dfa.pdf", "DFA Report (PDF)"], ["dfa.html", "HTML"], ["dfa-change-requests.json", "Change requests (JSON)"]]} />
      <div className="dfa-kpis" role="group" aria-label="DFA finding categories">
        {DFA_CATS.map((c) => {
          const n = dfa.counts[c.id] ?? 0;
          const on = catFilter === c.id;
          return (
            <button key={c.id} type="button" className={`dfa-kpi${on ? " on" : ""}${n > 0 ? " has" : ""}`}
              onClick={() => setCatFilter(on ? "all" : c.id)}>
              <span className="dfa-kl">{c.label}</span>
              <b className="num">{n}</b>
            </button>
          );
        })}
      </div>
      {findings.length === 0 ? (
        <div className="dc-empty">
          <b>{dfa.findings.length === 0 ? "No design-for-assembly issues." : "No findings in this category."}</b>{" "}
          <span className="muted">
            {dfa.findings.length === 0
              ? "Every part has a positive locator, clear insertion path, access envelope and support."
              : "Click the active filter tile to show all categories."}
          </span>
        </div>
      ) : (
        <div className="dfa-list">
          {findings.map((f) => {
            const crUrl = crBase ? crBase(f.id) : null;
            return (
              <article key={f.id} className={`dcard dfa-card sev-${f.severity}`}>
                <div className="dc-h">
                  <span className={`chip ${f.severity === "critical" ? "err" : f.severity === "major" ? "warn" : "neutral"}`}>{f.gate}</span>
                  <span className="num">{f.id}</span>
                  <b>{f.title}</b>
                  <span className="spacer" />
                  <button type="button" className="linkbtn num" onClick={() => onOp(f.op)}>Op {f.op}</button>
                  {crUrl && <a className="btn small" href={crUrl} download={`${v.root}_CR-${f.id}.json`}>Change request JSON</a>}
                </div>
                <div className="muted dc-note">
                  {f.detail}
                  {f.location_mm && <span className="num"> · at ({f.location_mm.map((x) => x.toFixed(0)).join(", ")}) mm</span>}
                </div>
                {f.suggested_fixes.length > 0 && (
                  <ul className="dfa-fixes">
                    {f.suggested_fixes.map((fx, i) => (
                      <li key={i}>
                        <b>{fx.label}</b>{" "}
                        <span className={`chip ${fx.cost_impact === "none" ? "ok" : fx.cost_impact === "low" ? "accent" : "warn"}`}>{fx.cost_impact} cost</span>{" "}
                        <span>{fx.action}</span>
                        {fx.cost_note && <span className="faint"> ({fx.cost_note})</span>}
                      </li>
                    ))}
                  </ul>
                )}
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- Structure

function StructureTab({ v, act, setAsk, onOp }: { v: AssemblyView; act: (f: () => Promise<unknown>, ok?: string) => Promise<boolean>; setAsk: (a: Ask) => void; onOp: (s: number) => void }) {
  const [which, setWhich] = useState<"mbom" | "ebom" | "diff">("mbom");
  const used = useMemo(() => consumedBy(v.operations), [v.operations]);
  const rows = v.bom_rows[which === "ebom" ? "ebom" : "mbom"];
  const editable = v.status === "drafted" || v.status === "in_review";
  const lines = new Map(v.mbom.lines.map((l) => [l.id, l]));
  return (
    <div className="asm-structure">
      <div className="toolbar">
        <div className="seg" role="tablist">
          <button className={which === "mbom" ? "on" : ""} onClick={() => setWhich("mbom")}>MBOM</button>
          <button className={which === "ebom" ? "on" : ""} onClick={() => setWhich("ebom")}>EBOM</button>
          <button className={which === "diff" ? "on" : ""} onClick={() => setWhich("diff")}>Diff{v.diff.length ? <span className="nav-count num">{v.diff.length}</span> : null}</button>
        </div>
        <span className="faint">{which === "mbom" ? "How the shop builds it: grouping, phantoms and shop-only items, each change with its reason." : which === "ebom" ? "As designed: the imported BOM." : "What the MBOM changes from the EBOM, and why."}</span>
        <span className="spacer" />
        <Docs v={v} inline items={[["ebom.csv", "EBOM CSV"], ["mbom.csv", "MBOM CSV"]]} />
      </div>
      {which !== "diff" ? (
        <table className="grid asm-tree">
          <colgroup><col style={{ width: 52 }} /><col style={{ width: "32%" }} /><col /><col style={{ width: 70 }} /><col style={{ width: 92 }} /><col style={{ width: 150 }} /></colgroup>
          <thead><tr><th>Find</th><th>Part number</th><th>Description</th><th className="r">Qty</th><th>Kind</th><th>{which === "mbom" ? "Op" : ""}</th></tr></thead>
          <tbody>
            {rows.map((r, i) => {
              const ln = r.line ? lines.get(r.line) : undefined;
              const op = r.line ? used.get(r.line) : undefined;
              return (
                <tr key={`${r.line}-${i}`} className={`lvl-${r.level}${r.phantom ? " phantom" : ""}${r.kind === "assembly" ? " asm-row" : ""}`}>
                  <td className="num">{r.find}</td>
                  <td><span className="tree" style={{ paddingLeft: r.level * 16 }}>{r.level > 0 && <i className="tree-l" />}<span className="num">{r.part_number}</span>{r.origin === "mbom" && <span className="rchip">MBOM</span>}</span></td>
                  <td>{r.description}{r.phantom && <span className="rchip" title="Phantom: its children are built straight into the parent">phantom</span>}</td>
                  <td className="r num">{r.qty} <span className="faint">{r.unit}</span></td>
                  <td><span className={`kind k-${r.kind}`}>{r.kind}</span></td>
                  <td>
                    {which === "mbom" && op != null && <button className="linkbtn num" onClick={() => onOp(op)}>Op {op}</button>}
                    {which === "mbom" && editable && r.kind === "assembly" && ln && (
                      <button className="linkbtn" title={ln.phantom ? "Build it as its own sub-assembly again" : "Make it a phantom: its parts go straight into the parent"}
                        onClick={() => setAsk({ title: ln.phantom ? "Build as a sub-assembly" : "Make phantom", label: "Reason (goes in the MBOM change log)", confirm: "Change MBOM",
                          run: (reason) => act(async () => (await asmApi()).mbom(v.id, "phantom", { line: ln.id, on: !ln.phantom }, reason), "MBOM changed") })}>
                        {ln.phantom ? "unphantom" : "phantom"}
                      </button>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      ) : v.diff.length === 0 ? (
        <div className="dc-empty muted">The MBOM matches the EBOM.</div>
      ) : (
        <table className="grid asm-diff">
          <colgroup><col style={{ width: 84 }} /><col style={{ width: "30%" }} /><col /><col style={{ width: "34%" }} /></colgroup>
          <thead><tr><th>Change</th><th>Line</th><th>What</th><th>Reason</th></tr></thead>
          <tbody>
            {v.diff.map((d, i) => (
              <tr key={i}>
                <td><span className={`chip ${d.change === "added" ? "ok" : d.change === "removed" ? "err" : "neutral"}`}>{d.change}</span></td>
                <td className="num">{d.child ?? d.part_number}{d.parent ? <span className="faint"> in {d.parent}</span> : null}</td>
                <td className="faint">{d.before || d.after ? <><s>{fmtObj(d.before)}</s> {fmtObj(d.after)}</> : d.qty != null ? `${d.qty} ${d.unit ?? ""}` : ""}</td>
                <td>{d.reason}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

function fmtObj(o: unknown): string {
  if (o == null) return "";
  if (typeof o !== "object") return String(o);
  return Object.entries(o as Record<string, unknown>).map(([k, x]) => `${k} ${typeof x === "object" ? JSON.stringify(x) : String(x)}`).join(", ");
}

// ---------------------------------------------------------------- Routing

function RoutingTab({ v, seq, onSeq, act, setAsk }: { v: AssemblyView; seq: number | null; onSeq: (s: number) => void; act: (f: () => Promise<unknown>, ok?: string) => Promise<boolean>; setAsk: (a: Ask) => void }) {
  const ops = [...v.operations].sort((a, b) => a.seq - b.seq);
  const lines = new Map(v.mbom.lines.map((l) => [l.id, l]));
  const editable = v.status === "drafted" || v.status === "in_review";
  const max = Math.max(1, ...ops.map((o) => opMinutes(o, opParts(o, v))));
  const move = (i: number, to: number) => setAsk({
    title: `Move op ${ops[i].seq}`, label: "Reason for the new order", confirm: "Reorder",
    run: (reason) => act(async () => (await asmApi()).reorder(v.id, moveOp(ops, i, to), reason), "Routing reordered"),
  });
  return (
    <div className="asm-routing">
      <div className="toolbar">
        <span className="faint">{v.sequence_source === "imported" ? "Seeded from the shop's build sequence." : "Order drafted by rule: structure before skins, inner before outer, bonded before mechanical, test before closure."}</span>
        <span className="spacer" />
        {editable && (
          <>
            <button className="btn small" title="Run the deterministic geometry proposer (contact graph, sequence, paths, locators)" onClick={() => setAsk({
              title: "Propose build plan", label: "Note (optional)", confirm: "Propose plan", optional: true,
              run: (reason) => act(async () => (await asmApi()).propose(v.id, reason || undefined), "Plan proposed — review suggestions"),
            })}>Propose plan</button>
            <label className="btn small" title="Re-draft the routing from the shop's build-sequence JSON">
              Import build sequence…
              <input type="file" accept=".json" hidden onChange={(e) => {
                const f = e.target.files?.[0] ?? null;
                e.target.value = "";
                if (f) setAsk({ title: "Re-draft the routing", label: "Reason (replaces the drafted routing)", confirm: "Re-draft",
                  run: (reason) => act(async () => (await asmApi()).redraft(v.id, f, reason), "Routing re-drafted") });
              }} />
            </label>
          </>
        )}
      </div>
      <ol className="asm-ops">
        {ops.map((o, i) => {
          const parts = opParts(o, v);
          const min = opMinutes(o, parts);
          const wc = v.shop_work_centers.find((w) => w.id === o.work_center_id);
          return (
            <li key={o.seq} className={`asm-op k-${o.kind}${seq === o.seq ? " cur" : ""}`} onClick={() => onSeq(o.seq)}>
              <div className="ao-seq num">{o.seq}</div>
              <div className="ao-main">
                <div className="ao-t">
                  <span className={`kind k-${o.kind}`}>{KIND_LABEL[o.kind] ?? o.kind}</span>
                  <b>{o.title}</b>
                  {o.source === "edited" && <span className="rchip">edited</span>}
                </div>
                <div className="ao-meta faint">
                  <span>{wc ? `${wc.id} ${wc.name}` : <span className="warn-text">no work centre</span>}</span>
                  {o.partner && <span>· {o.partner}</span>}
                  {o.fixtures.length > 0 && <span>· fixture {o.fixtures.join(", ")}</span>}
                  {o.inspection.length > 0 && <span>· {o.inspection.length} check{o.inspection.length > 1 ? "s" : ""}</span>}
                </div>
                {o.consumes.length > 0 && (
                  <div className="ao-parts">
                    {o.consumes.map((c) => { const ln = lines.get(c.line); const it = ln ? v.mbom.items[ln.child] : undefined;
                      return <span key={c.line} className={`ao-part k-${it?.kind}`} title={`${ln?.child} · line ${c.line}`}><b className="num">{ln?.find}</b>{it?.description || ln?.child}{c.qty !== 1 ? <i className="num"> ×{c.qty}{ln?.unit !== "ea" ? ` ${ln?.unit}` : ""}</i> : null}</span>; })}
                  </div>
                )}
              </div>
              <div className="ao-time">
                <div className="num"><b>{min.toFixed(0)}</b> min</div>
                <div className="ao-tbar"><span className="s" style={{ width: `${(o.setup_min / max) * 100}%` }} /><span className={o.kind === "cure" ? "c" : "r"} style={{ width: `${((min - o.setup_min) / max) * 100}%` }} /></div>
              </div>
              {editable && (
                <div className="ao-acts" onClick={(e) => e.stopPropagation()}>
                  <button className="btn small icon ghost" title="Move up" disabled={i === 0} onClick={() => move(i, i - 1)}>
                    <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M2 6.5L5 3.5l3 3" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>
                  </button>
                  <button className="btn small icon ghost" title="Move down" disabled={i === ops.length - 1} onClick={() => move(i, i + 1)}>
                    <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M2 3.5L5 6.5l3-3" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>
                  </button>
                </div>
              )}
            </li>
          );
        })}
      </ol>
    </div>
  );
}

// ---------------------------------------------------------------- Kits

function KitsTab({ v }: { v: AssemblyView }) {
  const groups = kitsByPartner(v.kits);
  return (
    <div className="asm-kits">
      <Docs v={v} items={[["kits.html", "Kitting sheets (HTML)"], ["kits.pdf", "Kit Pick List (PDF)"], ["kits.csv", "Kit Pick List (CSV)"]]} />
      {groups.map(([partner, kits]) => (
        <section key={partner} className="asm-kgroup">
          <h3>{partner} <span className="faint">· {kits.length} kit{kits.length > 1 ? "s" : ""}</span></h3>
          {kits.map((k) => (
            <div key={k.seq} className="asm-kit">
              <div className="ak-h"><span className="num">Op {k.seq}</span> <b>{k.title}</b> <span className="faint">{k.work_center_id}</span></div>
              <table className="grid compact">
                <colgroup><col style={{ width: 48 }} /><col style={{ width: "26%" }} /><col /><col style={{ width: 90 }} /><col style={{ width: "24%" }} /></colgroup>
                <tbody>
                  {k.rows.map((r) => (
                    <tr key={r.line}><td className="num">{r.find}</td><td className="num">{r.part_number}</td><td>{r.description}{r.basis && r.basis !== "each" ? <span className="rchip">by {r.basis}</span> : null}</td><td className="r num">{r.qty} {r.unit}</td><td className="faint">{r.location}</td></tr>
                  ))}
                  {k.fixtures.map((f) => <tr key={f.part_number}><td>—</td><td className="num">{f.part_number}</td><td>{f.description} <span className="rchip">fixture</span></td><td className="r num">1</td><td className="faint">tooling</td></tr>)}
                </tbody>
              </table>
            </div>
          ))}
        </section>
      ))}
    </div>
  );
}

export function Docs({ v, items, sheet, inline }: { v: AssemblyView; items: [OutputName, string][]; sheet?: number; inline?: boolean }) {
  const itemsKey = items.map(([n, l]) => `${n}=${l}`).join("|");
  const [urls, setUrls] = useState<Record<string, string | null>>(() =>
    Object.fromEntries(items.map(([n]) => [n, asmOutputUrl(v.id, n)])));
  useEffect(() => {
    let off = false;
    (async () => {
      const a = await asmApi();
      if (!off) setUrls(Object.fromEntries(items.map(([n]) => [n, a.outputUrl(v.id, n)])));
    })();
    return () => { off = true; };
  }, [v.id, v.status, v.approval_sha256, itemsKey, sheet]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className={inline ? "asm-docs inline" : "asm-docs"}>
      {items.map(([n, label]) => {
        const href = n in urls ? urls[n] : asmOutputUrl(v.id, n);
        return href
          ? <a key={n} className="btn small" href={href} target="_blank" rel="noreferrer">{label}</a>
          : <span key={n} className="tip" data-tip="Run the server to generate it"><button type="button" className="btn small" disabled>{label}</button></span>;
      })}
      {!inline && v.status !== "approved" && v.status !== "released" && <span className="faint">Unapproved documents carry a DRAFT / NOT APPROVED mark.</span>}
    </div>
  );
}

// ---------------------------------------------------------------- Work instructions

function WiTab({ v, seq, onSeq }: { v: AssemblyView; seq: number | null; onSeq: (s: number) => void }) {
  const ops = [...v.operations].sort((a, b) => a.seq - b.seq);
  const lines = new Map(v.mbom.lines.map((l) => [l.id, l]));
  return (
    <div className="asm-wi">
      <Docs v={v} items={[["instructions.html", "Booklet (HTML)"], ["instructions.pdf", "PDF"]]} />
      <ol className="wi-steps">
        {ops.map((o, i) => (
          <li key={o.seq} className={seq === o.seq ? "cur" : ""} onClick={() => onSeq(o.seq)}>
            <div className="wi-n num">{i + 1}</div>
            <div>
              <div className="wi-t"><b>{o.title}</b> <span className="faint num">op {o.seq}</span></div>
              {o.text && <div className="wi-x">{o.text}</div>}
              {o.callouts.map((c, k) => <div key={k} className="sp-call">{c}</div>)}
              <div className="wi-p faint">{o.consumes.map((c) => { const ln = lines.get(c.line); return `${ln?.find ?? "?"} ${v.mbom.items[ln?.child ?? ""]?.description ?? ln?.child} ×${c.qty}`; }).join(" · ")}</div>
              {o.inspection.map((ip) => <div key={ip.id} className="wi-ip"><b className="num">{ip.id}</b> {ip.characteristic} <span className="faint">{ip.method} · {limitLabel(ip)}</span></div>)}
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}

// ---------------------------------------------------------------- Drawing

function DrawingTab({ v }: { v: AssemblyView }) {
  const built = useMemo(() => {
    const parents = new Set(v.mbom.lines.map((l) => l.parent));
    const parentOf = new Map<string, string>();
    for (const l of v.mbom.lines) if (!parentOf.has(l.child)) parentOf.set(l.child, l.parent);
    const depthCache = new Map<string, number>();
    const depth = (pn: string): number => {
      const hit = depthCache.get(pn);
      if (hit !== undefined) return hit;
      const seen = new Set<string>([pn]);
      let cur = parentOf.get(pn);
      let d = 0;
      while (cur !== undefined && !seen.has(cur) && d < 64) {
        seen.add(cur);
        d++;
        const memo = depthCache.get(cur);
        if (memo !== undefined) { d += memo; break; }
        cur = parentOf.get(cur);
      }
      depthCache.set(pn, d);
      return d;
    };
    const nonPh = new Set(v.mbom.lines.filter((l) => l.phantom).map((l) => l.child));
    return [...parents].filter((p) => !nonPh.has(p)).sort((a, b) => depth(b) - depth(a));
  }, [v.mbom]);
  const [sheet, setSheet] = useState(built.length || 1);
  const [svg, setSvg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    setSheet((s) => (built.length === 0 ? 1 : Math.min(Math.max(1, s), built.length)));
  }, [v.id, built.length]);
  useEffect(() => {
    let off = false, url: string | null = null;
    setSvg(null); setErr(null);
    if (built.length === 0 || sheet < 1 || sheet > built.length) return () => { off = true; };
    (async () => {
      try {
        const t = await (await asmApi()).outputText(v.id, `drawing-${sheet}.svg`);
        // an <img> keeps the page's CSS out of the sheet
        const nextUrl = URL.createObjectURL(new Blob([t], { type: "image/svg+xml" }));
        if (off) { URL.revokeObjectURL(nextUrl); return; }
        url = nextUrl;
        setSvg(nextUrl);
      } catch (e) { if (!off) setErr(e instanceof Error ? e.message : String(e)); }
    })();
    return () => { off = true; if (url) URL.revokeObjectURL(url); };
  }, [v.id, sheet, v.status, v.approval_sha256, built.length]);
  return (
    <div className="asm-drawing">
      <div className="toolbar">
        <div className="seg">
          {built.map((pn, i) => <button key={pn} className={sheet === i + 1 ? "on" : ""} onClick={() => setSheet(i + 1)} title={v.mbom.items[pn]?.description}>{pn}</button>)}
        </div>
        <span className="spacer" />
        <Docs v={v} sheet={sheet} items={[["drawing.pdf", "PDF (all sheets)"], [`drawing-${sheet}.dxf`, "DXF"]]} />
      </div>
      <div className="asm-sheet">
        {svg ? <img className="asm-svg" src={svg} alt={`Assembly drawing sheet ${sheet}`} /> : err ? <div className="dc-empty muted">{err}</div> : <div className="sheet-skeleton" />}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- Travelers

function TravelersTab({ v, act }: { v: AssemblyView; act: (f: () => Promise<unknown>, ok?: string) => Promise<boolean> }) {
  const [sel, setSel] = useState<string | null>(v.serials[0]?.serial ?? null);
  const [sn, setSn] = useState(() => String(v.serials.length + 1).padStart(3, "0"));
  const [vals, setVals] = useState<Record<string, string>>({});
  const [ncr, setNcr] = useState<Record<number, string>>({});
  const [actual, setActual] = useState<Record<number, string>>({});
  const unit = v.serials.find((s) => s.serial === sel) ?? null;
  const ops = [...v.operations].sort((a, b) => a.seq - b.seq);
  const canMake = v.status === "approved" || v.status === "released";
  const next = unit ? ops.find((o) => (unit.ops[String(o.seq)]?.status ?? "open") === "open") : undefined;
  const totPlan = ops.reduce((s, o) => s + opMinutes(o, opParts(o, v)), 0);
  const totActual = unit ? Object.values(unit.ops).reduce((s, o) => s + (o.actual_min ?? 0), 0) : 0;
  const hasActual = unit ? Object.values(unit.ops).some((o) => o.actual_min != null) : false;
  return (
    <div className="asm-trav">
      <div className="toolbar">
        <div className="seg">{v.serials.map((s) => <button key={s.serial} className={sel === s.serial ? "on" : ""} onClick={() => setSel(s.serial)}>SN {s.serial}</button>)}</div>
        <Docs v={v} inline items={[["traveler-preview.pdf", "DRAFT Preview Traveler (PDF)"]]} />
        <span className="spacer" />
        <span className="tip" data-tip={!canMake ? "Serials are made from an approved assembly" : !/^[A-Za-z0-9._-]{1,32}$/.test(sn.trim()) || sn.trim() === "." || sn.trim() === ".." ? "Serial must be 1–32 chars (A-Z, 0-9, ., _, -)" : undefined}>
          <input className="reason-in num" style={{ width: 80 }} value={sn} onChange={(e) => setSn(e.target.value)} disabled={!canMake} aria-label="Serial number" maxLength={32} />
          <button className="btn small" disabled={!canMake || !/^[A-Za-z0-9._-]{1,32}$/.test(sn.trim()) || sn.trim() === "." || sn.trim() === ".."} onClick={async () => {
            const cleanSn = sn.trim();
            if (!/^[A-Za-z0-9._-]{1,32}$/.test(cleanSn) || cleanSn === "." || cleanSn === "..") return;
            if (await act(async () => (await asmApi()).addSerials(v.id, [cleanSn]), `Serial ${cleanSn} started`)) { setSel(cleanSn); setSn(String(v.serials.length + 2).padStart(3, "0")); }
          }}>Start serial</button>
        </span>
      </div>
      {!unit ? <div className="dc-empty muted">{canMake ? "Start a serial to get its traveler: one sign-off per op, with the measured values." : "Approve the assembly to start serials."}</div> : (
        <>
          <div className="asm-docs">
            {/^[A-Za-z0-9._-]{1,32}$/.test(unit.serial) && unit.serial !== "." && unit.serial !== ".." ? (
              <Docs v={v} items={[[`traveler-${unit.serial}.html`, "Traveler (tablet view)"], [`traveler-${unit.serial}.pdf`, "Print"]]} />
            ) : (
              <span className="faint">Invalid serial identifier</span>
            )}
            <span className="faint num">Built to approval {unit.mbom_sha256.slice(0, 12)} · {Object.values(unit.ops).filter((o) => o.status === "done").length}/{ops.length} signed · {hasActual ? `actual ${totActual.toFixed(0)} / ${totPlan.toFixed(0)} min` : `planned ${totPlan.toFixed(0)} min`}</span>
          </div>
          <table className="grid asm-tr">
            <colgroup><col style={{ width: 52 }} /><col /><col style={{ width: "30%" }} /><col style={{ width: 100 }} /><col style={{ width: 155 }} /></colgroup>
            <thead><tr><th>Op</th><th>Step</th><th>Checks (measured)</th><th>Actual / Plan</th><th>Sign-off</th></tr></thead>
            <tbody>
              {ops.map((o) => {
                const so = unit.ops[String(o.seq)];
                const isNext = next?.seq === o.seq;
                const plan = opMinutes(o, opParts(o, v));
                return (
                  <tr key={o.seq} className={`${so?.status === "done" ? "done" : ""}${isNext ? " next" : ""}`}>
                    <td className="num">{o.seq}</td>
                    <td><b>{o.title}</b><div className="faint">{o.work_center_id}{o.partner ? ` · ${o.partner}` : ""}</div></td>
                    <td>
                      {o.inspection.length === 0 && <span className="faint">—</span>}
                      {o.inspection.map((ip) => {
                        const k = `${o.seq}:${ip.id}`;
                        const shown = so?.values[ip.id] ?? vals[k] ?? "";
                        const out = so?.out_of_limit.includes(ip.id);
                        return (
                          <div key={ip.id} className="tr-ip">
                            <span className="faint" title={ip.characteristic}>{ip.characteristic.length > 28 ? ip.characteristic.slice(0, 27) + "…" : ip.characteristic} [{limitLabel(ip)}]</span>
                            {so?.status === "done" ? <b className={`num${out ? " warn-text" : ""}`}>{shown}</b>
                              : isNext ? <input className="reason-in num" style={{ width: 72 }} value={shown} aria-label={`${ip.id} measured`} onChange={(e) => setVals({ ...vals, [k]: e.target.value })} />
                                : null}
                          </div>
                        );
                      })}
                    </td>
                    <td className="num">
                      {so?.status === "done"
                        ? <>{so.actual_min != null ? <b>{so.actual_min}</b> : "—"} <span className="faint">/ {plan.toFixed(0)}m</span></>
                        : isNext
                          ? <input className="reason-in num" style={{ width: 72 }} inputMode="decimal" placeholder={`${plan.toFixed(0)} min`} aria-label={`Op ${o.seq} actual minutes`} value={actual[o.seq] ?? ""} onChange={(e) => setActual({ ...actual, [o.seq]: e.target.value })} />
                          : <span className="faint">— / {plan.toFixed(0)}m</span>}
                    </td>
                    <td>
                      {so?.status === "done" ? <span className="signer"><b>{so.by}</b><span className="faint">{fmtTime(so.at)}</span>{so.ncr && <span className="chip warn">NCR {so.ncr}</span>}</span>
                        : isNext ? (
                          <div className="tr-sign">
                            <input className="reason-in" placeholder="NCR no. if out" value={ncr[o.seq] ?? ""} onChange={(e) => setNcr({ ...ncr, [o.seq]: e.target.value })} />
                            <button className="btn small primary" disabled={(() => {
                              const rawAct = (actual[o.seq] ?? "").trim();
                              if (!rawAct) return false;
                              const n = Number(rawAct);
                              return !Number.isFinite(n) || n < 0;
                            })()} onClick={() => {
                              const values: Record<string, string> = {};
                              for (const ip of o.inspection) { const x = vals[`${o.seq}:${ip.id}`]; if (x) values[ip.id] = x; }
                              const rawAct = (actual[o.seq] ?? "").trim();
                              const parsedAct = rawAct !== "" ? Number(rawAct) : null;
                              if (parsedAct != null && (!Number.isFinite(parsedAct) || parsedAct < 0)) return;
                              void act(async () => (await asmApi()).signoff(v.id, unit.serial, o.seq, "done", values, ncr[o.seq], parsedAct), `Op ${o.seq} signed off`);
                            }}>Sign off</button>
                          </div>
                        ) : <span className="faint">open</span>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- History

function HistoryTab({ id, v }: { id: string; v: AssemblyView }) {
  const [rows, setRows] = useState<HistoryRow[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const stamp = `${v.status}|${v.revision}|${v.approval_sha256 ?? ""}|${v.operations.length}|${v.questions.filter((q) => q.status === "answered").length}|${v.waivers?.length ?? 0}`;
  useEffect(() => {
    let off = false;
    setRows(null);
    setErr(null);
    (async () => {
      try {
        const r = await (await asmApi()).history(id);
        if (!off) setRows(r);
      } catch (e) {
        if (!off) setErr(e instanceof Error ? e.message : String(e));
      }
    })();
    return () => { off = true; };
  }, [id, stamp]);
  if (err) return <div className="dc-empty err" role="alert">{err}</div>;
  if (!rows) return <div className="sk-line" style={{ margin: 16, width: 200 }} />;
  return (
    <table className="grid asm-hist">
      <colgroup><col style={{ width: 150 }} /><col style={{ width: 110 }} /><col style={{ width: 150 }} /><col /></colgroup>
      <thead><tr><th>When</th><th>Who</th><th>What</th><th>Reason / detail</th></tr></thead>
      <tbody>
        {[...rows].reverse().map((r) => (
          <tr key={r.seq}>
            <td className="faint">{fmtTime(r.at)}</td>
            <td>{r.actor}</td>
            <td><span className="num">{r.action.replace(/_/g, " ")}</span>{r.field ? <span className="faint"> {r.field}</span> : null}</td>
            <td>{r.reason ?? <span className="faint">{historyDetail(r.new).slice(0, 160)}</span>}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

// ---------------------------------------------------------------- reason dialog

function AskDialog({ ask, onClose }: { ask: Ask; onClose: () => void }) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const ok = ask.optional || reason.trim().length > 0;
  const go = async () => {
    setBusy(true);
    try {
      const res = await ask.run(reason.trim());
      if (res !== false) onClose();
    } catch {
      /* error handled by caller */
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog title={ask.title} onClose={onClose} footer={<>
      <span className="spacer" />
      <button className="btn" onClick={onClose}>Cancel</button>
      <button className="btn primary" disabled={!ok || busy} onClick={() => void go()}>{busy ? "Working…" : ask.confirm}</button>
    </>}>
      <label className="form"><span>{ask.label}</span>
        <input autoFocus value={reason} onChange={(e) => setReason(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter" && ok && !busy) void go(); }} />
      </label>
    </Dialog>
  );
}

/** Per-op / per-part release gate waiver dialog requiring >= 20 char rationale + approver role. */
function WaiveGateDialog({ check, v, me, act, onClose }: {
  check: CheckResult; v: AssemblyView; me: Me | null;
  act: (f: () => Promise<unknown>, ok?: string) => Promise<boolean>; onClose: () => void;
}) {
  const ops = [...v.operations].sort((a, b) => a.seq - b.seq);
  const heldRoles = WAIVER_ROLES.filter((r) => (me?.roles as readonly string[] | undefined)?.includes(r));
  const defaultRole: string = heldRoles[0] ?? "";
  const [role, setRole] = useState<string>(defaultRole);
  const [opSeq, setOpSeq] = useState<string>("");
  const [partRef, setPartRef] = useState<string>("");
  const [reason, setReason] = useState<string>("");
  const [busy, setBusy] = useState(false);

  const ok = waiverReasonOk(reason) && heldRoles.includes(role.trim());
  const submit = async () => {
    if (!ok || busy) return;
    setBusy(true);
    try {
      const done = await act(async () => (await asmApi()).waiveGate(v.id, check.id, reason.trim(), {
        role: role.trim(),
        op_seq: opSeq ? Number(opSeq) : null,
        part_ref: partRef.trim() || null,
      }), `Waiver recorded on ${check.id}`);
      if (done) onClose();
    } finally { setBusy(false); }
  };

  return (
    <Dialog title={`Waive gate ${check.id} — ${check.name}`} onClose={onClose} wide footer={<>
      <span className="faint num foot-note">{reason.trim().length} / {MIN_WAIVER_REASON} chars</span>
      <button className="btn" onClick={onClose}>Cancel</button>
      <button className="btn danger" disabled={!ok || busy} onClick={() => void submit()}>
        {busy ? "Recording…" : "Record waiver"}
      </button>
    </>}>
      <div className="form">
        <label>
          <span>Approver role *</span>
          <select value={role} onChange={(e) => setRole(e.target.value)} disabled={busy || heldRoles.length === 0}>
            {heldRoles.length === 0
              ? <option value="">No waiver role held</option>
              : heldRoles.map((r) => <option key={r} value={r}>{r.replace(/_/g, " ")}</option>)}
          </select>
        </label>
        <label>
          <span>Scope: operation (optional)</span>
          <select value={opSeq} onChange={(e) => setOpSeq(e.target.value)} disabled={busy}>
            <option value="">Whole gate (all affected ops)</option>
            {ops.map((o) => <option key={o.seq} value={o.seq}>Op {o.seq} · {o.title}</option>)}
          </select>
        </label>
        <label className="full">
          <span>Scope: part or line ref (optional)</span>
          <input value={partRef} onChange={(e) => setPartRef(e.target.value)} disabled={busy}
            placeholder="e.g. L012 or PART-101 (leave blank for whole op/gate)" list={`waive-refs-${check.id}`} />
          <datalist id={`waive-refs-${check.id}`}>
            {check.refs.map((r) => <option key={r} value={r} />)}
          </datalist>
        </label>
        <label className="full">
          <span>Engineering rationale * (minimum {MIN_WAIVER_REASON} characters, printed on traveler)</span>
          <textarea className="waive-reason" rows={3} autoFocus value={reason} disabled={busy}
            onChange={(e) => setReason(e.target.value)}
            placeholder="Document why this gate exception is acceptable and what shop control mitigates it…" />
        </label>
      </div>
    </Dialog>
  );
}
