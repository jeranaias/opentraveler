import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { MOCK, api } from "../api";
import type { DraftSummary } from "../types";
import { StatusChip } from "../components/Chips";
import { Thumb } from "../components/Thumb";
import { useCountUp } from "../components/theme";
import { fmtAgo, fmtMin, fmtTime } from "../format";
import { UploadDialog } from "./UploadDialog";
import { FirstRun } from "./FirstRun";

type Filter = "all" | "review" | "approved" | "released";
const FILTERS: { id: Filter; label: string; test: (r: DraftSummary) => boolean }[] = [
  { id: "all", label: "All", test: () => true },
  { id: "review", label: "To review", test: (r) => r.status === "drafted" || r.status === "in_review" || !!r.pending },
  { id: "approved", label: "Approved", test: (r) => r.status === "approved" || r.status === "releasing" },
  { id: "released", label: "Released", test: (r) => r.status === "released" },
];
type Sort = "updated" | "part" | "flags";

function Stat(props: { n: number; label: string; tone?: "warn" | "ok" | "accent" }) {
  const v = useCountUp(props.n, 650);
  return (
    <div className={`stat${props.tone ? ` ${props.tone}` : ""}`}>
      <span className="v num">{Math.round(v)}</span>
      <span className="l">{props.label}</span>
    </div>
  );
}

function cycle(r: DraftSummary): { v: string; l: string } | null {
  if (r.run_min == null || r.setup_min == null) return null;
  if (r.quantity) return { v: fmtMin(r.setup_min / r.quantity + r.run_min), l: `min/part at lot ${r.quantity}` };
  return { v: fmtMin(r.run_min), l: "min/part run" };
}

function PartCard(props: { r: DraftSummary; i: number }) {
  const { r } = props;
  const href = `#/drafts/${encodeURIComponent(r.id)}`;
  const c = cycle(r);
  const open = r.status === "drafted" || r.status === "in_review";
  const work = r.decisions ?? r.flags;
  return (
    <a className={`pcard s-${r.status}${r.pending ? " pending" : ""}`} href={href} style={{ animationDelay: `${Math.min(props.i, 12) * 35}ms` }}
      data-card={r.id}>
      <div className="pc-media">
        {r.pending ? <div className="thumb sk" /> : <Thumb draftId={r.id} thumb={r.thumb} alt={r.part_number} />}
        <span className="pc-status">
          {r.pending
            ? (r.pending.state === "failed" ? <span className="chip err" title={r.pending.error ?? ""}>Drafting failed</span> : <span className="chip accent">Drafting…</span>)
            : <StatusChip s={r.status} />}
        </span>
        {open && work != null && !r.pending && (
          <span className={`pc-flags${work ? " has" : ""}`}
            title={r.decisions != null ? `Decisions left: open questions, flagged lines no question explains, draft confirmations${r.flags ? ` (${r.flags} flagged lines)` : ""}` : "Flagged lines"}>
            <span className="dot" />{work ? `${work} ${r.decisions != null ? (work === 1 ? "decision" : "decisions") : "flagged"}` : "Nothing to decide"}
          </span>
        )}
      </div>
      <div className="pc-body">
        <div className="pc-title">
          <span className="pn num">{r.part_number}</span>
          {r.revision && <span className="rev">rev {r.revision}</span>}
          {r.make_buy === "buy" && <span className="rev bought-chip" title="Bought item: receiving inspection only">Bought</span>}
          <span className="spacer" />
          <span className="faint ago" title={fmtTime(r.updated_at)}>{fmtAgo(r.updated_at)}</span>
        </div>
        <div className="pc-desc">{r.description || <span className="faint">No description</span>}</div>
        {r.material && <div className="pc-mat" title={r.material}>{r.material}</div>}
        {r.pending?.state === "failed" && r.pending.filename && r.pending.filename !== r.part_number && (
          <div className="pc-mat faint" title={r.pending.error ?? ""}>{r.pending.filename}</div>
        )}
        <div className="pc-stats">
          {c && <span className="cyc" title="Labor minutes per part: setup spread over the lot, plus run"><b className="num">{c.v}</b><i>{c.l}</i></span>}
          <span className="spacer" />
          {r.ops != null && <span title="Operations"><b className="num">{r.ops}</b> ops</span>}
          {r.chars != null && <span title="Inspection characteristics"><b className="num">{r.chars}</b> checks</span>}
        </div>
        {!!r.questions && open && <div className="pc-q">{r.questions} open question{r.questions > 1 ? "s" : ""}</div>}
      </div>
    </a>
  );
}

