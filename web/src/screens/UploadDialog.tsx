import { useEffect, useRef, useState } from "react";
import { api, type UploadFields } from "../api";
import { Dialog } from "../components/Dialog";
import { PrintRequirements, emptyPrint, rowProblems, toRequest, type MetaFields, type PrintState } from "../components/PrintRequirements";

const MODEL_RE = /\.(step|stp|stl|obj|glb|3mf|dxf|svg)$/i;
const CUT_DXF_RE = /\.(dxf|svg)$/i;

const PROCESS_FAMILIES: { value: string; label: string }[] = [
  { value: "", label: "Auto-detect from geometry & material" },
  { value: "machined", label: "Machined" },
  { value: "routed_panel", label: "Routed panel (flat sheet / composite)" },
  { value: "printed", label: "3D printed (FDM / SLS / MJF)" },
  { value: "moulded_shell", label: "Moulded shell / lay-up" },
  { value: "wound_tube", label: "Wound tube" },
  { value: "cored_control_surface", label: "Cored control surface" },
];

/** Parse part number and optional explicit revision token from a filename.
 * Requires an explicit `rev` prefix so part suffixes like `-F` stay part of the part number. */
export function parseFilename(filename: string, defaultRevision = "A"): { part_number: string; revision: string } {
  const base = filename.replace(MODEL_RE, "");
  const m = /^(.*?)[_ -]+rev[_ -]?([A-Z0-9.]{1,8})$/i.exec(base);
  return {
    part_number: m ? m[1] : base,
    revision: m ? m[2].toUpperCase() : defaultRevision,
  };
}

