// Main-thread side of the GLB worker: parse a model off the main thread and rebuild it as
// three.js meshes (geometry only; callers set materials). Falls back to parsing on the
// main thread when a worker cannot start.

import { BufferAttribute, BufferGeometry, Group, LineSegments, Matrix4, Mesh, Quaternion, type Material } from "three";
import type { ParsedGlb } from "./glbParse";

let worker: Worker | null = null;
let loadBroken = false;
let seq = 0;
const WORKER_TIMEOUT_MS = 15_000;
const COPY_FALLBACK_MAX_BYTES = 24 * 1024 * 1024;
const waiting = new Map<number, { ok: (g: ParsedGlb) => void; fail: (e: Error) => void; timer: number | undefined }>();

function resetWorker(reason: string) {
  if (worker) {
    try { worker.terminate(); } catch { /* ignore */ }
    worker = null;
  }
  for (const w of waiting.values()) {
    if (w.timer !== undefined) clearTimeout(w.timer);
    w.fail(new Error(reason));
  }
  waiting.clear();
}

function getWorker(): Worker | null {
  if (loadBroken || typeof Worker === "undefined") return null;
  if (!worker) {
    try {
      worker = new Worker(new URL("./glb.worker.ts", import.meta.url), { type: "module" });
      worker.onmessage = (e: MessageEvent<{ id: number; ok: boolean; glb?: ParsedGlb; error?: string; error_code?: string }>) => {
        const w = waiting.get(e.data?.id);
        if (!w) return;
        waiting.delete(e.data.id);
        if (w.timer !== undefined) clearTimeout(w.timer);
        if (e.data.ok && e.data.glb) w.ok(e.data.glb);
        else {
          const err = new Error(e.data.error ?? "model parse failed");
          (err as Error & { code?: string }).code = e.data.error_code;
          w.fail(err);
        }
      };
      worker.onerror = (e) => {
        e.preventDefault?.();
        console.warn("GLB worker error; resetting worker:", e.message || e);
        loadBroken = true;
        resetWorker("worker unavailable");
      };
    } catch (err) {
      console.warn("Failed to start GLB worker, using main thread:", err);
      loadBroken = true;
      return null;
    }
  }
  return worker;
}

/** Start the worker ahead of the first model (its three.js loads off the main thread). */
export function warmGlb() { getWorker(); }

async function parseHere(buf: ArrayBuffer, edgeAngle: number | null): Promise<ParsedGlb> {
  const { parseGlbBuffer } = await import("./glbParse");
  return parseGlbBuffer(buf, edgeAngle);
}

/** Parse a GLB in the worker with timeout/cancellation and main-thread fallback on worker loss.
 * `edgeAngle` is in degrees in (0, 180]. */
export function parseGlb(
  buf: ArrayBuffer,
  edgeAngle: number | null,
  opts?: { timeoutMs?: number; signal?: AbortSignal },
): Promise<ParsedGlb> {
  if (opts?.signal?.aborted) return Promise.reject(new DOMException("Aborted", "AbortError"));
  const w = getWorker();
  if (!w) return parseHere(buf, edgeAngle);
  let copy: ArrayBuffer | null = buf.byteLength <= COPY_FALLBACK_MAX_BYTES ? buf.slice(0) : null;
  const id = ++seq;
  const timeoutMs = opts?.timeoutMs ?? WORKER_TIMEOUT_MS;
  return new Promise<ParsedGlb>((ok, fail) => {
    const onAbort = () => {
      const entry = waiting.get(id);
      if (entry) {
        waiting.delete(id);
        if (entry.timer !== undefined) clearTimeout(entry.timer);
      }
      try { worker?.postMessage({ id, cancel: true }); } catch { /* ignore */ }
      fail(new DOMException("Aborted", "AbortError"));
    };
    const timer = typeof setTimeout !== "undefined"
      ? (setTimeout(() => {
        const entry = waiting.get(id);
        if (!entry) return;
        waiting.delete(id);
        opts?.signal?.removeEventListener("abort", onAbort);
        resetWorker("GLB parse timeout");
        fail(new Error("GLB worker timeout"));
      }, timeoutMs) as unknown as number)
      : undefined;
    opts?.signal?.addEventListener("abort", onAbort, { once: true });
    waiting.set(id, {
      ok: (g) => {
        opts?.signal?.removeEventListener("abort", onAbort);
        copy = null;
        ok(g);
      },
      fail: (err) => {
        opts?.signal?.removeEventListener("abort", onAbort);
        fail(err);
      },
      timer,
    });
    w.postMessage({ id, buf, edgeAngle }, [buf]);
  }).catch((e: Error) => {
    if (e.name === "AbortError") { copy = null; throw e; }
    const fallbackBuf = copy;
    copy = null;
    if (fallbackBuf && (loadBroken || /worker unavailable|timeout/i.test(e.message))) {
      return parseHere(fallbackBuf, edgeAngle);
    }
    throw e;
  });
}

