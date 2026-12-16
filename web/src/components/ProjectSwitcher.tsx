// Global Project Switcher in the OpenTraveler AppBar.
// Shows active project (or "All projects"), live counts per project, inline filter and sort,
// keyboard navigation (ArrowDown/ArrowUp/Enter/Escape), and updates URL-persisted ?project=.

import { useEffect, useMemo, useRef, useState } from "react";
import { filterProjects, sortProjects, type ProjectSort, type ProjectsOverview } from "../projects";
import "./projects.css";

const SORTS: { id: ProjectSort; label: string }[] = [
  { id: "name", label: "Name" },
  { id: "parts", label: "Parts" },
  { id: "updated", label: "Updated" },
  { id: "readiness", label: "Ready" },
];

export function ProjectSwitcher(props: {
  project: string;
  overview: ProjectsOverview | null;
  onChange: (project: string) => void;
}) {
  const { project, overview, onChange } = props;
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const [sort, setSort] = useState<ProjectSort>("name");
  const [hi, setHi] = useState(0);
  const wrapRef = useRef<HTMLDivElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const projects = overview?.projects ?? [];
  const totals = overview?.totals ?? null;

  const filtered = useMemo(() => sortProjects(filterProjects(projects, q), sort), [projects, q, sort]);
  // Options list: index 0 = All projects (""), followed by filtered projects
  const options = useMemo(() => ["", ...filtered.map((p) => p.name)], [filtered]);

  useEffect(() => {
    if (!open) return;
    const t = window.setTimeout(() => (inputRef.current ?? menuRef.current)?.focus(), 20);
    const onDoc = (e: PointerEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") { e.preventDefault(); setOpen(false); }
    };
    document.addEventListener("pointerdown", onDoc);
    window.addEventListener("keydown", onKey);
    return () => { window.clearTimeout(t); document.removeEventListener("pointerdown", onDoc); window.removeEventListener("keydown", onKey); };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const idx = options.indexOf(project);
    setHi(idx >= 0 ? idx : -1);
  }, [open, options, project]);

  const activeItem = project ? projects.find((p) => p.name === project) ?? null : null;
  const unknownScope = !!project && !activeItem && projects.length > 0;
  const triggerCount = activeItem
    ? activeItem.parts.total
    : !project && totals
      ? totals.parts.total
      : null;

  const pick = (name: string) => {
    onChange(name);
    setOpen(false);
    setQ("");
  };

  const optId = (idx: number) => `proj-switch-opt-${idx}`;

  return (
    <div className="proj-switch" ref={wrapRef}>
      <button
        type="button"
        className={`proj-trigger${project ? " scoped" : ""}${unknownScope ? " warn" : ""}`}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={`Project scope: ${project || "All projects"}${unknownScope ? " (unknown project)" : ""}`}
        title={unknownScope ? `Unknown project "${project}" — not in loaded projects` : project ? `Scoped to project ${project}. Click to switch projects.` : "Showing all projects. Click to filter by project."}
        onClick={() => setOpen((o) => !o)}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown" && !open) { e.preventDefault(); setOpen(true); }
        }}
      >
        <svg width="13" height="13" viewBox="0 0 16 16" aria-hidden="true">
          <path d="M2 4.5A1.5 1.5 0 0 1 3.5 3h3l1.4 1.5h4.6A1.5 1.5 0 0 1 14 6v5.5a1.5 1.5 0 0 1-1.5 1.5h-9A1.5 1.5 0 0 1 2 11.5v-7Z" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" />
        </svg>
        <span className="proj-trigger-name">{project || "All projects"}</span>
        {triggerCount != null ? <span className="proj-trigger-cnt num">{triggerCount}</span> : unknownScope ? <span className="proj-trigger-cnt" title="Unknown project">—</span> : null}
        <svg className="caret" width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
          <path d="M2.2 3.6L5 6.4l2.8-2.8" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </button>

      {open && (
        <div
          ref={menuRef}
          tabIndex={-1}
          className="proj-menu"
          role="dialog"
          aria-label="Switch project"
          onKeyDown={(e) => {
            if (options.length === 0) return;
            if (e.key === "ArrowDown") {
              e.preventDefault();
              setHi((i) => (i < 0 ? 0 : (i + 1) % options.length));
            } else if (e.key === "ArrowUp") {
              e.preventDefault();
              setHi((i) => (i <= 0 ? options.length - 1 : i - 1));
            } else if (e.key === "Enter" && !(e.target as HTMLElement)?.closest("button")) {
              if (hi >= 0 && hi < options.length) {
                e.preventDefault();
                pick(options[hi]);
              }
            }
          }}
        >
          {projects.length > 1 && (
            <div className="proj-menu-top">
              <div className="proj-menu-search">
                <svg width="12" height="12" viewBox="0 0 16 16" aria-hidden="true"><circle cx="7" cy="7" r="4.5" stroke="currentColor" strokeWidth="1.5" fill="none" /><path d="M10.5 10.5L14 14" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>
                <input
                  ref={inputRef}
                  value={q}
                  placeholder="Filter projects…"
                  aria-label="Filter projects"
                  onChange={(e) => setQ(e.target.value)}
                />
              </div>
              <div className="proj-menu-sort" role="group" aria-label="Sort projects">
                <span>Sort:</span>
                {SORTS.map((s) => (
                  <button key={s.id} type="button" className={sort === s.id ? "on" : ""} onClick={() => setSort(s.id)}>{s.label}</button>
                ))}
              </div>
            </div>
          )}

          <div className="proj-menu-list" role="listbox" aria-label="Projects"
            aria-activedescendant={hi >= 0 && hi < options.length ? optId(hi) : undefined}>
            <button
              id={optId(0)}
              type="button"
              role="option"
              aria-selected={project === ""}
              className={`proj-opt${project === "" ? " on" : ""}${hi === 0 ? " hi" : ""}`}
              onMouseEnter={() => setHi(0)}
              onClick={() => pick("")}
            >
              <span className="proj-opt-main">
                <span className="proj-opt-title">All projects</span>
                {totals && (
                  <span className="proj-opt-meta num">
                    <span>{projects.length} project{projects.length === 1 ? "" : "s"}</span>
                    <span>{totals.assemblies.total} asm</span>
                    <span>{totals.drawings.accepted}/{totals.drawings.total} dwg</span>
                  </span>
                )}
              </span>
              <span className="proj-opt-right">
                {totals && <span className="proj-opt-pill num">{totals.parts.total}</span>}
              </span>
            </button>

            {filtered.length > 0 && <div className="proj-menu-sep" />}

            {filtered.map((p, idx) => {
              const optIdx = idx + 1;
              const selected = project === p.name;
              return (
                <button
                  id={optId(optIdx)}
                  key={p.name}
                  type="button"
                  role="option"
                  aria-selected={selected}
                  className={`proj-opt${selected ? " on" : ""}${hi === optIdx ? " hi" : ""}`}
                  onMouseEnter={() => setHi(optIdx)}
                  onClick={() => pick(p.name)}
                >
                  <span className="proj-opt-main">
                    <span className="proj-opt-title">{p.name}</span>
                    <span className="proj-opt-meta num">
                      <span>{p.drawings.accepted}/{p.drawings.total} dwg</span>
                      <span>{p.assemblies.total} asm</span>
                      {p.assemblies.checks_total > 0 && (
                        <span>{p.assemblies.checks_passed}/{p.assemblies.checks_total} chk</span>
                      )}
                      {p.parts.decisions > 0 && <span>{p.parts.decisions} dec</span>}
                    </span>
                  </span>
                  <span className="proj-opt-right">
                    <span className="proj-opt-pill num" title={`${p.parts.total} parts`}>{p.parts.total}</span>
                  </span>
                </button>
              );
            })}

            {projects.length === 0 && <div className="proj-menu-empty">No named projects yet.</div>}
            {projects.length > 0 && filtered.length === 0 && <div className="proj-menu-empty">No projects match “{q.trim()}”.</div>}
          </div>
        </div>
      )}
    </div>
  );
}
