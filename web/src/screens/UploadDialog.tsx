import { useEffect, useRef, useState } from "react";
import { api, type UploadFields } from "../api";
import { Dialog } from "../components/Dialog";
import { PrintRequirements, emptyPrint, rowProblems, toRequest, type MetaFields, type PrintState } from "../components/PrintRequirements";

const STEP_RE = /\.(step|stp)$/i;

export function UploadDialog(props: { onClose: () => void; onUploaded: (id: string | null) => void; initialFile?: File | null }) {
  const [file, setFile] = useState<File | null>(null);
  const [f, setF] = useState({ part_number: "", revision: "A", description: "", material: "", quantity: "", finish: "" });
  const [print, setPrint] = useState<PrintState>(emptyPrint);
  const [over, setOver] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);

  const take = (fl: File | undefined) => {
    if (!fl) return;
    if (!STEP_RE.test(fl.name)) { setErr(`${fl.name} is not a STEP file (.step, .stp).`); return; }
    setErr(null);
    setFile(fl);
    if (!f.part_number) {
      const base = fl.name.replace(STEP_RE, "");
      const m = /^(.*?)[_ -]+(?:rev)?([A-Z]{1,2})$/i.exec(base);
      setF((s) => ({ ...s, part_number: m ? m[1] : base, revision: m ? m[2].toUpperCase() : s.revision }));
    }
  };

  // a file dropped on the page opens this dialog with it
  const initial = useRef(props.initialFile);
  useEffect(() => { if (initial.current) take(initial.current); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const badRows = print.rows.filter((r) => rowProblems(r)).length;
  const valid = !!file && f.part_number.trim() !== "" && (f.quantity === "" || /^\d+$/.test(f.quantity)) && badRows === 0;
  /** a loaded meta.json fills the fields still empty (revision "A" counts as empty) */
  const fillFields = (m: MetaFields) => setF((s) => {
    const n = { ...s };
    for (const k of Object.keys(m) as (keyof MetaFields)[]) {
      const v = m[k];
      if (v != null && (!s[k] || (k === "revision" && s[k] === "A"))) n[k] = v;
    }
    return n;
  });
  const submit = async () => {
    if (!valid || !file) return;
    setBusy(true);
    setErr(null);
    try {
      const fields: UploadFields = { file, ...f, part_number: f.part_number.trim(), revision: f.revision.trim() || "A", ...toRequest(print) };
      const r = await (await api()).uploadPart(fields);
      props.onUploaded(r.id);
    } catch (e) {
      setErr(String((e as Error).message ?? e));
    } finally { setBusy(false); }
  };

  const field = (k: keyof typeof f, label: string, extra?: React.InputHTMLAttributes<HTMLInputElement>, full = false) => (
    <label className={full ? "full" : undefined}>
      {label}
      <input value={f[k]} onChange={(e) => setF((s) => ({ ...s, [k]: e.target.value }))} disabled={busy}
        onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); void submit(); } }} {...extra} />
    </label>
  );

  return (
    <Dialog title="New part" onClose={props.onClose} wide
      footer={<>
        <button className="btn" onClick={props.onClose}>Cancel</button>
        {badRows > 0 && <span className="faint foot-note">{badRows} requirement row{badRows > 1 ? "s" : ""} to fix</span>}
        <button className="btn primary" disabled={!valid || busy} onClick={submit}>{busy ? "Uploading…" : "Upload and draft"}</button>
      </>}>
      {err && <div className="err-box">{err}</div>}
      <div className="form">
        <div
          className={`drop${over ? " over" : ""}${file ? " has" : ""}`}
          onClick={() => input.current?.click()}
          onDragOver={(e) => { e.preventDefault(); setOver(true); }}
          onDragLeave={() => setOver(false)}
          onDrop={(e) => { e.preventDefault(); setOver(false); take(e.dataTransfer.files[0]); }}
        >
          <svg width="26" height="26" viewBox="0 0 28 28" aria-hidden="true"><path d="M14 19V8M9 12.5L14 7.5l5 5M6 22h16" stroke="currentColor" strokeWidth="1.6" fill="none" strokeLinecap="round" strokeLinejoin="round" /></svg>
          {file ? <span><b>{file.name}</b> <span className="muted">{(file.size / 1024).toFixed(0)} KB · click to replace</span></span>
            : <span>Drop a STEP file here, or click to choose</span>}
          <input ref={input} type="file" accept=".step,.stp" hidden onChange={(e) => take(e.target.files?.[0])} />
        </div>
        {field("part_number", "Part number *", { autoFocus: true })}
        {field("revision", "Revision")}
        {field("description", "Description", undefined, true)}
        {field("material", "Material", { placeholder: "e.g. 6061-T6 (leave blank to be asked)" })}
        {field("quantity", "Typical lot size", { inputMode: "numeric", placeholder: "pcs" })}
        {field("finish", "Finish", { placeholder: "e.g. Clear anodize" })}
      </div>
      <PrintRequirements value={print} onChange={setPrint} onFields={fillFields} disabled={busy} />
    </Dialog>
  );
}