function SkeletonCard(props: { i: number }) {
  return (
    <div className="pcard skel" style={{ animationDelay: `${props.i * 35}ms` }} aria-hidden="true">
      <div className="pc-media"><div className="thumb sk" /></div>
      <div className="pc-body">
        <div className="sk-line" style={{ width: "46%" }} />
        <div className="sk-line" style={{ width: "88%" }} />
        <div className="sk-line" style={{ width: "62%" }} />
        <div className="sk-line" style={{ width: "100%", marginTop: 10 }} />
      </div>
    </div>
  );
}

export function PartsList(props: { toast: (m: string, err?: boolean) => void }) {
  const [rows, setRows] = useState<DraftSummary[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [upload, setUpload] = useState<{ file: File | null } | null>(null);
  const [filter, setFilter] = useState<Filter>("all");
  const [sort, setSort] = useState<Sort>("updated");
  const [q, setQ] = useState("");
  const [project, setProject] = useState("");
  const [pageDrag, setPageDrag] = useState(false);
  const search = useRef<HTMLInputElement>(null);
  const grid = useRef<HTMLDivElement>(null);

  const load = useCallback(async () => {
    try { setRows(await (await api()).listDrafts()); setErr(null); }
    catch (e) { setErr(String((e as Error).message ?? e)); }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const shown = useMemo(() => {
    if (!rows) return null;
    const t = q.trim().toLowerCase();
    const f = FILTERS.find((x) => x.id === filter)!;
    const list = rows.filter((r) => f.test(r) && (!project || (r.project ?? "") === project)
      && (!t || [r.part_number, r.description, r.material ?? "", r.project ?? ""].some((s) => s.toLowerCase().includes(t))));
    const by: Record<Sort, (a: DraftSummary, b: DraftSummary) => number> = {
      updated: (a, b) => (b.updated_at ?? "").localeCompare(a.updated_at ?? ""),
      part: (a, b) => a.part_number.localeCompare(b.part_number),
      flags: (a, b) => (b.decisions ?? b.flags ?? -1) - (a.decisions ?? a.flags ?? -1),
    };
    return list.sort(by[sort]);
  }, [rows, filter, sort, q, project]);
  const projects = useMemo(() => [...new Set((rows ?? []).map((r) => r.project).filter((x): x is string => !!x))].sort(), [rows]);

  const counts = useMemo(() => {
    const r = rows ?? [];
    const open = r.filter((x) => x.status === "drafted" || x.status === "in_review");
    return {
      total: r.length,
      review: open.length,
      // distinct decisions (a question that clears 8 lines is 1); flagged lines when not reported
      flags: open.reduce((a, x) => a + (x.decisions ?? x.flags ?? 0), 0),
      exact: open.every((x) => x.decisions != null),
      approved: r.filter((x) => x.status === "approved").length,
      released: r.filter((x) => x.status === "released").length,
    };
  }, [rows]);

  // keyboard: / filter, u upload, arrows (or j/k) move between cards, Enter opens
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey || upload) return;
      const t = e.target as HTMLElement;
      const typing = t && ["INPUT", "SELECT", "TEXTAREA"].includes(t.tagName);
      if (e.key === "/" && !typing) { e.preventDefault(); search.current?.focus(); return; }
      if (typing) return;
      if (e.key === "u") { e.preventDefault(); setUpload({ file: null }); return; }
      const moves: Record<string, number> = { ArrowRight: 1, j: 1, ArrowLeft: -1, k: -1 };
      const cards = [...(grid.current?.querySelectorAll<HTMLAnchorElement>("a.pcard") ?? [])];
      if (!cards.length) return;
      const cols = Math.max(1, Math.round((grid.current!.clientWidth + 16) / (cards[0].offsetWidth + 16)));
      moves.ArrowDown = cols; moves.ArrowUp = -cols;
      const d = moves[e.key];
      if (d == null) return;
      const i = cards.indexOf(document.activeElement as HTMLAnchorElement);
      const n = i < 0 ? 0 : Math.min(cards.length - 1, Math.max(0, i + d));
      e.preventDefault();
      cards[n].focus();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [upload]);

  const onUploaded = (id: string | null) => {
    setUpload(null);
    props.toast("Uploaded. Drafting started.");
    if (id) location.hash = `#/drafts/${encodeURIComponent(id)}`;
    else void load();
  };

  return (
    <div className={`page parts${pageDrag ? " dragging" : ""}`}
      onDragOver={(e) => { if (!upload && e.dataTransfer.types.includes("Files")) { e.preventDefault(); setPageDrag(true); } }}
      onDragLeave={(e) => { if (e.currentTarget === e.target) setPageDrag(false); }}
      onDrop={(e) => { e.preventDefault(); setPageDrag(false); const fl = e.dataTransfer.files[0]; if (fl) setUpload({ file: fl }); }}
    >
      <div className="page-head">
        <div className="ph-title">
          <h1>Parts</h1>
          <span className="muted">Drafts from STEP: routing, inspection plan and drawing, each awaiting review before release.</span>
        </div>
        <div className="stats">
          <Stat n={counts.total} label="Drafts" />
          <Stat n={counts.review} label="To review" tone="accent" />
          <Stat n={counts.flags} label={counts.exact ? "Decisions" : "Flagged lines"} tone="warn" />
          <Stat n={counts.approved} label="Approved" tone="ok" />
          <Stat n={counts.released} label="Released" tone="ok" />
        </div>
      </div>
      <div className="toolbar">
        <div className="seg" role="tablist" aria-label="Filter by status">
          {FILTERS.map((f) => (
            <button key={f.id} role="tab" aria-selected={filter === f.id} className={filter === f.id ? "on" : ""} onClick={() => setFilter(f.id)}>
              {f.label}
              {rows && <span className="n num">{rows.filter(f.test).length}</span>}
            </button>
          ))}
        </div>
        <div className="searchbox">
          <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><circle cx="7" cy="7" r="4.5" stroke="currentColor" strokeWidth="1.5" fill="none" /><path d="M10.5 10.5L14 14" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>
          <input ref={search} placeholder="Part number, description, material" value={q} onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") { setQ(""); (e.target as HTMLInputElement).blur(); }
              if (e.key === "Enter") grid.current?.querySelector<HTMLAnchorElement>("a.pcard")?.focus();
            }} />
          <kbd>/</kbd>
        </div>
        {projects.length > 0 && (
          <select className="select" value={project} onChange={(e) => setProject(e.target.value)} aria-label="Filter by project">
            <option value="">All projects</option>
            {projects.map((x) => <option key={x} value={x}>{x}</option>)}
          </select>
        )}
        <select className="select" value={sort} onChange={(e) => setSort(e.target.value as Sort)} aria-label="Sort">
          <option value="updated">Recently updated</option>
          <option value="part">Part number</option>
          <option value="flags">Most to decide</option>
        </select>
        <div className="spacer" />
        <button className="btn ghost" onClick={() => void load()} title="Refresh">Refresh</button>
        <button className="btn primary" onClick={() => setUpload({ file: null })} title="Upload a STEP file (u)">
          <svg width="13" height="13" viewBox="0 0 14 14" aria-hidden="true"><path d="M7 11V3M3.5 6.5L7 3l3.5 3.5M2 12.5h10" stroke="currentColor" strokeWidth="1.6" fill="none" strokeLinecap="round" strokeLinejoin="round" /></svg>
          Upload STEP…
        </button>
      </div>
      {err && <div className="err-box">Could not load drafts: {err}</div>}
      {/* first run: an empty store (not sample data) gets the setup checklist instead of an empty grid */}
      {!MOCK && rows?.length === 0 && !err ? <FirstRun onUpload={() => setUpload({ file: null })} /> : <div className="cards" ref={grid}>
        {!shown && !err && Array.from({ length: 8 }, (_, i) => <SkeletonCard key={i} i={i} />)}
        {shown?.map((r, i) => <PartCard key={r.id} r={r} i={i} />)}
        {shown && (shown.length > 0 || !rows?.length) && (
          <button className="pcard drop-card" onClick={() => setUpload({ file: null })}>
            <svg width="28" height="28" viewBox="0 0 28 28" aria-hidden="true"><path d="M14 19V8M9 12.5L14 7.5l5 5M6 22h16" stroke="currentColor" strokeWidth="1.6" fill="none" strokeLinecap="round" strokeLinejoin="round" /></svg>
            <span>Drop a STEP file anywhere on this page, or click to upload</span>
            <span className="faint num">.step · .stp</span>
          </button>
        )}
      </div>}
      {shown && shown.length === 0 && rows && rows.length > 0 && (
        <div className="empty">
          No drafts match{q.trim() ? <> “{q.trim()}”</> : ""}{filter !== "all" ? " in this view" : ""}.{" "}
          <button className="btn small" onClick={() => { setQ(""); setFilter("all"); }}>Show all drafts</button>
        </div>
      )}
      {upload && <UploadDialog initialFile={upload.file} onClose={() => setUpload(null)} onUploaded={onUploaded} />}
    </div>
  );
}