export function UploadDialog(props: { onClose: () => void; onUploaded: (id: string | null) => void; initialFile?: File | null; defaultProject?: string }) {
  const [file, setFile] = useState<File | null>(null);
  const [cutDxf, setCutDxf] = useState<File | null>(null);
  const [makeBuy, setMakeBuy] = useState<"make" | "buy" | "consumable">("make");
  const [serialized, setSerialized] = useState(false);
  const [f, setF] = useState({
    part_number: "", revision: "A", description: "", material: "", quantity: "", finish: "",
    process_family: "", project: props.defaultProject ?? "",
    supplier: "", mpn: "", mass_kg: "", shell_thickness_mm: "", spec: "",
    facility: "", unit_cost: "", currency: "", ply_schedule: "", cure_cycle: "",
  });
  const [print, setPrint] = useState<PrintState>(emptyPrint);
  const [over, setOver] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const cutDxfInput = useRef<HTMLInputElement>(null);

  const take = (fl: File | undefined) => {
    if (!fl) return;
    if (!MODEL_RE.test(fl.name)) {
      setErr(`${fl.name} is not a supported file (.step, .stp, .stl, .obj, .glb, .3mf, .dxf, .svg).`);
      return;
    }
    setErr(null);
    setFile(fl);
    if (!f.part_number) {
      const parsed = parseFilename(fl.name, f.revision);
      setF((s) => ({ ...s, part_number: parsed.part_number, revision: parsed.revision }));
    }
  };

  const takeCutDxf = (fl: File | undefined) => {
    if (!fl) return;
    if (!CUT_DXF_RE.test(fl.name)) {
      setErr(`${fl.name} is not a supported 1:1 cut profile (.dxf or .svg).`);
      return;
    }
    setErr(null);
    setCutDxf(fl);
  };

  // a file dropped on the page opens this dialog with it
  const initial = useRef(props.initialFile);
  useEffect(() => { if (initial.current) take(initial.current); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const badRows = print.rows.filter((r) => rowProblems(r)).length;
  const needFile = makeBuy === "make";
  const valid = (!needFile || !!file) && f.part_number.trim() !== "" && (f.quantity === "" || /^\d+$/.test(f.quantity)) && badRows === 0;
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
    if (!valid) return;
    setBusy(true);
    setErr(null);
    try {
      const fields: UploadFields = {
        file, cut_dxf: cutDxf, ...f, make_buy: makeBuy, serialized,
        part_number: f.part_number.trim(), revision: f.revision.trim() || "A", ...toRequest(print),
      };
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
    <Dialog title="New item" onClose={props.onClose} wide
      footer={<>
        <button className="btn" onClick={props.onClose}>Cancel</button>
        {badRows > 0 && <span className="faint foot-note">{badRows} requirement row{badRows > 1 ? "s" : ""} to fix</span>}
        <button className="btn primary" disabled={!valid || busy} onClick={submit}>{busy ? "Uploading…" : "Upload and draft"}</button>
      </>}>
      {err && <div className="err-box">{err}</div>}
      <div className="form">
        <label className="full">
          Item type
          <select value={makeBuy} onChange={(e) => setMakeBuy(e.target.value as "make" | "buy" | "consumable")} disabled={busy}>
            <option value="make">Make (manufactured part — STEP, mesh, DXF or SVG)</option>
            <option value="buy">Buy (COTS / vendor part — Source-Control / Envelope drawing)</option>
            <option value="consumable">Consumable (adhesive / paint / fastener pack — Spec sheet)</option>
          </select>
        </label>
        <div
          className={`drop${over ? " over" : ""}${file ? " has" : ""}`}
          onClick={() => input.current?.click()}
          onDragOver={(e) => { e.preventDefault(); setOver(true); }}
          onDragLeave={() => setOver(false)}
          onDrop={(e) => { e.preventDefault(); setOver(false); take(e.dataTransfer.files[0]); }}
        >
          <svg width="26" height="26" viewBox="0 0 28 28" aria-hidden="true"><path d="M14 19V8M9 12.5L14 7.5l5 5M6 22h16" stroke="currentColor" strokeWidth="1.6" fill="none" strokeLinecap="round" strokeLinejoin="round" /></svg>
          {file ? <span><b>{file.name}</b> <span className="muted">{(file.size / 1024).toFixed(0)} KB · click to replace</span></span>
            : <span>Drop a STEP, mesh (.stl/.obj/.glb/.3mf), or 2D profile (.dxf/.svg) here{needFile ? "" : " (optional)"}</span>}
          <input ref={input} type="file" accept=".step,.stp,.stl,.obj,.glb,.3mf,.dxf,.svg" hidden onChange={(e) => take(e.target.files?.[0])} />
        </div>
        {field("part_number", "Part number *", { autoFocus: true })}
        {field("revision", "Revision")}
        {field("description", "Description", undefined, true)}
        {field("material", "Material", { placeholder: "e.g. 6061-T6 (leave blank to be asked)" })}
        {field("quantity", "Typical lot size", { inputMode: "numeric", placeholder: "pcs" })}
        {field("finish", "Finish", { placeholder: "e.g. Clear anodize" })}
        {field("project", "Project / programme", { placeholder: "Optional project name" })}
        {makeBuy === "make" && (
          <label>
            Process family
            <select value={f.process_family} onChange={(e) => setF((s) => ({ ...s, process_family: e.target.value }))} disabled={busy}>
              {PROCESS_FAMILIES.map((pf) => <option key={pf.value} value={pf.value}>{pf.label}</option>)}
            </select>
          </label>
        )}
        {makeBuy === "make" && field("shell_thickness_mm", "Thickness (mm, for DXF/SVG or shell)", { inputMode: "decimal", placeholder: "e.g. 3.0" })}
        {field("facility", "Facility / cell", { placeholder: "e.g. Composite shop / CNC cell" })}
        {field("unit_cost", "Unit cost", { inputMode: "decimal", placeholder: "e.g. 42.50" })}
        {field("currency", "Currency", { placeholder: "e.g. AUD, USD, EUR" })}
        {field("mass_kg", "Declared mass (kg)", { inputMode: "decimal", placeholder: "e.g. 0.125" })}
        {makeBuy === "make" && field("ply_schedule", "Ply schedule", { placeholder: "e.g. 2x 200 g/m2 glass + core" })}
        {makeBuy === "make" && field("cure_cycle", "Cure cycle", { placeholder: "e.g. 60 C for 4 h" })}
        {makeBuy !== "make" && field("supplier", "Supplier", { placeholder: "e.g. Acme Aerospace" })}
        {makeBuy !== "make" && field("mpn", "Manufacturer part number", { placeholder: "e.g. AC-200-S" })}
        {makeBuy !== "make" && field("spec", "Governing spec / datasheet", { placeholder: "e.g. MIL-PRF-85285 / TDS" })}
        {makeBuy === "make" && (
          <div className="full upload-slot">
            <span className="upload-slot-l">1:1 Cut DXF / flat profile (optional)</span>
            <div className="upload-slot-row">
              <button type="button" className="btn small" disabled={busy} onClick={() => cutDxfInput.current?.click()}>
                {cutDxf ? "Replace cut DXF…" : "Attach 1:1 cut DXF…"}
              </button>
              {cutDxf
                ? <span className="num">{cutDxf.name} <button type="button" className="linkbtn" onClick={() => setCutDxf(null)}>Remove</button></span>
                : <span className="faint">Unscaled 1:1 router / laser cut profile (.dxf, .svg)</span>}
              <input ref={cutDxfInput} type="file" accept=".dxf,.svg" hidden onChange={(e) => takeCutDxf(e.target.files?.[0])} />
            </div>
          </div>
        )}
        <label className="full upload-check">
          <input type="checkbox" checked={serialized} disabled={busy} onChange={(e) => setSerialized(e.target.checked)} />
          <span>Serialized item (require per-unit serial traceability &amp; 100% inspection)</span>
        </label>
      </div>
      <PrintRequirements value={print} onChange={setPrint} onFields={fillFields} disabled={busy} />
    </Dialog>
  );
}
