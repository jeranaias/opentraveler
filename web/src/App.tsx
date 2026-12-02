import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { DECISIONS_EVENT, MOCK, api, setUser } from "./api";
import type { Me } from "./types";
import { PartsList } from "./screens/PartsList";
import { nameProblem, setActing } from "./names";
import { useStoreVersion } from "./live";
import { loadAssemblies, loadAssembly, loadDecisions, loadReleases, loadReview, loadSettings, loadShop } from "./routes";

// every page but the parts list loads on demand (three.js comes with the part page)
const DraftReview = lazy(() => loadReview().then((m) => ({ default: m.DraftReview })));
const ShopPage = lazy(() => loadShop().then((m) => ({ default: m.ShopPage })));
const ReleasesPage = lazy(() => loadReleases().then((m) => ({ default: m.ReleasesPage })));
const SettingsPage = lazy(() => loadSettings().then((m) => ({ default: m.SettingsPage })));
const DecisionsPage = lazy(() => loadDecisions().then((m) => ({ default: m.DecisionsPage })));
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
  try { const t = localStorage.getItem(THEME_KEY); return t === "light" || t === "dark" ? t : "system"; } catch { return "system"; }
}
function applyTheme(t: Theme) {
  if (t === "system") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = t;
  window.dispatchEvent(new Event("themechange"));
}

// set before first paint so there is no light flash in dark mode
{ const t = loadTheme(); if (t !== "system") document.documentElement.dataset.theme = t; }

export function App() {
  const [theme, setTheme] = useState<Theme>(loadTheme);
  useEffect(() => { applyTheme(theme); try { localStorage.setItem(THEME_KEY, theme); } catch { /* storage unavailable */ } }, [theme]);
  useEffect(() => {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const on = () => window.dispatchEvent(new Event("themechange"));
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, []);
  const hash = useHash();
  const m = /^#\/drafts\/([^/?]+)/.exec(hash);
  const draftId = m ? decodeURIComponent(m[1]) : null;
  const am = /^#\/assemblies\/([^/?]+)/.exec(hash);
  const asmId = am ? decodeURIComponent(am[1]) : null;
  const page = draftId ? "draft" : asmId ? "assembly" : /^#\/assemblies/.test(hash) ? "assemblies" : /^#\/releases/.test(hash) ? "releases" : /^#\/settings/.test(hash) ? "settings"
    : /^#\/decisions/.test(hash) ? "decisions"
    : /^#\/shop(\/|\?|$)/.test(hash) ? "shop" : "parts";
  const [reviewer, setReviewer] = useState(loadReviewer);
  setUser(reviewer); // sent as X-User and `user` on every API call
  // who the API sees: behind the sign-in proxy the name and roles come from the proxy
  const [me, setMe] = useState<Me | null>(null);
  useEffect(() => {
    let off = false;
    (async () => { try { const m = await (await api()).me(); if (!off) setMe(m); } catch { /* older API without /me */ } })();
    return () => { off = true; };
  }, []);
  const local = !me || me.mode === "local";
  setActing(local, reviewer);
  const badName = local ? nameProblem(reviewer) : null;
  // header count: open decisions on every open part (GET /drafts/summary, not the whole list),
  // refreshed on navigation, after changes made here, and when the store version moves
  const [openCount, setOpenCount] = useState<number | null>(null);
  const version = useStoreVersion();
  useEffect(() => {
    let off = false;
    const ctl = new AbortController();
    const run = async () => {
      try {
        const s = await (await api()).summary(undefined, ctl.signal);
        if (!off) setOpenCount(s.decisions);
      } catch { /* older API without the summary: no count */ }
    };
    void run();
    window.addEventListener(DECISIONS_EVENT, run);
    return () => { off = true; ctl.abort(); window.removeEventListener(DECISIONS_EVENT, run); };
  }, [page, draftId, version]);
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
        <a href="#/" className="brand" title="Parts">
          <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">
            <rect x="1.5" y="1.5" width="15" height="15" rx="3.5" fill="none" stroke="currentColor" strokeWidth="1.3" opacity="0.5" />
            <path d="M4.5 12.5h3l3-7h3" fill="none" stroke="var(--brand-accent)" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
            <circle cx="4.5" cy="12.5" r="1.4" fill="var(--brand-accent)" /><circle cx="13.5" cy="5.5" r="1.4" fill="var(--brand-accent)" />
          </svg>
          OpenTraveler
        </a>
        <nav className="appnav" aria-label="Sections">
          <a href="#/" className={page === "parts" || page === "draft" ? "cur" : ""}>Parts</a>
          <a href="#/assemblies" className={page === "assemblies" || page === "assembly" ? "cur" : ""}>Assemblies</a>
          <a href="#/decisions" className={page === "decisions" ? "cur" : ""} title="Open decisions on every open part">
            Decisions{openCount ? <span className="nav-count num">{openCount}</span> : null}
          </a>
          <a href="#/releases" className={page === "releases" ? "cur" : ""}>Releases</a>
          <a href="#/shop" className={page === "shop" ? "cur" : ""}>Shop</a>
          <a href="#/settings" className={page === "settings" ? "cur" : ""}>Settings</a>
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
      <div className="main">
        <Suspense fallback={<PageLoading />}>
        {draftId
          ? <DraftReview key={draftId} id={draftId} reviewer={local ? reviewer.trim() || "engineer" : me?.user ?? ""} me={me} toast={show} />
          : asmId ? <AssemblyPage key={asmId} id={asmId} me={me} toast={show} />
          : page === "assemblies" ? <AssembliesList toast={show} />
          : page === "shop" ? <ShopPage hash={hash} toast={show} />
            : page === "decisions" ? <DecisionsPage toast={show} />
            : page === "releases" ? <ReleasesPage />
              : page === "settings" ? <SettingsPage tab={/^#\/settings\/people/.test(hash) ? "people" : "connections"} />
                : <PartsList toast={show} />}
        </Suspense>
      </div>
      {toast && <div className={`toast${toast.err ? " err" : ""}`} role="status">{toast.msg}</div>}
    </div>
  );
}
