// Per-project dashboards (All-projects overview grid + active-project telemetry strip).
// Visual telemetry: readiness SVG ring, segmented parts status bar (drafted/approved/released),
// drawings accepted bar, and assembly check gate rails.

import { useMemo, useState, type MouseEvent } from "react";
import { BASE, MOCK, getUser } from "../api";
import { fmtAgo } from "../format";
import { filterProjects, sortProjects, withProjectHash, type ProjectDashboard, type ProjectSort, type ProjectsOverview } from "../projects";
import "./projects.css";

function floorPct(num: number, den: number): number {
  return den > 0 ? Math.floor((num / den) * 100) : 0;
}

async function downloadTdpZip(e: MouseEvent<HTMLAnchorElement>, project: string) {
  if (MOCK) return;
  e.preventDefault();
  const href = `${BASE}/projects/${encodeURIComponent(project)}/package.zip`;
  try {
    const u = getUser();
    const res = await fetch(href, {
      credentials: "same-origin",
      headers: u ? { "X-User": u } : {},
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${project}-package.zip`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 10000);
  } catch (err) {
    console.warn("TDP download failed:", err);
  }
}

function ReadinessRing(props: { value: number }) {
  const v = Math.max(0, Math.min(100, Math.round(Number.isFinite(props.value) ? props.value : 0)));
  const r = 16;
  const c = 2 * Math.PI * r;
  const off = c * (1 - v / 100);
  const tone = v >= 85 ? "ok" : v >= 40 ? "" : "warn";
  return (
    <span className={`proj-ring ${tone}`} title={`Overall project readiness: ${v}% (approved parts, accepted drawings, assembly checks)`}>
      <svg viewBox="0 0 40 40" aria-hidden="true">
        <circle className="proj-ring-bg" cx="20" cy="20" r={r} />
        <circle className="proj-ring-fg" cx="20" cy="20" r={r} strokeDasharray={c} strokeDashoffset={off} />
      </svg>
      <span className="proj-ring-val num">{v}%</span>
    </span>
  );
}

function PartsBar(props: { p: ProjectDashboard["parts"] }) {
  const { p } = props;
  const draftedOrReview = p.drafted + p.in_review;
  const approvedOrReleased = p.approved + p.released;
  const segSum = p.released + p.approved + p.in_review + p.drafted + p.failed;
  const t = Math.max(1, p.total, segSum);
  const seg = (n: number, cls: string, title: string) =>
    n > 0 ? <span className={cls} style={{ width: `${Math.min(100, (n / t) * 100)}%` }} title={`${n} ${title}`} /> : null;
  return (
    <div className="proj-meter">
      <div className="proj-meter-row">
        <span className="proj-meter-k">Parts</span>
        <span className="proj-meter-v num">
          <span><b>{p.total}</b> total</span>
          <span>{draftedOrReview} drafted/review</span>
          <span><b>{approvedOrReleased}</b> approved</span>
          {p.failed > 0 && <span className="warn-text">{p.failed} failed</span>}
        </span>
      </div>
      <div className="proj-bar" role="img" aria-label={`Parts: ${draftedOrReview} drafted or in review, ${approvedOrReleased} approved or released, ${p.failed} failed of ${p.total}`}>
        {seg(p.released, "seg-ok", "released")}
        {seg(p.approved, "seg-appr", "approved")}
        {seg(p.in_review, "seg-rev", "in review")}
        {seg(p.drafted, "seg-draft", "drafted")}
        {seg(p.failed, "seg-err", "failed")}
      </div>
    </div>
  );
}

function DrawingsBar(props: { d: ProjectDashboard["drawings"] }) {
  const { d } = props;
  const segSum = d.accepted + d.pending + d.checking;
  const t = Math.max(1, d.total, segSum);
  const accPct = floorPct(d.accepted, d.total);
  const seg = (n: number, cls: string, title: string) =>
    n > 0 ? <span className={cls} style={{ width: `${Math.min(100, (n / t) * 100)}%` }} title={`${n} ${title}`} /> : null;
  return (
    <div className="proj-meter">
      <div className="proj-meter-row">
        <span className="proj-meter-k">Drawings</span>
        <span className="proj-meter-v num">
          <span><b>{d.accepted}/{d.total}</b> accepted ({accPct}%)</span>
          {d.checking > 0 && <span className="warn-text">{d.checking} checking</span>}
        </span>
      </div>
      <div className="proj-bar" role="img" aria-label={`Drawings: ${d.accepted} of ${d.total} accepted (${accPct}%), ${d.checking} checking, ${d.pending} pending`}>
        {seg(d.accepted, "seg-ok", "accepted")}
        {seg(d.pending, "seg-rev", "pending check")}
        {seg(d.checking, "seg-warn", "in acceptance checking")}
      </div>
    </div>
  );
}

function AssemblyChecksMeter(props: { a: ProjectDashboard["assemblies"]; project: string }) {
  const { a, project } = props;
  const segSum = a.checks_passed + a.checks_waived + a.checks_failed;
  const t = Math.max(1, a.checks_total, segSum);
  const seg = (n: number, cls: string, title: string) =>
    n > 0 ? <span className={cls} style={{ width: `${Math.min(100, (n / t) * 100)}%` }} title={`${n} ${title}`} /> : null;
  return (
    <div className="proj-meter">
      <div className="proj-meter-row">
        <span className="proj-meter-k">Assembly checks</span>
        <span className="proj-meter-v num">
          {a.total === 0 ? (
            <span className="faint">No assembly</span>
          ) : a.checks_total > 0 ? (
            <>
              <span><b>{a.checks_passed}/{a.checks_total}</b> pass</span>
              {a.checks_waived > 0 && <span>{a.checks_waived} waived</span>}
              {a.checks_failed > 0 && <span className="warn-text">{a.checks_failed} fail</span>}
              {a.checks_blocking > 0 && a.checks_blocking !== a.checks_failed && (
                <span className="warn-text">{a.checks_blocking} block</span>
              )}
            </>
          ) : (
            <span><b>{a.total}</b> asm · {a.ops} ops</span>
          )}
        </span>
      </div>
      {a.checks_total > 0 && (
        <div className="proj-bar" role="img" aria-label={`Assembly checks: ${a.checks_passed} passed, ${a.checks_waived} waived, ${a.checks_failed} failed${a.checks_blocking > 0 ? ` (${a.checks_blocking} blocking)` : ""} of ${a.checks_total}`}>
          {seg(a.checks_passed, "seg-ok", "passed")}
          {seg(a.checks_waived, "seg-warn", "waived")}
          {seg(a.checks_failed, "seg-err", "failing")}
        </div>
      )}
      {a.items.map((item) => (
        <div key={item.id}>
          {item.checks.length > 0 && (
            <div className="proj-gates" aria-label={`Checks for ${item.root}`}>
              {item.checks.map((c) => (
                <span
                  key={c.id}
                  className={`proj-gate-dot ${c.ok ? "ok" : c.waived ? "waived" : "fail"}`}
                  title={`${item.root} · ${c.id} ${c.name}: ${c.ok ? "PASS" : c.waived ? "WAIVED" : `FAIL (${c.findings})`}`}
                >
                  {c.id.replace("ASM-", "")}
                </span>
              ))}
            </div>
          )}
          <div className="proj-meter-row" style={{ marginTop: 1 }}>
            <a className="num" href={withProjectHash(`#/assemblies/${encodeURIComponent(item.id)}`, project)} title={`Open ${item.root} assembly player`}>
              {item.root} · {item.ops} ops →
            </a>
            {a.open_questions > 0 && item === a.items[0] && <span className="warn-text num">{a.open_questions} q</span>}
          </div>
        </div>
      ))}
    </div>
  );
}

