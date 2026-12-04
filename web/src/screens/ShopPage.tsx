import { useCallback, useEffect, useMemo, useState } from "react";
import { shopApi } from "../shopApi";
import { SECTION_LABEL, type Affected, type PageSection, type SaveResult, type Section, type ShopView } from "../shopTypes";
import { readReturn } from "../components/ShopFixLink";
import { ActiveProjectStrip } from "../components/ProjectDashboard";
import { projectOptionLabel, withProjectHash, type ProjectsOverview, type ShopSort, type ShopUsage } from "../projects";
import { ChangeHistory } from "./shop/ChangeHistory";
import { AffectedBanner, type SectionCtx } from "./shop/SectionEditor";
import { FinishesSection, MaterialsSection, ToolsSection, WorkCentersSection, type Focus } from "./shop/sections";
import { DraftingSection, TimeHistorySection } from "./shop/sections2";
import { ReviewRulesSection } from "./shop/ReviewRules";
import "./shop/shop.css";

const PAGES: PageSection[] = ["work_centers", "materials", "finishes", "tools", "drafting", "time_history", "review_rules", "history"];
// which saved sections live on which page
const PAGE_OF: Record<Section, PageSection> = {
  work_centers: "work_centers", materials: "materials", finishes: "finishes", processes: "finishes", tools: "tools", drafting: "drafting", general: "work_centers",
};

/** `#/shop/<section>?row=&field=&add=<json>` */
export function parseShopHash(hash: string): { page: PageSection; focus: Focus | null } {
  const m = /^#\/shop(?:\/([^/?]+))?(?:\?(.*))?$/.exec(hash);
  let page = (m?.[1] ?? "work_centers") as PageSection;
  if ((page as string) === "processes") page = "finishes";
  if (!PAGES.includes(page)) page = "work_centers";
  const q = new URLSearchParams(m?.[2] ?? "");
  let add: Record<string, unknown> | null = null;
  try { const a = q.get("add"); if (a) add = JSON.parse(a) as Record<string, unknown>; } catch { add = null; }
  const row = q.get("row"), field = q.get("field");
  const focus = add || row ? { add, row, field, key: hash } : null;
  return { page, focus };
}

