import { useEffect, useRef, useState } from "react";

/** True when the dark theme is showing (explicit choice or the OS setting). */
export function isDark(): boolean {
  if (typeof document === "undefined" || typeof window === "undefined") return false;
  const t = document.documentElement.dataset.theme;
  if (t === "dark") return true;
  if (t === "light") return false;
  if (typeof window.matchMedia !== "function") return false;
  return window.matchMedia("(prefers-color-scheme: dark)").matches;
}

/** Persist an explicit theme choice (or follow system) and notify active theme listeners. */
export function setTheme(mode: "light" | "dark" | null): void {
  if (typeof document === "undefined") return;
  if (mode) document.documentElement.dataset.theme = mode;
  else delete document.documentElement.dataset.theme;
  if (typeof window !== "undefined") window.dispatchEvent(new Event("themechange"));
}

export function useDark(): boolean {
  const [d, setD] = useState(isDark);
  useEffect(() => {
    const on = () => setD(isDark());
    window.addEventListener("themechange", on);
    const mq = typeof window.matchMedia === "function" ? window.matchMedia("(prefers-color-scheme: dark)") : null;
    mq?.addEventListener?.("change", on);
    const mo = typeof MutationObserver !== "undefined"
      ? new MutationObserver(() => on())
      : null;
    if (mo && typeof document !== "undefined") {
      mo.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    }
    return () => {
      window.removeEventListener("themechange", on);
      mq?.removeEventListener?.("change", on);
      mo?.disconnect();
    };
  }, []);
  return d;
}

export function reducedMotion(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return true;
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

/** Animated number: eases from `from` to the first real `value` once; later changes (a refetch,
 * a poll) show at once, so a background refresh never animates. */
export function useCountUp(value: number, ms = 700, from = 0): number {
  const fromRef = useRef(from);
  const msRef = useRef(ms);
  fromRef.current = from;
  msRef.current = ms;
  const [shown, setShown] = useState(Number.isFinite(from) ? from : 0);
  const played = useRef(false);
  useEffect(() => {
    const start = Number.isFinite(fromRef.current) ? fromRef.current : 0;
    const dur = msRef.current;
    if (!Number.isFinite(value) || !(dur > 0)) {
      setShown(Number.isFinite(value) ? value : start);
      return;
    }
    if (played.current || reducedMotion() || value === start) { setShown(value); return; }
    played.current = true;
    let raf = 0;
    let cancelled = false;
    const t0 = performance.now();
    const tick = (t: number) => {
      if (cancelled) return;
      const k = Math.max(0, Math.min(1, (t - t0) / dur));
      const e = 1 - Math.pow(1 - k, 3);
      setShown(k < 1 ? start + (value - start) * e : value);
      if (k < 1) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => {
      cancelled = true;
      cancelAnimationFrame(raf);
    };
  }, [value]);
  return shown;
}

export function cssVar(name: string, fallback: string): string {
  if (typeof document === "undefined" || typeof getComputedStyle !== "function") return fallback;
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fallback;
}