/** Compact single-project telemetry strip shown across Parts, Assemblies, Decisions, Releases and Shop. */
export function ActiveProjectStrip(props: {
  dashboard: ProjectDashboard;
  onClear: () => void;
}) {
  const { dashboard: p, onClear } = props;
  return (
    <section className="proj-strip" aria-label={`Project dashboard: ${p.name}`}>
      <div className="proj-strip-id">
        <ReadinessRing value={p.readiness_pct} />
        <div className="proj-strip-id-text">
          <span className="proj-strip-kicker">Active project</span>
          <span className="proj-strip-name" title={p.name}>{p.name}</span>
          <span className="faint num" style={{ fontSize: 11 }}>
            {p.parts.decisions} open decision{p.parts.decisions === 1 ? "" : "s"}
            {p.shop.work_centers.length > 0 ? ` · ${p.shop.work_centers.length} WC` : ""}
          </span>
        </div>
      </div>
      <div className="proj-strip-cell"><PartsBar p={p.parts} /></div>
      <div className="proj-strip-cell"><DrawingsBar d={p.drawings} /></div>
      <div className="proj-strip-cell"><AssemblyChecksMeter a={p.assemblies} project={p.name} /></div>
      <div className="proj-strip-actions">
        {!MOCK && (
          <a className="btn small" href={`${BASE}/projects/${encodeURIComponent(p.name)}/package.zip`}
            onClick={(e) => void downloadTdpZip(e, p.name)}
            download title={`Download Technical Data Package ZIP for ${p.name}`}>
            TDP ZIP
          </a>
        )}
        <button type="button" className="btn small ghost" onClick={onClear} title="Return to All projects">
          All projects
        </button>
      </div>
    </section>
  );
}