export function ShopPage(props: {
  hash: string;
  erpLabel?: string;
  toast: (m: string, err?: boolean) => void;
  project?: string;
  projectsOverview?: ProjectsOverview | null;
  onProjectChange?: (project: string) => void;
}) {
  const erpLabel = props.erpLabel || "ERP";
  const { page, focus } = useMemo(() => parseShopHash(props.hash), [props.hash]);
  const [view, setView] = useState<ShopView | null>(null);
  const [usage, setUsage] = useState<ShopUsage | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [dirty, setDirtyMap] = useState<Partial<Record<Section, boolean>>>({});
  const [affected, setAffected] = useState<Affected[]>([]);
  const [ruleCount, setRuleCount] = useState<number | null>(null);
  const [localProject, setLocalProject] = useState("");
  const [onlyUsed, setOnlyUsed] = useState(true);
  const [q, setQ] = useState("");
  const [sort, setSort] = useState<ShopSort>("default");
  const back = useMemo(readReturn, []);
  const { toast } = props;

  const project = props.project !== undefined ? props.project : localProject;
  const setProject = useCallback((next: string) => {
    if (props.onProjectChange) props.onProjectChange(next);
    else setLocalProject(next);
  }, [props.onProjectChange]);

  const load = useCallback(async () => {
    try {
      const api = await shopApi();
      const [v, u] = await Promise.all([api.get(), api.usage(project || undefined).catch(() => null)]);
      setView(v);
      setUsage(u);
      setErr(null);
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
  }, [project]);
  useEffect(() => { void load(); }, [load]);

  const anyDirty = Object.values(dirty).some(Boolean);
  useEffect(() => {
    if (!anyDirty) return;
    const on = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", on);
    return () => window.removeEventListener("beforeunload", on);
  }, [anyDirty]);
  // leaving the Shop page (header link, Back) with unsaved edits asks first
  useEffect(() => {
    if (!anyDirty) return;
    const on = (e: MouseEvent) => {
      const a = (e.target as HTMLElement | null)?.closest?.("a[href]") as HTMLAnchorElement | null;
      const href = a?.getAttribute("href") ?? "";
      if (!a || href.startsWith("#/shop") || !href.startsWith("#")) return;
      if (!window.confirm("The shop has unsaved changes. Leave and lose them?")) { e.preventDefault(); e.stopPropagation(); }
    };
    document.addEventListener("click", on, true);
    return () => document.removeEventListener("click", on, true);
  }, [anyDirty]);

  const setDirty = useCallback((s: Section, d: boolean) => {
    setDirtyMap((m) => (!!m[s] === d ? m : { ...m, [s]: d }));
  }, []);

  const onSaved = useCallback((r: SaveResult, section: Section) => {
    const what = SECTION_LABEL[section as keyof typeof SECTION_LABEL] ?? section;
    if (!r.changed) toast("Nothing changed");
    else toast(`Saved ${what.toLowerCase()}${r.warnings.length ? `; ${r.warnings.length} older problem${r.warnings.length > 1 ? "s" : ""} remain` : ""}`);
    setAffected(r.affected ?? []);
    setRefresh((x) => x + 1);
    void load();
  }, [toast, load]);

  const ctx: SectionCtx | null = useMemo(() => (view ? {
    view, erpLabel, onSaved, toast, reload: () => { void load(); setRefresh((x) => x + 1); }, setDirty,
    filter: { project, onlyUsed, q, sort, usage },
  } : null), [view, erpLabel, onSaved, toast, load, setDirty, project, onlyUsed, q, sort, usage]);

  const activeDash = useMemo(
    () => (project ? props.projectsOverview?.projects.find((p) => p.name === project) ?? null : null),
    [project, props.projectsOverview],
  );
  const projectList = props.projectsOverview?.projects ?? [];
  const filteredAffected = useMemo(
    () => (project ? affected.filter((a) => !a.project || a.project === project) : affected),
    [affected, project],
  );

  const onImported = useCallback((r: SaveResult) => onSaved(r, "work_centers"), [onSaved]);
  const probCount = (p: PageSection) => view?.problems.filter((x) => PAGE_OF[x.section as Section] === p).length ?? 0;
  const pageDirty = (p: PageSection) => (Object.keys(dirty) as Section[]).some((s) => dirty[s] && PAGE_OF[s] === p);
  const count = (p: PageSection) => {
    if (!view) return null;
    if (p === "work_centers") return view.shop.work_centers.length;
    if (p === "materials") return view.shop.materials.length;
    if (p === "finishes") return view.shop.finishes.length;
    if (p === "tools") return (view.shop.tools ?? []).length;
    if (p === "review_rules") return ruleCount;
    return null;
  };

  return (
    <div className="page shop-page">
      <div className="page-head">
        <div className="ph-title">
          <h1>Shop</h1>
          <div className="muted">
            The machines, materials, finishes and drafting rules every draft is planned against.
            {view && <> Saved in <span className="num">{view.file}</span>.</>}
          </div>
        </div>
        {back && (
          <a className="btn small" href={back.href}>
            <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M7.5 2.5L4 6l3.5 3.5" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" /></svg>
            Back to {back.label}
          </a>
        )}
      </div>
      {activeDash && <ActiveProjectStrip dashboard={activeDash} onClear={() => setProject("")} />}

      <div className="shop-proj-bar" role="region" aria-label="Shop project filter and search">
        <div className="searchbox" style={{ width: 280 }}>
          <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><circle cx="7" cy="7" r="4.5" stroke="currentColor" strokeWidth="1.5" fill="none" /><path d="M10.5 10.5L14 14" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>
          <input
            value={q}
            placeholder={project ? `Search shop rows for ${project}…` : "Search work centers, materials, finishes, tools"}
            aria-label="Search shop configuration"
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Escape") setQ(""); }}
          />
        </div>
        {(projectList.length > 0 || (usage?.projects.length ?? 0) > 0) && (
          <select className="select" value={project} onChange={(e) => setProject(e.target.value)} aria-label="Filter shop by project">
            <option value="">All projects</option>
            {projectList.length > 0
              ? projectList.map((p) => <option key={p.name} value={p.name}>{projectOptionLabel(p, "shop")}</option>)
              : (usage?.projects ?? []).map((name) => <option key={name} value={name}>{name}</option>)}
          </select>
        )}
        {project && (
          <div className="seg small" role="group" aria-label="Project row scope">
            <button type="button" className={onlyUsed ? "on" : ""} onClick={() => setOnlyUsed(true)}>Used by {project}</button>
            <button type="button" className={!onlyUsed ? "on" : ""} onClick={() => setOnlyUsed(false)}>All shop rows</button>
          </div>
        )}
        <select className="select" value={sort} onChange={(e) => setSort(e.target.value as ShopSort)} aria-label="Sort shop rows">
          <option value="default">Shop order</option>
          <option value="usage">Most used</option>
          <option value="projects">Project count</option>
          <option value="name">Name / ID (A–Z)</option>
        </select>
        {(project || q.trim() || sort !== "default") && (
          <button type="button" className="btn small ghost" onClick={() => { setProject(""); setQ(""); setSort("default"); setOnlyUsed(true); }}>
            Clear filters
          </button>
        )}
      </div>

      {filteredAffected.length > 0 && <AffectedBanner key={refresh} affected={filteredAffected} onClose={() => setAffected([])} toast={toast} auto={back?.href === "#/decisions"} />}
      <div className="shop-layout">
        <nav className="shop-nav" aria-label="Shop sections">
          {PAGES.map((p) => (
            <a key={p} href={withProjectHash(`#/shop/${p}`, project)} className={p === page ? "on" : ""} aria-current={p === page ? "page" : undefined}>
              <span>{SECTION_LABEL[p]}</span>
              {pageDirty(p) && <span className="dirty-dot" title="Unsaved changes" />}
              {probCount(p) > 0 && <span className="chip warn small" title="Problems in this section">{probCount(p)}</span>}
              {count(p) != null && !probCount(p) && <span className="n">{count(p)}</span>}
            </a>
          ))}
        </nav>
        <div className="shop-body">
          {err && <div className="shop-problems"><div className="dh">Could not load the shop</div><div>{err}</div>
            <button className="btn small" onClick={() => void load()}>Retry</button></div>}
          {!view && !err && <div className="card shop-sk"><div className="sk-line" style={{ width: "30%" }} /><div className="sk-line" style={{ width: "70%" }} /><div className="sk-line" style={{ width: "55%" }} /></div>}
          {ctx && (
            <>
              {/* every section stays mounted so edits survive switching sections */}
              <div hidden={page !== "work_centers"}><WorkCentersSection ctx={ctx} focus={page === "work_centers" ? focus : null} refresh={refresh} onImported={onImported} /></div>
              <div hidden={page !== "materials"}><MaterialsSection ctx={ctx} focus={page === "materials" ? focus : null} refresh={refresh} onImported={(r) => onSaved(r, "materials")} /></div>
              <div hidden={page !== "finishes"}><FinishesSection ctx={ctx} focus={page === "finishes" ? focus : null} refresh={refresh} /></div>
              <div hidden={page !== "tools"}><ToolsSection ctx={ctx} focus={page === "tools" ? focus : null} refresh={refresh} /></div>
              <div hidden={page !== "drafting"}><DraftingSection ctx={ctx} refresh={refresh} /></div>
              {page === "time_history" && <TimeHistorySection refresh={refresh} toast={toast} focusRow={focus?.row} filter={ctx.filter} onImported={(a) => { setAffected(a); setRefresh((x) => x + 1); }} />}
              <div hidden={page !== "review_rules"}><ReviewRulesSection refresh={refresh} toast={toast} onCount={setRuleCount} /></div>
              {page === "history" && (
                <div className="shop-sec">
                  <div className="shop-sec-head"><div><h2>Change history</h2><div className="muted">Every shop change: who, when and what, newest first.</div></div></div>
                  <ChangeHistory refresh={refresh} title="All changes" open />
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
