import { useRef, useState } from "react";
import { Dialog } from "../../components/Dialog";
import { problemsOf, shopApi } from "../../shopApi";
import type { Problem, SaveResult } from "../../shopTypes";
import { diffLines } from "./ChangeHistory";

function download(name: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/csv" }));
  const a = document.createElement("a");
  a.href = url; a.download = name; a.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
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
  const [preview, setPreview] = useState<SaveResult | null>(null);
  const [probs, setProbs] = useState<Problem[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const dry = async (csv: string, m: "merge" | "replace") => {
    setBusy(true); setErr(null); setProbs([]); setPreview(null);
    try { setPreview(await (await shopApi()).importCsv(props.sheet, csv, m, true, props.version)); }
    catch (e) { const p = problemsOf(e); if (p.length) setProbs(p); else setErr(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  };
  const commit = async () => {
    if (!pending) return;
    setBusy(true);
    try {
      const r = await (await shopApi()).importCsv(props.sheet, pending.csv, mode, false, props.version);
      setPending(null);
      props.onImported(r);
    } catch (e) { const p = problemsOf(e); if (p.length) setProbs(p); else setErr(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  };
  const lines = preview ? Object.entries(preview.diff).flatMap(([s, d]) => diffLines(d, 12).map((l) => `${s.replace(/_/g, " ")}: ${l}`)) : [];

  return (
    <>
      <button className="btn small" onClick={async () => {
        try { download(`${props.sheet}.csv`, await (await shopApi()).exportCsv(props.sheet)); }
        catch (e) { props.toast(e instanceof Error ? e.message : String(e), true); }
      }}>Export CSV</button>
      <button className="btn small" disabled={props.disabled} title={props.disabled ? "Save or discard your edits first" : "Import the mfgr.shopio sheet"}
        onClick={() => file.current?.click()}>Import CSV…</button>
      <input ref={file} type="file" accept=".csv,text/csv" hidden onChange={async (e) => {
        const f = e.target.files?.[0];
        e.target.value = "";
        if (!f) return;
        const csv = await f.text();
        setPending({ name: f.name, csv });
        void dry(csv, mode);
      }} />
      {pending && (
        <Dialog title={`Import ${props.sheet.replace("_", " ")}`} wide onClose={() => setPending(null)}
          footer={<>
            <span className="spacer" />
            <button className="btn" onClick={() => setPending(null)}>Cancel</button>
            <button className="btn primary" disabled={busy || !preview || !preview.changed} onClick={commit}>
              {busy ? "Working…" : preview && !preview.changed ? "Nothing to import" : "Import"}
            </button>
          </>}>
          <p className="muted" style={{ marginTop: 0 }}><span className="num">{pending.name}</span>: the same sheet <span className="num">python -m mfgr.shopio shop</span> reads. Columns it does not carry keep their current values.</p>
          <div className="seg small" role="radiogroup" aria-label="Import mode" style={{ marginBottom: 10 }}>
            {(["merge", "replace"] as const).map((m) => (
              <button key={m} className={mode === m ? "on" : ""} role="radio" aria-checked={mode === m}
                onClick={() => { setMode(m); void dry(pending.csv, m); }}>
                {m === "merge" ? "Merge: update and add rows" : "Replace: the sheet is the whole list"}
              </button>
            ))}
          </div>
          {busy && !preview && <div className="sk-line" style={{ width: "60%" }} />}
          {err && <div className="shop-problems"><div>{err}</div></div>}
          {probs.length > 0 && (
            <div className="shop-problems"><div className="dh">{probs.length} problem(s) in the sheet</div>
              <ul>{probs.map((p, i) => <li key={i}>{p.row ? `${p.row} · ` : ""}{p.message}</li>)}</ul></div>
          )}
          {preview && (preview.changed
            ? <ul className="csv-preview">{lines.map((l, i) => <li key={i}>{l}</li>)}</ul>
            : <div className="faint">The sheet matches the shop: nothing would change.</div>)}
        </Dialog>
      )}
    </>
  );
}
