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

let reviewPromise: Promise<void> | null = null;
/** Fetch the part page's code (and three.js) ahead of a click. */
export function preloadReview(): Promise<void> {
  if (reviewPromise) return reviewPromise;
  reviewPromise = loadReview()
    .then(async () => {
      const results = await Promise.allSettled([
        import("./three/glbClient").then((g) => g.warmGlb()),
        import("./components/Viewer").then((v) => v.prewarmStage()),
      ]);
      for (const r of results) {
        if (r.status === "rejected") console.warn("Review prewarm step failed:", r.reason);
      }
    })
    .catch((err) => {
      console.warn("Failed to preload review chunk:", err);
      reviewPromise = null;
    });
  return reviewPromise;
}

/** Run `fn` when the browser is idle (or soon, where requestIdleCallback is missing). */
export function whenIdle(fn: () => void, timeout = 2000): () => void {
  if (typeof window === "undefined") return () => {};
  const w = window as Window & { requestIdleCallback?: (cb: () => void, o?: { timeout: number }) => number; cancelIdleCallback?: (h: number) => void };
  if (w.requestIdleCallback) { const h = w.requestIdleCallback(fn, { timeout }); return () => w.cancelIdleCallback?.(h); }
  const delay = Number.isFinite(timeout) ? Math.min(Math.max(0, timeout), 300) : 300;
  const t = window.setTimeout(fn, delay);
  return () => window.clearTimeout(t);
}
