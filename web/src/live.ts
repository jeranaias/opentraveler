// The progress channel: GET /queue polled every 2 s while uploads draft or releases run, every 15 s otherwise,
// paused while the tab is hidden. Screens subscribe and refetch what they show when the
// store version moves. One poller for the whole app, however many screens listen.

import { useEffect, useState } from "react";
import { api, type QueueState } from "./api";

type Listener = (q: QueueState) => void;

const listeners = new Set<Listener>();
let last: QueueState | null = null;
let lastAt = 0;
let consecutiveErrors = 0;
let lastError: string | null = null;
let timer: number | undefined;
let inflight: AbortController | null = null;

export const BUSY_MS = 2000;
export const IDLE_MS = 15000;
const STALE_MS = 60_000;

const num = (v: unknown): number => (typeof v === "number" && Number.isFinite(v) ? v : 0);

/** Poll interval for a queue state: fast while anything is queued or running, backed off on errors. */
export function pollMs(q: QueueState | null): number {
  if (consecutiveErrors > 0) {
    return Math.min(IDLE_MS * 4, IDLE_MS * Math.pow(2, Math.min(consecutiveErrors - 1, 2)));
  }
  if (!q || !q.queue || typeof q.queue !== "object") return IDLE_MS;
  return num(q.queue.queued) + num(q.queue.running) + num(q.releasing) > 0 ? BUSY_MS : IDLE_MS;
}

export function queueStatus(): { lastAt: number; error: string | null; stale: boolean } {
  return {
    lastAt,
    error: lastError,
    stale: !last || Date.now() - lastAt > STALE_MS,
  };
}

async function tick() {
  timer = undefined;
  if (!listeners.size) return;
  if (typeof document !== "undefined" && document.hidden) return; // resumes on visibilitychange
  inflight?.abort();
  const ctl = new AbortController();
  inflight = ctl;
  let aborted = false;
  try {
    const q = await (await api()).queue(ctl.signal);
    if (ctl.signal.aborted) { aborted = true; return; }
    last = q;
    lastAt = Date.now();
    consecutiveErrors = 0;
    lastError = null;
    for (const l of [...listeners]) {
      try { l(q); } catch { /* isolate per-subscriber failure */ }
    }
  } catch (err) {
    if (ctl.signal.aborted || (err as Error)?.name === "AbortError") {
      aborted = true;
      return;
    }
    consecutiveErrors++;
    lastError = err instanceof Error ? err.message : String(err);
    if (consecutiveErrors >= 3) last = null;
  } finally {
    if (inflight === ctl) inflight = null;
  }
  if (!aborted && !ctl.signal.aborted) schedule();
}

function schedule(ms = pollMs(last)) {
  if (typeof window === "undefined") return;
  window.clearTimeout(timer);
  if (listeners.size) timer = window.setTimeout(() => void tick(), ms);
}

const onVisibility = () => {
  if (typeof document !== "undefined" && !document.hidden && listeners.size) schedule(0);
};
if (typeof document !== "undefined") {
  document.addEventListener("visibilitychange", onVisibility);
}

/** Uninstall the module-level visibilitychange listener (HMR / test cleanup). */
export function stopQueuePoller() {
  if (typeof document !== "undefined") document.removeEventListener("visibilitychange", onVisibility);
  if (typeof window !== "undefined") window.clearTimeout(timer);
  timer = undefined;
  inflight?.abort();
  inflight = null;
}

/** Ask for a poll now (after an upload, say). */
export function pokeQueue() { schedule(0); }

export function subscribeQueue(l: Listener): () => void {
  listeners.add(l);
  if (last && Date.now() - lastAt <= STALE_MS) {
    try { l(last); } catch { /* isolate initial subscriber replay */ }
  }
  if (listeners.size === 1) schedule(0);
  return () => {
    listeners.delete(l);
    if (!listeners.size) {
      if (typeof window !== "undefined") window.clearTimeout(timer);
      timer = undefined;
      inflight?.abort();
      inflight = null;
      last = null;
      lastAt = 0;
    }
  };
}

/** The store version from /queue; it changes when drafts change. null until the first poll. */
export function useStoreVersion(): number | null {
  const [v, setV] = useState<number | null>(last?.version ?? null);
  useEffect(() => subscribeQueue((q) => setV(q.version)), []);
  return v;
}

export function useQueue(): QueueState | null {
  const [q, setQ] = useState<QueueState | null>(last);
  useEffect(() => subscribeQueue(setQ), []);
  return q;
}
