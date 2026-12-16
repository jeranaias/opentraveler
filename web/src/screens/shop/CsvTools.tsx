import { useEffect, useRef, useState } from "react";
import { Dialog } from "../../components/Dialog";
import { problemsOf, shopApi } from "../../shopApi";
import type { Problem, SaveResult } from "../../shopTypes";
import { diffLines } from "./ChangeHistory";

const MAX_CSV_BYTES = 5 * 1024 * 1024;

function download(name: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/csv" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.style.display = "none";
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 5000);
}

/** Export / Import of a section as the mfgr.shopio CSV sheet. Import previews the
 * change (dry run) before it is written. */
export function CsvTools(props: {
  sheet: "work_centers" | "materials"; version: string; disabled?: boolean;
  onImported: (r: SaveResult) => void; toast: (m: string, err?: boolean) => void;
}) {
  const file = useRef<HTMLInputElement>(null);
  const [pending, setPending] = useState<{ name: string; csv: string } | null>(null);
  const [mode, setMode] = useState<"merge" | "replace">("merge");
  const [previewState, setPreviewState] = useState<{ result: SaveResult; mode: "merge" | "replace" } | null>(null);
  const [probs, setProbs] = useState<Problem[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [dryBusy, setDryBusy] = useState(false);
  const [commitBusy, setCommitBusy] = useState(false);
  const drySeqRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => () => {
    abortRef.current?.abort();
  }, []);

  const closeDialog = () => {
    drySeqRef.current += 1;
    abortRef.current?.abort();
    abortRef.current = null;
    setPending(null);
    setMode("merge");
    setPreviewState(null);
    setProbs([]);
    setErr(null);
    setDryBusy(false);
    setCommitBusy(false);
  };

  const dry = async (csv: string, m: "merge" | "replace") => {
    abortRef.current?.abort();
    const ac = new AbortController();
    abortRef.current = ac;
    const seq = ++drySeqRef.current;
    setDryBusy(true);
    setErr(null);
    setProbs([]);
    setPreviewState(null);
    try {
      const res = await (await shopApi()).importCsv(props.sheet, csv, m, true, props.version, ac.signal);
      if (ac.signal.aborted || seq !== drySeqRef.current) return;
      setPreviewState({ result: res, mode: m });
    } catch (e) {
      if (ac.signal.aborted || seq !== drySeqRef.current) return;
      const p = problemsOf(e);
      if (p.length) setProbs(p);
      else setErr(e instanceof Error ? e.message : String(e));
    } finally {
      if (seq === drySeqRef.current) setDryBusy(false);
    }
  };

  const commit = async () => {
    if (!pending || dryBusy || commitBusy || !previewState || previewState.mode !== mode || !previewState.result.changed) return;
    setCommitBusy(true);
    setErr(null);
    setProbs([]);
    try {
      const r = await (await shopApi()).importCsv(props.sheet, pending.csv, mode, false, props.version);
      closeDialog();
      props.onImported(r);
    } catch (e) {
      const p = problemsOf(e);
      if (p.length) setProbs(p);
      else setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setCommitBusy(false);
    }
  };

  const busy = dryBusy || commitBusy;
  const preview = previewState && previewState.mode === mode ? previewState.result : null;
  const diffEntries = preview ? Object.entries(preview.diff ?? {}) : [];
  const lines = diffEntries.flatMap(([s, d]) => diffLines(d, 12).map((l) => `${s.replace(/_/g, " ")}: ${l}`));

  return (
    <>
      <button type="button" className="btn small" onClick={async () => {
        try { download(`${props.sheet}.csv`, await (await shopApi()).exportCsv(props.sheet)); }
        catch (e) { props.toast(e instanceof Error ? e.message : String(e), true); }
      }}>Export CSV</button>
      <button type="button" className="btn small" disabled={props.disabled || busy} title={props.disabled ? "Save or discard your edits first" : "Import the mfgr.shopio sheet"}
        onClick={() => file.current?.click()}>Import CSV…</button>
      <input ref={file} type="file" accept=".csv,text/csv" hidden disabled={busy} onChange={async (e) => {
        const f = e.target.files?.[0];
        e.target.value = "";
        if (!f) return;
        if (f.size === 0) { props.toast("CSV file is empty", true); return; }
        if (f.size > MAX_CSV_BYTES) {
          props.toast(`CSV file is too large (${(f.size / (1024 * 1024)).toFixed(1)} MB; max 5 MB)`, true);
          return;
        }
        try {
          const csv = await f.text();
          setMode("merge");
          setPending({ name: f.name, csv });
          void dry(csv, "merge");
        } catch (ex) {
          props.toast(ex instanceof Error ? ex.message : "Could not read CSV file", true);
        }
      }} />
      {pending && (
        <Dialog title={`Import ${props.sheet.replace("_", " ")}`} wide onClose={closeDialog}
          footer={<>
            <span className="spacer" />
            <button type="button" className="btn" disabled={commitBusy} onClick={closeDialog}>Cancel</button>
            <button type="button" className="btn primary" disabled={busy || !preview || !preview.changed} onClick={() => void commit()}>
              {commitBusy ? "Importing…" : dryBusy ? "Previewing…" : preview && !preview.changed ? "Nothing to import" : "Import"}
            </button>
          </>}>
          <p className="muted" style={{ marginTop: 0 }}><span className="num">{pending.name}</span>: the same sheet <span className="num">python -m mfgr.shopio shop</span> reads. Columns it does not carry keep their current values.</p>
          <div className="seg small" role="radiogroup" aria-label="Import mode" style={{ marginBottom: 10 }}>
            {(["merge", "replace"] as const).map((m) => (
              <button key={m} type="button" className={mode === m ? "on" : ""} role="radio" aria-checked={mode === m}
                disabled={busy}
                onClick={() => { setMode(m); void dry(pending.csv, m); }}>
                {m === "merge" ? "Merge: update and add rows" : "Replace: the sheet is the whole list"}
              </button>
            ))}
          </div>
          {dryBusy && !preview && <div className="sk-line" style={{ width: "60%" }} />}
          {err && <div className="shop-problems" role="alert"><div>{err}</div></div>}
          {probs.length > 0 && (
            <div className="shop-problems" role="alert"><div className="dh">{probs.length} problem(s) in the sheet</div>
              <ul>{probs.map((p, i) => <li key={i}>{p.row ? `${p.row} · ` : ""}{p.message}</li>)}</ul></div>
          )}
          {preview && (preview.changed
            ? lines.length > 0
              ? <ul className="csv-preview">{lines.map((l, i) => <li key={i}>{l}</li>)}</ul>
              : <div className="faint">No per-section diff returned; ready to apply {mode} import.</div>
            : <div className="faint">The sheet matches the shop: nothing would change.</div>)}
        </Dialog>
      )}
    </>
  );
}
