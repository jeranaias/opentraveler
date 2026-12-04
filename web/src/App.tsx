import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { DECISIONS_EVENT, MOCK, api, setUser } from "./api";
import type { HealthInfo, Me } from "./types";
import { PartsList } from "./screens/PartsList";
import { ProjectSwitcher } from "./components/ProjectSwitcher";
import { readProjectFromUrl, setProjectInHash, withProjectHash, type ProjectsOverview } from "./projects";
import { nameProblem, setActing } from "./names";
import { useStoreVersion } from "./live";
import { loadAssemblies, loadAssembly, loadCompare, loadDecisions, loadReleases, loadReview, loadSettings, loadShop } from "./routes";

// every page but the parts list loads on demand (three.js comes with the part page)
const DraftReview = lazy(() => loadReview().then((m) => ({ default: m.DraftReview })));
const ShopPage = lazy(() => loadShop().then((m) => ({ default: m.ShopPage })));
const ReleasesPage = lazy(() => loadReleases().then((m) => ({ default: m.ReleasesPage })));
const SettingsPage = lazy(() => loadSettings().then((m) => ({ default: m.SettingsPage })));
const DecisionsPage = lazy(() => loadDecisions().then((m) => ({ default: m.DecisionsPage })));
const ComparePage = lazy(() => loadCompare().then((m) => ({ default: m.ComparePage })));
const AssembliesList = lazy(() => loadAssemblies().then((m) => ({ default: m.AssembliesList })));
const AssemblyPage = lazy(() => loadAssembly().then((m) => ({ default: m.AssemblyPage })));

function PageLoading() {
  return <div className="page route-loading" aria-busy="true" aria-label="Loading"><div className="sk-line" style={{ width: "32%" }} /><div className="sk-line" style={{ width: "58%" }} /></div>;
}

