// Route chunks, loaded on demand (App.tsx wraps them in React.lazy). The parts list preloads the
// part page on hover and when idle, so opening a part does not wait for its code.

export const loadReview = () => import("./screens/DraftReview");
export const loadShop = () => import("./screens/ShopPage");
export const loadReleases = () => import("./screens/ReleasesPage");
export const loadSettings = () => import("./screens/SettingsPage");
export const loadDecisions = () => import("./screens/DecisionsPage");
export const loadCompare = () => import("./screens/ComparePage");
export const loadAssemblies = () => import("./asm/AssembliesList");
export const loadAssembly = () => import("./asm/AssemblyPage");
export const loadUpload = () => import("./screens/UploadDialog");

let reviewPreloaded = false;
/** Fetch the part page's code (and three.js) ahead of a click. */
export function preloadReview() {
  if (reviewPreloaded) return;
  reviewPreloaded = true;
  void loadReview()
    .then(() => Promise.all([import("./three/glbClient"), import("./components/Viewer")]))
    .then(([g, v]) => { g.warmGlb(); v.prewarmStage(); })
    .catch(() => { reviewPreloaded = false; });
}

/** Run `fn` when the browser is idle (or soon, where requestIdleCallback is missing). */
export function whenIdle(fn: () => void, timeout = 2000): () => void {
  const w = window as Window & { requestIdleCallback?: (cb: () => void, o?: { timeout: number }) => number; cancelIdleCallback?: (h: number) => void };
  if (w.requestIdleCallback) { const h = w.requestIdleCallback(fn, { timeout }); return () => w.cancelIdleCallback?.(h); }
  const t = window.setTimeout(fn, 300);
  return () => window.clearTimeout(t);
}
