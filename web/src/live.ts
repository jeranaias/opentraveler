// The progress channel: GET /queue polled every 2 s while uploads draft or releases run, every 15 s otherwise,
// paused while the tab is hidden. Screens subscribe and refetch what they show when the
// store version moves. One poller for the whole app, however many screens listen.

import { useEffect, useState } from "react";
import { api, type QueueState } from "./api";

type Listener = (q: QueueState) => void;

const listeners = new Set<Listener>();
let last: QueueState | null = null;
let timer: number | undefined;
let inflight: AbortController | null = null;

export const BUSY_MS = 2000;
export const IDLE_MS = 15000;

/** Poll interval for a queue state: fast while anything is queued or running. */
export function pollMs(q: QueueState | null): number {
  return q && q.queue.queued + q.queue.running + (q.releasing ?? 0) > 0 ? BUSY_MS : IDLE_MS;
}

async function tick() {
  timer = undefined;
  if (!listeners.size) return;
  if (document.hidden) return; // resumes on visibilitychange
  inflight?.abort();
  const ctl = new AbortController();
  inflight = ctl;
  try {
    const q = await (await api()).queue(ctl.signal);
    if (ctl.signal.aborted) return;
    last = q;
    for (const l of [...listeners]) l(q);
  } catch { /* older API without /queue, or offline: try again later */ }
  finally { if (inflight === ctl) inflight = null; }
  schedule();
}

function schedule(ms = pollMs(last)) {
  window.clearTimeout(timer);
  if (listeners.size) timer = window.setTimeout(() => void tick(), ms);
}

if (typeof document !== "undefined") {
  document.addEventListener("visibilitychange", () => { if (!document.hidden && listeners.size) schedule(0); });
}

/** Ask for a poll now (after an upload, say). */
export function pokeQueue() { schedule(0); }

export function subscribeQueue(l: Listener): () => void {
  listeners.add(l);
  if (last) l(last);
  if (listeners.size === 1) schedule(0);
  return () => {
    listeners.delete(l);
    if (!listeners.size) { window.clearTimeout(timer); timer = undefined; inflight?.abort(); }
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