function useHash(): string {
  const [h, setH] = useState(location.hash);
  useEffect(() => {
    const on = () => setH(location.hash);
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return h;
}

const REVIEWER_KEY = "mfgr.reviewer";

function loadReviewer(): string {
  try { return localStorage.getItem(REVIEWER_KEY) || "engineer"; } catch { return "engineer"; }
}

type Theme = "system" | "light" | "dark";
const THEME_KEY = "mfgr.theme";
function loadTheme(): Theme {
  try {
    const q = new URLSearchParams(location.search).get("theme");
    if (q === "light" || q === "dark") return q;
    const t = localStorage.getItem(THEME_KEY);
    return t === "light" || t === "dark" ? t : "system";
  } catch { return "system"; }
}
function applyTheme(t: Theme) {
  if (t === "system") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = t;
  window.dispatchEvent(new Event("themechange"));
}

// set before first paint so there is no light flash in dark mode
if (typeof document !== "undefined") {
  const t = loadTheme();
  if (t !== "system") document.documentElement.dataset.theme = t;
}

export function App(props: { initialHealth?: HealthInfo | null; initialMe?: Me | null; initialProjects?: ProjectsOverview | null; initialHash?: string } = {}) {
  const [theme, setTheme] = useState<Theme>(loadTheme);
  useEffect(() => { applyTheme(theme); try { localStorage.setItem(THEME_KEY, theme); } catch { /* storage unavailable */ } }, [theme]);
  useEffect(() => {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const on = () => window.dispatchEvent(new Event("themechange"));
    const onMsg = (e: MessageEvent) => {
      if (e.origin !== location.origin) return;
      if (e.data?.type === "ot-theme" && (e.data.theme === "light" || e.data.theme === "dark")) setTheme(e.data.theme);
    };
    mq.addEventListener("change", on);
    window.addEventListener("message", onMsg);
    return () => { mq.removeEventListener("change", on); window.removeEventListener("message", onMsg); };
  }, []);
  const liveHash = typeof location !== "undefined" ? useHash() : "#/";
  const hash = props.initialHash ?? liveHash;
  const search = typeof location !== "undefined" ? location.search : "";
  const project = readProjectFromUrl(hash, search);
  const onProjectChange = useCallback((next: string) => {
    if (typeof location === "undefined") return;
    location.hash = setProjectInHash(location.hash || "#/", next);
  }, []);
  const m = /^#\/drafts\/([^/?]+)/.exec(hash);
  const draftId = m ? decodeURIComponent(m[1]) : null;
  const am = /^#\/assemblies\/([^/?]+)/.exec(hash);
  const asmId = am ? decodeURIComponent(am[1]) : null;
  const page = draftId ? "draft" : asmId ? "assembly" : /^#\/assemblies/.test(hash) ? "assemblies" : /^#\/releases/.test(hash) ? "releases" : /^#\/settings/.test(hash) ? "settings"
    : /^#\/decisions/.test(hash) ? "decisions"
    : /^#\/compare/.test(hash) ? "compare"
    : /^#\/shop(\/|\?|$)/.test(hash) ? "shop" : "parts";
  const [reviewer, setReviewer] = useState(loadReviewer);
  setUser(reviewer); // sent as X-User and `user` on every API call
  // who the API sees: behind the sign-in proxy the name and roles come from the proxy
  const [me, setMe] = useState<Me | null>(props.initialMe ?? null);
  const [health, setHealth] = useState<HealthInfo | null>(props.initialHealth ?? null);
  useEffect(() => {
    if (props.initialMe !== undefined && props.initialHealth !== undefined) return;
    let off = false;
    (async () => {
      const a = await api();
      const [meRes, healthRes] = await Promise.all([
        props.initialMe !== undefined ? Promise.resolve(props.initialMe) : a.me().catch(() => null),
        props.initialHealth !== undefined ? Promise.resolve(props.initialHealth) : a.health().catch(() => null),
      ]);
      if (!off) {
        if (meRes) setMe(meRes);
        if (healthRes) setHealth(healthRes);
      }
    })();
    return () => { off = true; };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const authMode = health?.auth_mode ?? me?.mode ?? "local";
  const local = authMode === "local";
  const erpLabel = health?.erp_label || "ERP";
  setActing(local, reviewer);
  const badName = local ? nameProblem(reviewer) : null;
  // header count & projects overview: scoped to active project, refreshed on navigation, edits, and version changes
  const [openCount, setOpenCount] = useState<number | null>(null);
  const [projectsOverview, setProjectsOverview] = useState<ProjectsOverview | null>(props.initialProjects ?? null);
  const version = useStoreVersion();
  useEffect(() => {
    if (props.initialProjects !== undefined) return;
    let off = false;
    const ctl = new AbortController();
    const run = async () => {
      try {
        const a = await api();
        const [s, ov] = await Promise.all([
          a.summary(project || undefined, ctl.signal).catch(() => null),
          a.projects({ signal: ctl.signal }).catch(() => null),
        ]);
        if (!off) {
          if (s) setOpenCount(s.decisions);
          if (ov) setProjectsOverview(ov);
        }
      } catch { /* older API without summary/projects */ }
    };
    void run();
    window.addEventListener(DECISIONS_EVENT, run);
    return () => { off = true; ctl.abort(); window.removeEventListener(DECISIONS_EVENT, run); };
  }, [page, draftId, version, project, props.initialProjects]);
  const [armReset, setArmReset] = useState(false);
  const [toast, setToast] = useState<{ msg: string; err: boolean } | null>(null);
  const timer = useRef<number | undefined>(undefined);

  const show = useCallback((msg: string, err = false) => {
    setToast({ msg, err });
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setToast(null), err ? 6000 : 2500);
  }, []);

  const saveReviewer = (v: string) => {
    setReviewer(v);
    try { localStorage.setItem(REVIEWER_KEY, v); } catch { /* storage unavailable */ }
  };

  return (
    <div className="app">
      <div className="appbar">
        <a href={withProjectHash("#/", project)} className="brand" title="Parts">
          <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">
            <rect x="1.5" y="1.5" width="15" height="15" rx="3.5" fill="none" stroke="currentColor" strokeWidth="1.3" opacity="0.5" />
            <path d="M4.5 12.5h3l3-7h3" fill="none" stroke="var(--brand-accent)" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
            <circle cx="4.5" cy="12.5" r="1.4" fill="var(--brand-accent)" /><circle cx="13.5" cy="5.5" r="1.4" fill="var(--brand-accent)" />
          </svg>
          OpenTraveler
        </a>
        <ProjectSwitcher project={project} overview={projectsOverview} onChange={onProjectChange} />
        <nav className="appnav" aria-label="Sections">
          <a href={withProjectHash("#/", project)} className={page === "parts" || page === "draft" ? "cur" : ""}>Parts</a>
          <a href={withProjectHash("#/assemblies", project)} className={page === "assemblies" || page === "assembly" ? "cur" : ""}>Assemblies</a>
          <a href={withProjectHash("#/decisions", project)} className={page === "decisions" ? "cur" : ""} title={project ? `Open decisions in ${project}` : "Open decisions on every open part"}>
            <span>Decisions</span>{openCount ? <span className="nav-count num">{openCount}</span> : null}
          </a>
          <a href={withProjectHash("#/compare", project)} className={page === "compare" ? "cur" : ""}>Compare</a>
          <a href={withProjectHash("#/releases", project)} className={page === "releases" ? "cur" : ""}>Releases</a>
          <a href={withProjectHash("#/shop", project)} className={page === "shop" ? "cur" : ""}>Shop</a>
          <a href={withProjectHash("#/settings", project)} className={page === "settings" ? "cur" : ""}>Settings</a>
        </nav>
        {draftId && <nav className="crumbs" aria-label="Part"><span className="cur num">{draftId}</span></nav>}
        {asmId && <nav className="crumbs" aria-label="Assembly"><span className="cur num">{asmId}</span></nav>}
        <div className="spacer" />
        {MOCK && <span className="mode" title="Sample data, no backend">Sample data</span>}
        {MOCK && (
          <button className={`reset-sample${armReset ? " armed" : ""}`}
            title="Discard every confirmation, approval, release and shop change made in this tab, and start again from the sample parts"
            onClick={() => {
              // two clicks: the first arms it for a few seconds, the second resets
              if (!armReset) { setArmReset(true); window.setTimeout(() => setArmReset(false), 4000); return; }
              try { for (const k of Object.keys(sessionStorage)) if (k.startsWith("mfgr.")) sessionStorage.removeItem(k); } catch { /* storage blocked */ }
              location.hash = "#/";
              location.reload();
            }}>
            <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M2.2 6a3.8 3.8 0 1 0 1.2-2.8M2.2 1.8v2.4h2.4" fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" strokeLinejoin="round" /></svg>
            {armReset ? "Click again to discard changes" : "Reset sample data"}
          </button>
        )}
        <button className="theme-toggle" title={`Theme: ${theme} (click for ${theme === "system" ? "light" : theme === "light" ? "dark" : "system"})`}
          aria-label={`Theme: ${theme}`}
          onClick={() => setTheme((t) => (t === "system" ? "light" : t === "light" ? "dark" : "system"))}>
          {theme === "light" ? (
            <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><circle cx="7" cy="7" r="2.8" fill="currentColor" /><path d="M7 .8v1.6M7 11.6v1.6M.8 7h1.6M11.6 7h1.6M2.6 2.6l1.1 1.1M10.3 10.3l1.1 1.1M2.6 11.4l1.1-1.1M10.3 3.7l1.1-1.1" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" /></svg>
          ) : theme === "dark" ? (
            <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><path d="M11.8 8.6A5.2 5.2 0 0 1 5.4 2.2a5.2 5.2 0 1 0 6.4 6.4z" fill="currentColor" /></svg>
          ) : (
            <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><circle cx="7" cy="7" r="5.4" fill="none" stroke="currentColor" strokeWidth="1.2" /><path d="M7 1.6a5.4 5.4 0 0 1 0 10.8z" fill="currentColor" /></svg>
          )}
          <span className="theme-l">{theme === "system" ? "Auto" : theme === "light" ? "Light" : "Dark"}</span>
        </button>
        {local ? (
          <label className={`who${badName ? " bad" : ""}`} title={badName ? `Approval is refused: ${badName}` : me?.label ?? "Local mode: no sign-in. Every action is recorded under the name you type."}>
            <span className="mode">Local mode</span>
            <span className="who-l">Name</span>
            <input value={reviewer} aria-invalid={!!badName} onChange={(e) => saveReviewer(e.target.value)}
              onBlur={(e) => { if (!e.target.value.trim()) saveReviewer("engineer"); }}
              onKeyDown={(e) => { e.stopPropagation(); if (e.key === "Enter" || e.key === "Escape") (e.target as HTMLInputElement).blur(); }} />
          </label>
        ) : (
          <span className="who signed" title={`Signed in through the proxy. Roles: ${me?.roles.join(", ") || "none"}`}>
            <b>{me?.user}</b>
            {me?.roles.map((r) => <span key={r} className="role">{r}</span>)}
          </span>
        )}
      </div>
      {authMode === "local" && (
        <div className="auth-banner" role="status">
          <b>LOCAL AUTH — NOT FOR PRODUCTION RELEASE</b>
          <span className="auth-banner-note">Actions are recorded under the typed reviewer name without authenticated sign-in.</span>
        </div>
      )}
      <div className="main">
        <Suspense fallback={<PageLoading />}>
        {draftId
          ? <DraftReview key={draftId} id={draftId} reviewer={local ? reviewer.trim() || "engineer" : me?.user ?? ""} me={me} erpLabel={erpLabel} toast={show} />
          : asmId ? <AssemblyPage key={asmId} id={asmId} me={me} erpLabel={erpLabel} toast={show} />
          : page === "assemblies" ? <AssembliesList toast={show} project={project} projectsOverview={projectsOverview} onProjectChange={onProjectChange} />
          : page === "shop" ? <ShopPage hash={hash} erpLabel={erpLabel} toast={show} project={project} projectsOverview={projectsOverview} onProjectChange={onProjectChange} />
            : page === "decisions" ? <DecisionsPage toast={show} project={project} projectsOverview={projectsOverview} onProjectChange={onProjectChange} />
            : page === "compare" ? <ComparePage />
            : page === "releases" ? <ReleasesPage erpLabel={erpLabel} project={project} projectsOverview={projectsOverview} onProjectChange={onProjectChange} />
              : page === "settings" ? <SettingsPage tab={/^#\/settings\/people/.test(hash) ? "people" : "connections"} erpLabel={erpLabel} />
                : <PartsList erpLabel={erpLabel} toast={show} project={project} projectsOverview={projectsOverview} onProjectChange={onProjectChange} />}
        </Suspense>
      </div>
      {toast && <div className={`toast${toast.err ? " err" : ""}`} role="status">{toast.msg}</div>}
    </div>
  );
}
