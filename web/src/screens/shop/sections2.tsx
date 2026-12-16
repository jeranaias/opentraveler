import { useEffect, useMemo, useRef, useState } from "react";
import { Dialog } from "../../components/Dialog";
import { filterShopRows } from "../../projects";
import { shopApi } from "../../shopApi";
import type { Affected, DraftingProfile, HistoryImport, Problem, TimeHistory, ToleranceStep } from "../../shopTypes";
import { ChangeHistory } from "./ChangeHistory";
import { Field, NumInput, TextInput } from "./RowTable";
import { ProblemList, SaveBar, SectionHead, useSection, type SectionCtx, type ShopFilterCtx } from "./SectionEditor";
import { kindLabel } from "./sections";

const MAX_CSV_BYTES = 5 * 1024 * 1024;

const EMPTY_DRAFTING: DraftingProfile = {
  standard: "ISO 2768-m", units: "mm", projection: "third", linear: [], edges: [], angles: [], bend_deg: 1,
  edge_break: "0.2-0.5", notes: [],
};

function normalizeDrafting(raw: DraftingProfile | null | undefined): DraftingProfile {
  const base = raw && typeof raw === "object" ? raw : EMPTY_DRAFTING;
  return {
    ...EMPTY_DRAFTING,
    ...base,
    linear: Array.isArray(base.linear) ? base.linear : [],
    edges: Array.isArray(base.edges) ? base.edges : [],
    angles: Array.isArray(base.angles) ? base.angles : [],
    notes: Array.isArray(base.notes) ? base.notes : [],
  };
}

let nextStepSeq = 1;
const stepIds = new WeakMap<ToleranceStep, number>();
function stepKey(s: ToleranceStep): number {
  let id = stepIds.get(s);
  if (id == null) { id = nextStepSeq++; stepIds.set(s, id); }
  return id;
}

function textDigest(text: string): string {
  let h1 = 0x811c9dc5;
  let h2 = 0x9e3779b9;
  for (let i = 0; i < text.length; i++) {
    const c = text.charCodeAt(i);
    h1 ^= c;
    h1 = Math.imul(h1, 0x01000193);
    h2 ^= (c + i);
    h2 = Math.imul(h2, 0x85ebca6b);
  }
  return `${(h1 >>> 0).toString(16)}-${(h2 >>> 0).toString(16)}-${text.length}`;
}