/** Multi-project dashboard grid shown when All projects is active. */
export function ProjectsDashboardGrid(props: {
  overview: ProjectsOverview;
  onSelect: (project: string) => void;
}) {
  const { overview, onSelect } = props;
  const [collapsed, setCollapsed] = useState(false);
  const [sort, setSort] = useState<ProjectSort>("name");
  const [q, setQ] = useState("");

  const cards = useMemo(() => sortProjects(filterProjects(overview.projects, q), sort), [overview.projects, q, sort]);
  if (overview.projects.length === 0) return null;

  return (
    <section className="proj-dash-sec" aria-label="Per-project dashboards">
      <div className="proj-dash-head">
        <h2>
          Project dashboards
          <span className="chip neutral num">{overview.projects.length}</span>
        </h2>
        {!collapsed && (overview.projects.length > 1 || q !== "") && (
          <>
            <div className="searchbox" style={{ width: 220, height: 26 }}>
              <svg width="12" height="12" viewBox="0 0 16 16" aria-hidden="true"><circle cx="7" cy="7" r="4.5" stroke="currentColor" strokeWidth="1.5" fill="none" /><path d="M10.5 10.5L14 14" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>
              <input value={q} placeholder="Filter projects…" aria-label="Filter project dashboards" onChange={(e) => setQ(e.target.value)} />
            </div>
            <select className="select" style={{ height: 26, fontSize: 12 }} value={sort} aria-label="Sort project dashboards" onChange={(e) => setSort(e.target.value as ProjectSort)}>
              <option value="name">Sort: Project name</option>
              <option value="parts">Sort: Most parts</option>
              <option value="updated">Sort: Recently updated</option>
              <option value="readiness">Sort: Readiness</option>
              <option value="decisions">Sort: Open decisions</option>
            </select>
          </>
        )}
        <span className="spacer" />
        <button type="button" className="btn small ghost" aria-expanded={!collapsed} onClick={() => setCollapsed((c) => !c)}>
          {collapsed ? "Show dashboards" : "Hide dashboards"}
        </button>
      </div>

      {!collapsed && (
        cards.length === 0 ? (
          <div className="dc-empty muted">
            No projects match “{q.trim()}”.{" "}
            <button type="button" className="linkbtn" onClick={() => setQ("")}>Clear filter</button>
          </div>
        ) : (
          <div className="proj-dash-grid">
            {cards.map((p) => (
              <article key={p.name} className="proj-card" data-project={p.name}>
                <div className="proj-card-head">
                  <ReadinessRing value={p.readiness_pct} />
                  <button type="button" className="proj-card-title-btn" onClick={() => onSelect(p.name)}>
                    <span className="proj-card-name">{p.name}</span>
                    <span className="proj-card-sub num">
                      <span>{p.parts.decisions} open decision{p.parts.decisions === 1 ? "" : "s"}</span>
                      {p.updated_at && <span>· {fmtAgo(p.updated_at)}</span>}
                    </span>
                  </button>
                </div>
                <div className="proj-meters">
                  <PartsBar p={p.parts} />
                  <DrawingsBar d={p.drawings} />
                  <AssemblyChecksMeter a={p.assemblies} project={p.name} />
                </div>
                <div className="proj-card-foot">
                  <button type="button" className="btn small" onClick={() => onSelect(p.name)}>Filter project</button>
                  <a className="btn small ghost" href={withProjectHash("#/assemblies", p.name)}>Assemblies ({p.assemblies.total})</a>
                  <a className="btn small ghost" href={withProjectHash("#/decisions", p.name)}>Decisions ({p.parts.decisions})</a>
                  <span className="spacer" />
                  {!MOCK && (
                    <a className="btn small ghost" href={`${BASE}/projects/${encodeURIComponent(p.name)}/package.zip`}
                      onClick={(e) => void downloadTdpZip(e, p.name)}
                      download title={`Download TDP ZIP for ${p.name}`}>
                      TDP
                    </a>
                  )}
                </div>
              </article>
            ))}
          </div>
        )
      )}
    </section>
  );
}
