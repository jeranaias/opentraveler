import { useEffect, useRef, useState } from "react";

/** True when the dark theme is showing (explicit choice or the OS setting). */
export function isDark(): boolean {
  if (typeof document === "undefined" || typeof window === "undefined") return false;
  const t = document.documentElement.dataset.theme;
  if (t === "dark") return true;
  if (t === "light") return false;
  return window.matchMedia("(prefers-color-scheme: dark)").matches;
}

export function useDark(): boolean {
  const [d, setD] = useState(isDark);
  useEffect(() => {
    const on = () => setD(isDark());
    window.addEventListener("themechange", on);
    return () => window.removeEventListener("themechange", on);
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
  const [shown, setShown] = useState(reducedMotion() ? value : from);
  const played = useRef(false);
  useEffect(() => {
    if (played.current || reducedMotion() || value === from) { setShown(value); return; }
    played.current = true;
    let raf = 0;
    const a = from, t0 = performance.now();
    const tick = (t: number) => {
      const k = Math.min(1, (t - t0) / ms);
      const e = 1 - Math.pow(1 - k, 3);
      setShown(k < 1 ? a + (value - a) * e : value);
      if (k < 1) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => { cancelAnimationFrame(raf); setShown(value); };
  }, [value]); // eslint-disable-line react-hooks/exhaustive-deps
  return shown;
}

export function cssVar(name: string, fallback: string): string {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fallback;
}