function StepTable(props: { title: string; unit: string; steps: ToleranceStep[]; onChange: (s: ToleranceStep[]) => void; probs: Problem[] }) {
  const { steps } = props;
  const set = (target: ToleranceStep, next: ToleranceStep) => {
    stepIds.set(next, stepKey(target));
    props.onChange(steps.map((x) => (x === target ? next : x)));
  };
  return (
    <div className={`tol-table${props.probs.length ? " bad" : ""}`}>
      <div className="dh">{props.title}</div>
      <table className="grid">
        <thead><tr><th>Up to <span className="unit">{props.unit}</span></th><th className="r">±</th><th aria-label="Remove" /></tr></thead>
        <tbody>
          {steps.map((s) => (
            <tr key={stepKey(s)}>
              <td><NumInput value={s.up_to_mm} optional placeholder="and over" width={96} onChange={(v) => set(s, { ...s, up_to_mm: v })} /></td>
              <td className="r"><NumInput value={s.plus_minus} width={80} onChange={(v) => set(s, { ...s, plus_minus: v ?? 0 })} /></td>
              <td>
                <button type="button" className="btn small icon ghost" aria-label="Remove step" title="Remove step" onClick={() => props.onChange(steps.filter((x) => x !== s))}>
                  <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M3 3l6 6M9 3l-6 6" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" /></svg>
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <button type="button" className="btn small ghost" onClick={() => {
        const last = steps[steps.length - 1];
        const finitePrev = steps.map((x) => x.up_to_mm).filter((x): x is number => x != null && Number.isFinite(x));
        const maxPrev = finitePrev.length ? Math.max(...finitePrev) : 0;
        const nextBound = maxPrev > 0 ? Math.max(maxPrev + 1, maxPrev * 2) : 6;
        const head = last && last.up_to_mm == null ? steps.slice(0, -1) : steps;
        props.onChange([...head, { up_to_mm: nextBound, plus_minus: last?.plus_minus ?? 0.1 }, ...(last && last.up_to_mm == null ? [last] : [])]);
      }}>Add step</button>
      {props.probs.map((p, i) => <div key={i} className="sf-err">{p.message}</div>)}
    </div>
  );
}

export function DraftingSection(props: { ctx: SectionCtx; refresh: number }) {
  const { ctx } = props;
  const origDrafting = useMemo(() => normalizeDrafting(ctx.view.shop.drafting), [ctx.view.shop.drafting]);
  const s = useSection<DraftingProfile>(ctx, "drafting", origDrafting);
  const d = useMemo(() => normalizeDrafting(s.value), [s.value]);
  const set = (patch: Partial<DraftingProfile>) => s.setValue({ ...d, ...patch });
  const pf = (f: string) => s.problems.filter((p) => p.field === f || p.field?.startsWith(f + "."));
  return (
    <div className="shop-sec">
      <SectionHead title="Drafting profile" sub="The general tolerance block and standard notes for drafted drawings. Dimensions without their own tolerance take these." />
      <SaveBar dirty={s.dirty} busy={s.busy} stale={s.stale} what="the drafting profile" onSave={s.save} onDiscard={s.discard} onReload={s.reload} />
      <ProblemList problems={s.problems} />
      <div className="sf-grid">
        <Field label="General tolerance standard" probs={pf("standard")}><TextInput value={d.standard} onChange={(v) => set({ standard: v })} /></Field>
        <Field label="Units" probs={pf("units")}>
          <div className="seg small" role="radiogroup" aria-label="Units">
            {(["mm", "in"] as const).map((u) => <button key={u} type="button" role="radio" aria-checked={d.units === u} className={d.units === u ? "on" : ""} onClick={() => set({ units: u })}>{u}</button>)}
          </div>
        </Field>
        <Field label="Projection" probs={pf("projection")}>
          <div className="seg small" role="radiogroup" aria-label="Projection">
            {(["third", "first"] as const).map((u) => <button key={u} type="button" role="radio" aria-checked={d.projection === u} className={d.projection === u ? "on" : ""} onClick={() => set({ projection: u })}>{u} angle</button>)}
          </div>
        </Field>
        <Field label="Bend angles" unit="± deg" probs={pf("bend_deg")}><NumInput value={d.bend_deg} onChange={(v) => set({ bend_deg: v ?? 0 })} /></Field>
        <Field label="Edge break" unit="mm" probs={pf("edge_break")}><TextInput value={d.edge_break} onChange={(v) => set({ edge_break: v })} /></Field>
      </div>
      <div className="tol-tables">
        <StepTable title="Linear" unit="mm" steps={d.linear} onChange={(x) => set({ linear: x })} probs={pf("linear")} />
        <StepTable title="Radii and chamfers" unit="mm" steps={d.edges} onChange={(x) => set({ edges: x })} probs={pf("edges")} />
        <StepTable title="Angles (by shorter leg)" unit="mm" steps={d.angles} onChange={(x) => set({ angles: x })} probs={pf("angles")} />
      </div>
      <Field label="Standard notes" wide probs={pf("notes")} hint="One note per line, printed in order.">
        <textarea className="sf-in notes" rows={Math.max(3, d.notes.length + 1)} value={d.notes.join("\n")}
          onKeyDown={(e) => e.stopPropagation()}
          onChange={(e) => set({ notes: e.target.value.split("\n") })}
          onBlur={() => set({ notes: d.notes.map((n) => n.trim()).filter(Boolean) })} />
      </Field>
      <ChangeHistory section="drafting" refresh={props.refresh} />
    </div>
  );
}

export function TimeHistorySection(props: { refresh: number; version?: string; toast: (m: string, err?: boolean) => void; onImported: (a: Affected[]) => void; focusRow?: string | null; filter?: ShopFilterCtx }) {
  const [th, setTh] = useState<TimeHistory | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const file = useRef<HTMLInputElement>(null);
  const [pending, setPending] = useState<{ name: string; csv: string; digest: string } | null>(null);
  const [previewState, setPreviewState] = useState<{ result: HistoryImport; digest: string; version?: string } | null>(null);
  const [dryBusy, setDryBusy] = useState(false);
  const [commitBusy, setCommitBusy] = useState(false);
  const [perr, setPerr] = useState<string | null>(null);
  const drySeqRef = useRef(0);
  const importAbortRef = useRef<AbortController | null>(null);

  useEffect(() => () => { importAbortRef.current?.abort(); }, []);

  useEffect(() => {
    const ac = new AbortController();
    (async () => {
      try {
        const t = await (await shopApi()).timeHistory(ac.signal);
        if (!ac.signal.aborted) { setTh(t); setErr(null); }
      } catch (e) {
        if (!ac.signal.aborted) setErr(e instanceof Error ? e.message : String(e));
      }
    })();
    return () => { ac.abort(); };
  }, [props.refresh, tick]);

  const closeDialog = () => {
    drySeqRef.current += 1;
    importAbortRef.current?.abort();
    importAbortRef.current = null;
    setPending(null);
    setPreviewState(null);
    setPerr(null);
    setDryBusy(false);
    setCommitBusy(false);
  };

  const dry = async (csv: string, digest: string) => {
    importAbortRef.current?.abort();
    const ac = new AbortController();
    importAbortRef.current = ac;
    const seq = ++drySeqRef.current;
    setDryBusy(true);
    setPreviewState(null);
    setPerr(null);
    try {
      const res = await (await shopApi()).importHistory(csv, true, props.version, ac.signal);
      if (ac.signal.aborted || seq !== drySeqRef.current) return;
      setPreviewState({ result: res, digest, version: props.version });
    } catch (e) {
      if (ac.signal.aborted || seq !== drySeqRef.current) return;
      setPerr(e instanceof Error ? e.message : String(e));
    } finally {
      if (seq === drySeqRef.current) setDryBusy(false);
    }
  };

  const commit = async () => {
    if (!pending || dryBusy || commitBusy || !previewState) return;
    if (previewState.digest !== pending.digest || previewState.version !== props.version) {
      setPerr("Preview no longer matches the current shop version or CSV; re-previewing…");
      void dry(pending.csv, pending.digest);
      return;
    }
    setCommitBusy(true);
    setPerr(null);
    try {
      const r = await (await shopApi()).importHistory(pending.csv, false, previewState.version);
      closeDialog();
      setTick((t) => t + 1);
      props.toast(`Imported ${r.imported} history row${r.imported === 1 ? "" : "s"}`);
      props.onImported(r.affected ?? []);
    } catch (e) {
      setPerr(e instanceof Error ? e.message : String(e));
    } finally {
      setCommitBusy(false);
    }
  };

  const shownWcs = useMemo(() => {
    const list = th?.work_centers ?? [];
    if (!props.filter) return list;
    return filterShopRows(list, {
      project: props.filter.project, onlyUsed: props.filter.onlyUsed, q: props.filter.q, sort: props.filter.sort,
      usage: props.filter.usage?.work_centers,
      getKeys: (w) => [w.work_center_id], getName: (w) => w.work_center_id,
      getSearchText: (w) => `${w.work_center_id} ${w.name ?? ""} ${w.kind ?? ""}`,
    }).map((x) => x.row);
  }, [th, props.filter]);

  const busy = dryBusy || commitBusy;
  const preview = previewState && pending && previewState.digest === pending.digest ? previewState.result : null;
  const eligibleWcs = useMemo(
    () => (th?.work_centers ?? []).filter((w) => !w.unknown && w.kind !== "outside"),
    [th],
  );
  const calibratedCount = eligibleWcs.filter((w) => w.calibrated).length;

  return (
    <div className="shop-sec">
      <SectionHead title="Time history" sub={th ? <>Actual setup and run times per work center, from <span className="num">{th.file}</span>. A work center's times are calibrated from {th.min_rows_wc} rows.</> : "Actual setup and run times per work center."}>
        <button type="button" className="btn small" disabled={busy} onClick={() => file.current?.click()}>Import actuals CSV…</button>
        <input ref={file} type="file" accept=".csv,text/csv" hidden disabled={busy} onChange={async (e) => {
          const f = e.target.files?.[0];
          e.target.value = "";
          if (!f) return;
          if (f.size === 0) { props.toast("Actuals CSV file is empty", true); return; }
          if (f.size > MAX_CSV_BYTES) {
            props.toast(`Actuals CSV is too large (${(f.size / (1024 * 1024)).toFixed(1)} MB; max 5 MB)`, true);
            return;
          }
          try {
            const csv = await f.text();
            const digest = textDigest(csv);
            setPending({ name: f.name, csv, digest });
            void dry(csv, digest);
          } catch (ex) {
            const msg = ex instanceof Error ? ex.message : "Could not read CSV file";
            setPerr(msg);
            props.toast(msg, true);
          }
        }} />
      </SectionHead>
      {err && <div className="shop-problems" role="alert"><div>{err}</div></div>}
      {!th && !err && <div className="sk-line" style={{ width: "50%" }} />}
      {th && (
        <>
          <div className="th-stats">
            <div><b className="num">{th.total}</b><span className="faint">rows on file</span></div>
            <div><b className="num">{th.used}</b><span className="faint">used for times{th.edits_used ? " (incl. engineer edits)" : ""}</span></div>
            <div><b className="num">{calibratedCount}</b><span className="faint">of {eligibleWcs.length} work centers calibrated</span></div>
            <div><b>{th.model ? "On" : "Off"}</b><span className="faint">shop-wide model ({th.min_rows_model} rows)</span></div>
            <div><b className="num">{th.first_date && th.last_date ? `${th.first_date} – ${th.last_date}` : "—"}</b><span className="faint">dates</span></div>
          </div>
          <div className="shop-table">
            <table className="grid">
              <thead><tr><th>Work center</th><th>Kind</th><th className="r">Actuals</th><th className="r">Engineer edits</th><th className="r">Used</th><th>Times from</th></tr></thead>
              <tbody>
                {shownWcs.map((w) => (
                  <tr key={w.work_center_id} className={props.focusRow === w.work_center_id ? "selected" : undefined}>
                    <td><b className="num">{w.work_center_id}</b> {w.name ?? <span className="warn-text">not in the shop</span>}</td>
                    <td>{w.kind ? kindLabel(w.kind) : "—"}</td>
                    <td className="r num">{w.actual}</td>
                    <td className="r num">{w.engineer_edit}</td>
                    <td className="r num">{w.rows}</td>
                    <td>{w.kind === "outside" ? <span className="faint">supplier lead time</span>
                      : w.calibrated ? <span className="chip ok">history</span>
                        : <span className="chip neutral" title={`${Math.max(0, th.min_rows_wc - w.rows)} more rows to calibrate`}>physics model{w.rows ? ` · ${w.rows}/${th.min_rows_wc}` : ""}</span>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="faint small-note">
            Actuals CSV columns: <span className="num">part_number, revision, op_seq, work_center_id, actual_setup_min, actual_run_min</span>
            {" "}(or <span className="num">_hr</span>, or <span className="num">actual_run_total_min</span> with <span className="num">qty</span>). Rows match the part's drafted routing.
          </p>
        </>
      )}
      <ChangeHistory section="time_history" refresh={props.refresh + tick} title="Import history" />
      {pending && (
        <Dialog title="Import actuals" wide onClose={closeDialog}
          footer={<>
            <span className="spacer" />
            <button type="button" className="btn" disabled={commitBusy} onClick={closeDialog}>Cancel</button>
            <button type="button" className="btn primary" disabled={busy || !preview || !preview.imported} onClick={() => void commit()}>
              {commitBusy ? "Importing…" : dryBusy ? "Previewing…" : preview && !preview.imported ? "Nothing to import" : `Import ${preview?.imported ?? ""} rows`}
            </button>
          </>}>
          <p className="muted" style={{ marginTop: 0 }}><span className="num">{pending.name}</span></p>
          {dryBusy && !preview && <div className="sk-line" style={{ width: "60%" }} />}
          {perr && <div className="shop-problems" role="alert"><div>{perr}</div></div>}
          {preview && (
            <>
              <div>{preview.summary}</div>
              {(preview.skipped ?? []).length > 0 && (
                <ul className="csv-preview">{preview.skipped.slice(0, 20).map((l, i) => <li key={i}>{l}</li>)}
                  {preview.skipped.length > 20 && <li>and {preview.skipped.length - 20} more</li>}</ul>
              )}
            </>
          )}
        </Dialog>
      )}
    </div>
  );
}