/** three.js meshes for a parsed model, named "face_<i>" where a face index is known. Each
 * mesh gets `edgeMat` line segments as a child when edges were extracted. Axis convention: GLB Y-up -> Z-up via `modelQuat`. */
export function buildGroup(
  p: ParsedGlb,
  material: (face: number | null) => Material,
  edgeMat: Material | null,
): { root: Group; meshes: Mesh[]; modelQuat: Quaternion; dispose: () => void } {
  if (!Array.isArray(p.modelQuat) || p.modelQuat.length !== 4 || p.modelQuat.some((n) => typeof n !== "number" || !Number.isFinite(n))) {
    throw new Error("Invalid modelQuat in ParsedGlb");
  }
  const root = new Group();
  const meshes: Mesh[] = [];
  const geoms: BufferGeometry[] = [];
  const m4 = new Matrix4();
  for (const pm of p.meshes) {
    if (!(pm.position instanceof Float32Array) || pm.position.length === 0 || pm.position.length % 3 !== 0) {
      throw new Error(`Invalid position buffer for mesh ${pm.name}`);
    }
    const vertCount = pm.position.length / 3;
    if (pm.index) {
      if (!(pm.index instanceof Uint16Array || pm.index instanceof Uint32Array)) {
        throw new Error(`Invalid index dtype for mesh ${pm.name}`);
      }
      for (let i = 0; i < pm.index.length; i++) {
        if (pm.index[i] >= vertCount) throw new Error(`Index out of bounds in mesh ${pm.name}`);
      }
    }
    if (pm.edges && (!(pm.edges instanceof Float32Array) || pm.edges.length % 3 !== 0)) {
      throw new Error(`Invalid edge buffer for mesh ${pm.name}`);
    }
    const g = new BufferGeometry();
    g.setAttribute("position", new BufferAttribute(pm.position, 3));
    if (pm.normal && pm.normal.length === pm.position.length) g.setAttribute("normal", new BufferAttribute(pm.normal, 3));
    else g.computeVertexNormals();
    if (pm.index) g.setIndex(new BufferAttribute(pm.index, 1));
    geoms.push(g);

    const mesh = new Mesh(g, material(pm.face));
    mesh.name = pm.face != null ? `face_${pm.face}` : pm.name;
    m4.fromArray(pm.matrix);
    m4.decompose(mesh.position, mesh.quaternion, mesh.scale);
    if (pm.edges && edgeMat) {
      const eg = new BufferGeometry();
      eg.setAttribute("position", new BufferAttribute(pm.edges, 3));
      geoms.push(eg);
      const ls = new LineSegments(eg, edgeMat);
      ls.raycast = () => {};
      mesh.add(ls);
    }
    root.add(mesh);
    meshes.push(mesh);
  }
  const dispose = () => {
    for (const g of geoms) g.dispose();
  };
  return { root, meshes, modelQuat: new Quaternion(p.modelQuat[0], p.modelQuat[1], p.modelQuat[2], p.modelQuat[3]), dispose };
}
