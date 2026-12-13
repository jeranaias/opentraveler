// Assemblies: every imported BOM with its state, and the import dialog (indented BOM,
// optional build sequence, assembly STEP and item meshes).

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { MOCK } from "../api";
import { StatusChip } from "../components/Chips";
import { Dialog } from "../components/Dialog";
import { ActiveProjectStrip } from "../components/ProjectDashboard";
import { fmtAgo, fmtTime } from "../format";
import { projectOptionLabel, withProjectHash, type AsmSort, type ProjectsOverview } from "../projects";
import type { DraftStatus } from "../types";
import { asmApi } from "./api";
import type { AsmSummary } from "./types";
import "./asm.css";

type AsmStatusFilter = "all" | "review" | "approved" | "released";

export function AssembliesList(props: {
  toast: (m: string, err?: boolean) => void;
  project?: string;
  projectsOverview?: ProjectsOverview | null;
  onProjectChange?: (project: string) => void;
}) {
  const [rows, setRows] = useState<AsmSummary[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [importing, setImporting] = useState(false);
  const [localProject, setLocalProject] = useState("");
  const [status, setStatus] = useState<AsmStatusFilter>("all");
  const [sort, setSort] = useState<AsmSort>("updated");
  const [q, setQ] = useState("");
  const [qDeb, setQDeb] = useState("");

  const project = props.project !== undefined ? props.project : localProject;
  const setProject = useCallback((next: string) => {
    if (props.onProjectChange) props.onProjectChange(next);
    else setLocalProject(next);
  }, [props.onProjectChange]);

  const [loading, setLoading] = useState(false);
  const reqSeq = useRef(0);

  useEffect(() => { const t = window.setTimeout(() => setQDeb(q), 180); return () => window.clearTimeout(t); }, [q]);

  const load = useCallback(async () => {
    const my = ++reqSeq.current;
    setLoading(true);
    try {
      const next = await (await asmApi()).list({
        project: project || undefined,
        q: qDeb || undefined,
        status: status === "all" ? undefined : status,
        sort,
      });
      if (my !== reqSeq.current) return;
      setRows(next);
      setErr(null);
    } catch (e) {
      if (my !== reqSeq.current) return;
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      if (my === reqSeq.current) setLoading(false);
    }
  }, [project, qDeb, status, sort]);

  useEffect(() => { void load(); }, [load]);

  const activeDash = useMemo(
    () => (project ? props.projectsOverview?.projects.find((p) => p.name === project) ?? null : null),
    [project, props.projectsOverview],
  );

  const isReviewStatus = (s: string) => s === "drafted" || s === "in_review";
  const open = rows?.filter((r) => isReviewStatus(r.status)).length ?? 0;
  const qCount = rows?.reduce((a, r) => a + r.open_questions, 0) ?? 0;
  const totalChecksPass = rows?.reduce((a, r) => a + (r.checks_passed ?? 0), 0) ?? 0;
  const totalChecks = rows?.reduce((a, r) => a + (r.checks_total ?? 0), 0) ?? 0;
  const projectList = props.projectsOverview?.projects ?? [];

  return (
    <div className="page asm-list">
      <div className="page-head">
        <div className="ph-title">
          <h1>Assemblies</h1>
          <span className="muted">
            {project
              ? <>Showing assemblies in <b>{project}</b>: MBOM, assembly routing, step player, kits, work instructions and travelers.</>
              : "An indented BOM becomes an MBOM, an assembly routing, kits, work instructions and travelers, each awaiting review before release."}
          </span>
        </div>
        {rows && (
          <div className="stats">
            <div className="stat"><span className="v num">{rows.length}</span><span className="l">Assemblies</span></div>
            <div className={`stat${open ? " accent" : ""}`}><span className="v num">{open}</span><span className="l">In review</span></div>
            <div className={`stat${qCount ? " warn" : ""}`}><span className="v num">{qCount}</span><span className="l">Questions</span></div>
            {totalChecks > 0 && (
              <div className={`stat${totalChecksPass === totalChecks ? " ok" : " warn"}`}>
                <span className="v num">{totalChecksPass}/{totalChecks}</span><span className="l">Checks pass</span>
              </div>
            )}
          </div>
        )}
        <button className="btn primary" onClick={() => setImporting(true)}>
          <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M6 1.5v9M1.5 6h9" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>
          Import BOM
        </button>
      </div>

      {activeDash && <ActiveProjectStrip dashboard={activeDash} onClear={() => setProject("")} />}

      <div className="toolbar">
        <div className="seg" role="tablist" aria-label="Filter assemblies by status">
          {([
            { id: "all", label: "All" },
            { id: "review", label: "In review" },
            { id: "approved", label: "Approved" },
            { id: "released", label: "Released" },
          ] as { id: AsmStatusFilter; label: string }[]).map((st) => (
            <button key={st.id} type="button" role="tab" aria-selected={status === st.id} className={status === st.id ? "on" : ""} onClick={() => setStatus(st.id)}>
              {st.label}
            </button>
          ))}
        </div>
        <div className="searchbox">
          <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><circle cx="7" cy="7" r="4.5" stroke="currentColor" strokeWidth="1.5" fill="none" /><path d="M10.5 10.5L14 14" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>
          <input
            value={q}
            placeholder={project ? `Search assemblies in ${project}…` : "Root part, description, project, BOM item"}
            aria-label="Search assemblies"
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Escape") { setQ(""); setQDeb(""); } }}
          />
        </div>
        {projectList.length > 0 && (
          <select className="select" value={project} onChange={(e) => setProject(e.target.value)} aria-label="Filter assemblies by project">
            <option value="">All projects ({props.projectsOverview?.totals?.assemblies?.total ?? 0})</option>
            {projectList.map((p) => <option key={p.name} value={p.name}>{projectOptionLabel(p, "assemblies")}</option>)}
          </select>
        )}
        <select className="select" value={sort} onChange={(e) => setSort(e.target.value as AsmSort)} aria-label="Sort assemblies">
          <option value="updated">Recently updated</option>
          <option value="project">Project (A–Z)</option>
          <option value="root">Root part</option>
          <option value="checks">Most checks failing</option>
          <option value="ops">Most operations</option>
        </select>
        {(project || status !== "all" || qDeb.trim()) && (
          <button type="button" className="btn small ghost" onClick={() => { setProject(""); setStatus("all"); setQ(""); setQDeb(""); }}>
            Clear filters
          </button>
        )}
        <span className="spacer" />
        <button type="button" className="btn ghost" disabled={loading} onClick={() => void load()}>{loading ? "Refreshing…" : "Refresh"}</button>
      </div>

      {err && <div className="err-box">{err}</div>}
      {!rows && !err && <div className="cards">{[0, 1, 2].map((i) => <div key={i} className="pcard skel"><div className="pc-body"><div className="sk-line" style={{ width: 140 }} /><div className="sk-line" style={{ width: 220 }} /></div></div>)}</div>}
      {rows && rows.length === 0 && (
        <div className="empty asm-empty">
          <b>{project || status !== "all" || qDeb.trim() ? "No assemblies match these filters" : "No assemblies yet"}</b>
          <span className="muted">
            {project || status !== "all" || qDeb.trim()
              ? "Try switching back to All projects or clearing the search filter."
              : "Import an indented BOM (CSV, XLSX or JSON). Add the shop's build sequence to seed the routing, or let OpenTraveler draft the order and ask about its guesses."}
          </span>
          {project || status !== "all" || qDeb.trim()
            ? <button className="btn" onClick={() => { setProject(""); setStatus("all"); setQ(""); setQDeb(""); }}>Show all assemblies</button>
            : <button className="btn primary" onClick={() => setImporting(true)}>Import BOM</button>}
        </div>
      )}
      {rows && rows.length > 0 && (
        <div className="cards">
          {rows.map((r, i) => (
            <a key={r.id} className={`pcard asm-card s-${r.status}`} href={withProjectHash(`#/assemblies/${encodeURIComponent(r.id)}`, project)} style={{ animationDelay: `${Math.min(i, 12) * 35}ms` }}>
              <div className="asm-card-top">
                <AsmGlyph />
                <StatusChip s={r.status as DraftStatus} />
                <span className="spacer" />
                {r.open_questions > 0
                  ? <span className="pc-flags has"><span className="dot" />{r.open_questions} question{r.open_questions > 1 ? "s" : ""}</span>
                  : r.checks_failed > 0 ? <span className="pc-flags has"><span className="dot" />{r.checks_failed} check{r.checks_failed > 1 ? "s" : ""} failing</span>
                    : <span className="pc-flags"><span className="dot" />Checks clear</span>}
              </div>
              <div className="pc-body">
                <div className="pc-title">
                  <span className="pn num">{r.root}</span>
                  {r.revision && <span className="rev">rev {r.revision}</span>}
                  <span className="spacer" />
                  <span className="faint ago" title={fmtTime(r.updated_at)}>{fmtAgo(r.updated_at)}</span>
                </div>
                <div className="pc-desc">{r.description || <span className="faint">No description</span>}</div>
                {r.project && <div style={{ marginTop: 2 }}><span className="proj-badge">{r.project}</span></div>}
                {r.checks && r.checks.length > 0 && (
                  <div className="proj-gates" style={{ marginTop: 6 }} aria-label={`Assembly checks for ${r.root}`}>
                    {r.checks.map((c) => (
                      <span key={c.id} className={`proj-gate-dot ${c.ok ? "ok" : c.waived ? "waived" : "fail"}`}
                        title={`${c.id} ${c.name}: ${c.ok ? "PASS" : c.waived ? "WAIVED" : `FAIL (${c.findings})`}`}>
                        {c.id.replace("ASM-", "")}
                      </span>
                    ))}
                  </div>
                )}
                <div className="pc-stats">
                  <span title="BOM lines"><b className="num">{r.parts}</b> lines</span>
                  <span title="Assembly operations"><b className="num">{r.ops}</b> ops</span>
                  {r.checks_total != null && r.checks_total > 0 && (
                    <span title="Assembly checks passed"><b className="num">{r.checks_passed ?? 0}/{r.checks_total}</b> checks</span>
                  )}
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
      {importing && <ImportDialog defaultProject={project} onClose={() => setImporting(false)} onDone={(id) => { setImporting(false); props.toast("Assembly drafted"); location.hash = withProjectHash(`#/assemblies/${encodeURIComponent(id)}`, project); }} />}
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

const MAX_IMPORT_FILE_BYTES = 100 * 1024 * 1024;
const MAX_IMPORT_TOTAL_BYTES = 250 * 1024 * 1024;
const MAX_MESH_FILES = 128;

function ImportDialog(props: { defaultProject?: string; onClose: () => void; onDone: (id: string) => void }) {
  const [bom, setBom] = useState<File | null>(null);
  const [seq, setSeq] = useState<File | null>(null);
  const [step, setStep] = useState<File | null>(null);
  const [meshes, setMeshes] = useState<File[]>([]);
  const [project, setProject] = useState(props.defaultProject ?? "");
  const [mass, setMass] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const ctlRef = useRef<AbortController | null>(null);

  useEffect(() => () => { ctlRef.current?.abort(); }, []);

  const go = async () => {
    if (!bom || busy) return;
    let parsedMass: string | undefined;
    if (mass.trim()) {
      const m = Number(mass.trim().replace(",", "."));
      if (!Number.isFinite(m) || m <= 0) {
        setErr("Declared mass must be a positive number in kg");
        return;
      }
      parsedMass = String(m);
    }
    if (meshes.length > MAX_MESH_FILES) {
      setErr(`At most ${MAX_MESH_FILES} mesh files can be attached in one upload`);
      return;
    }
    const allFiles = [bom, ...(seq ? [seq] : []), ...(step ? [step] : []), ...meshes];
    let totalBytes = 0;
    for (const f of allFiles) {
      if (f.size > MAX_IMPORT_FILE_BYTES) {
        setErr(`File '${f.name}' exceeds the 100 MB per-file cap`);
        return;
      }
      totalBytes += f.size;
    }
    if (totalBytes > MAX_IMPORT_TOTAL_BYTES) {
      setErr("Total upload size exceeds 250 MB");
      return;
    }
    ctlRef.current?.abort();
    const ctl = new AbortController();
    ctlRef.current = ctl;
    setBusy(true);
    setErr(null);
    let createdId: string | null = null;
    try {
      const v = await (await asmApi()).importBom(
        { bom, sequence: seq, step, meshes, project: project.trim() || undefined, declared_mass_kg: parsedMass },
        ctl.signal,
      );
      createdId = v.id;
    } catch (e) {
      if ((e as Error)?.name !== "AbortError") {
        setErr(e instanceof Error ? e.message : String(e));
      }
    } finally {
      if (ctlRef.current === ctl) ctlRef.current = null;
      setBusy(false);
    }
    if (createdId) props.onDone(createdId);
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
