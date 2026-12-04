// Assemblies: every imported BOM with its state, and the import dialog (indented BOM,
// optional build sequence, assembly STEP and item meshes).

import { useEffect, useState } from "react";
import { MOCK } from "../api";
import { StatusChip } from "../components/Chips";
import { Dialog } from "../components/Dialog";
import { fmtAgo, fmtTime } from "../format";
import type { DraftStatus } from "../types";
import { asmApi } from "./api";
import type { AsmSummary } from "./types";
import "./asm.css";

export function AssembliesList(props: { toast: (m: string, err?: boolean) => void }) {
  const [rows, setRows] = useState<AsmSummary[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [importing, setImporting] = useState(false);

  const load = async () => {
    try { setRows(await (await asmApi()).list()); setErr(null); } catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
  };
  useEffect(() => { void load(); }, []);

  const open = rows?.filter((r) => r.status === "drafted" || r.status === "in_review").length ?? 0;
  const q = rows?.reduce((a, r) => a + r.open_questions, 0) ?? 0;

  return (
    <div className="page asm-list">
      <div className="page-head">
        <div className="ph-title">
          <h1>Assemblies</h1>
          <span className="muted">An indented BOM becomes an MBOM, an assembly routing, kits, work instructions and travelers, each awaiting review before release.</span>
        </div>
        {rows && (
          <div className="stats">
            <div className="stat"><span className="v num">{rows.length}</span><span className="l">Assemblies</span></div>
            <div className={`stat${open ? " accent" : ""}`}><span className="v num">{open}</span><span className="l">In review</span></div>
            <div className={`stat${q ? " warn" : ""}`}><span className="v num">{q}</span><span className="l">Questions</span></div>
          </div>
        )}
        <button className="btn primary" onClick={() => setImporting(true)}>
          <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M6 1.5v9M1.5 6h9" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>
          Import BOM
        </button>
      </div>
      {err && <div className="err-box">{err}</div>}
      {!rows && !err && <div className="cards">{[0, 1, 2].map((i) => <div key={i} className="pcard skel"><div className="pc-body"><div className="sk-line" style={{ width: 140 }} /><div className="sk-line" style={{ width: 220 }} /></div></div>)}</div>}
      {rows && rows.length === 0 && (
        <div className="empty asm-empty">
          <b>No assemblies yet</b>
          <span className="muted">Import an indented BOM (CSV, XLSX or JSON). Add the shop's build sequence to seed the routing, or let OpenTraveler draft the order and ask about its guesses.</span>
          <button className="btn primary" onClick={() => setImporting(true)}>Import BOM</button>
        </div>
      )}
      {rows && rows.length > 0 && (
        <div className="cards">
          {rows.map((r, i) => (
            <a key={r.id} className={`pcard asm-card s-${r.status}`} href={`#/assemblies/${encodeURIComponent(r.id)}`} style={{ animationDelay: `${Math.min(i, 12) * 35}ms` }}>
              <div className="asm-card-top">
                <AsmGlyph />
                <StatusChip s={r.status as DraftStatus} />
                <span className="spacer" />
                {r.open_questions > 0
                  ? <span className="pc-flags has"><span className="dot" />{r.open_questions} question{r.open_questions > 1 ? "s" : ""}</span>
                  : r.checks_failed > 0 ? <span className="pc-flags has"><span className="dot" />{r.checks_failed} check{r.checks_failed > 1 ? "s" : ""} failing</span>
                    : <span className="pc-flags"><span className="dot" />Nothing to decide</span>}
              </div>
              <div className="pc-body">
                <div className="pc-title">
                  <span className="pn num">{r.root}</span>
                  {r.revision && <span className="rev">rev {r.revision}</span>}
                  <span className="spacer" />
                  <span className="faint ago" title={fmtTime(r.updated_at)}>{fmtAgo(r.updated_at)}</span>
                </div>
                <div className="pc-desc">{r.description || <span className="faint">No description</span>}</div>
                {r.project && <div className="pc-mat">{r.project}</div>}
                <div className="pc-stats">
                  <span title="BOM lines"><b className="num">{r.parts}</b> lines</span>
                  <span title="Assembly operations"><b className="num">{r.ops}</b> ops</span>
                  <span className="spacer" />
                  <span title={r.sequence_source === "imported" ? "Routing seeded from the shop's build sequence" : "Build order drafted by rule"}>
                    {r.sequence_source === "imported" ? "Shop sequence" : "Drafted order"}
                  </span>
                  {r.serials > 0 && <span title="Serials on the floor"><b className="num">{r.serials}</b> SN</span>}
                </div>
              </div>
            </a>
          ))}
        </div>
      )}
      {importing && <ImportDialog onClose={() => setImporting(false)} onDone={(id) => { setImporting(false); props.toast("Assembly drafted"); location.hash = `#/assemblies/${encodeURIComponent(id)}`; }} />}
    </div>
  );
}

function AsmGlyph() {
  return (
    <svg className="asm-glyph" width="22" height="22" viewBox="0 0 22 22" aria-hidden="true">
      <rect x="2" y="12" width="8" height="8" rx="1.6" fill="none" stroke="currentColor" strokeWidth="1.3" opacity="0.55" />
      <rect x="12" y="12" width="8" height="8" rx="1.6" fill="none" stroke="currentColor" strokeWidth="1.3" opacity="0.55" />
      <rect x="7" y="2" width="8" height="8" rx="1.6" fill="none" stroke="var(--brand-accent)" strokeWidth="1.5" />
      <path d="M11 10v2M6 12v-1h10v1" fill="none" stroke="currentColor" strokeWidth="1.2" opacity="0.55" />
    </svg>
  );
}

function ImportDialog(props: { onClose: () => void; onDone: (id: string) => void }) {
  const [bom, setBom] = useState<File | null>(null);
  const [seq, setSeq] = useState<File | null>(null);
  const [step, setStep] = useState<File | null>(null);
  const [meshes, setMeshes] = useState<File[]>([]);
  const [project, setProject] = useState("");
  const [mass, setMass] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const go = async () => {
    if (!bom) return;
    setBusy(true); setErr(null);
    try {
      const v = await (await asmApi()).importBom({ bom, sequence: seq, step, meshes, project, declared_mass_kg: mass });
      props.onDone(v.id);
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)); setBusy(false); }
  };

  return (
    <Dialog title="Import an assembly" onClose={props.onClose} wide footer={<>
      <span className="faint">{MOCK ? "The sample has one assembly: run the server to import your own." : "Large assemblies draft in the background."}</span>
      <span className="spacer" />
      <button className="btn" onClick={props.onClose}>Cancel</button>
      <button className="btn primary" disabled={!bom || busy} onClick={() => void go()}>{busy ? "Drafting…" : "Import and draft"}</button>
    </>}>
      <div className="form asm-import">
        <FileRow label="Indented BOM" hint="CSV, XLSX or JSON. Columns: level, part number, description, qty, unit; optional find, kind, mass, mesh, supplier, cost, partner." accept=".csv,.xlsx,.json" required onFiles={(f) => setBom(f[0] ?? null)} files={bom ? [bom] : []} />
        <FileRow label="Build sequence" hint="Optional JSON: steps with title, kind, the parts they consume and fixtures. Seeds the routing; without it the order is drafted and the guesses become questions." accept=".json" onFiles={(f) => setSeq(f[0] ?? null)} files={seq ? [seq] : []} />
        <FileRow label="Assembly STEP" hint="Optional: placements of every occurrence, for the step player and the drawing." accept=".step,.stp" onFiles={(f) => setStep(f[0] ?? null)} files={step ? [step] : []} />
        <FileRow label="Item meshes" hint="Optional STL or GLB per item, named by part number." accept=".stl,.glb" multiple onFiles={setMeshes} files={meshes} />
        <div className="asm-import-row2">
          <label><span>Project</span><input value={project} onChange={(e) => setProject(e.target.value)} placeholder="Optional" /></label>
          <label><span>Declared mass <i className="unit">kg</i></span><input value={mass} onChange={(e) => setMass(e.target.value)} inputMode="decimal" placeholder="Optional: checked against the roll-up" /></label>
        </div>
        {err && <div className="err-box">{err}</div>}
      </div>
    </Dialog>
  );
}

function FileRow(props: { label: string; hint: string; accept: string; required?: boolean; multiple?: boolean; files: File[]; onFiles: (f: File[]) => void }) {
  return (
    <label className={`asm-file${props.files.length ? " has" : ""}`}>
      <span className="asm-file-l">{props.label}{props.required && <i className="req">required</i>}</span>
      <span className="asm-file-h faint">{props.hint}</span>
      <span className="asm-file-v">{props.files.length ? props.files.map((f) => f.name).join(", ") : "Choose file…"}</span>
      <input type="file" accept={props.accept} multiple={props.multiple} onChange={(e) => props.onFiles([...(e.target.files ?? [])])} />
    </label>
  );
}
