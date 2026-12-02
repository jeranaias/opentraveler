// Main-thread side of the GLB worker: parse a model off the main thread and rebuild it as
// three.js meshes (geometry only; callers set materials). Falls back to parsing on the
// main thread when a worker cannot start.

import { BufferAttribute, BufferGeometry, Group, LineSegments, Matrix4, Mesh, Quaternion, type Material } from "three";
import type { ParsedGlb } from "./glbParse";

let worker: Worker | null = null;
let broken = false;
let seq = 0;
const waiting = new Map<number, { ok: (g: ParsedGlb) => void; fail: (e: Error) => void }>();

function getWorker(): Worker | null {
  if (broken || typeof Worker === "undefined") return null;
  if (!worker) {
    try {
      worker = new Worker(new URL("./glb.worker.ts", import.meta.url), { type: "module" });
      worker.onmessage = (e: MessageEvent<{ id: number; ok: boolean; glb?: ParsedGlb; error?: string }>) => {
        const w = waiting.get(e.data.id);
        if (!w) return;
        waiting.delete(e.data.id);
        if (e.data.ok && e.data.glb) w.ok(e.data.glb); else w.fail(new Error(e.data.error ?? "model parse failed"));
      };
      worker.onerror = (e) => {
        // the worker script failed to load: every waiting parse retries on the main thread
        e.preventDefault?.();
        broken = true;
        worker?.terminate();
        worker = null;
        for (const w of waiting.values()) w.fail(new Error("worker unavailable"));
        waiting.clear();
      };
    } catch { broken = true; return null; }
  }
  return worker;
}

/** Start the worker ahead of the first model (its three.js loads off the main thread). */
export function warmGlb() { getWorker(); }

async function parseHere(buf: ArrayBuffer, edgeAngle: number | null): Promise<ParsedGlb> {
  const { parseGlbBuffer } = await import("./glbParse");
  return parseGlbBuffer(buf, edgeAngle);
}

/** Parse a GLB in the worker. `buf` is transferred (unusable afterwards) unless the parse falls
 * back to the main thread. edgeAngle: also extract feature edges at this angle (degrees). */
export function parseGlb(buf: ArrayBuffer, edgeAngle: number | null): Promise<ParsedGlb> {
  const w = getWorker();
  if (!w) return parseHere(buf, edgeAngle);
  const copy = buf.slice(0); // kept for the main-thread fallback if the worker dies
  const id = ++seq;
  return new Promise<ParsedGlb>((ok, fail) => {
    waiting.set(id, { ok, fail });
    w.postMessage({ id, buf, edgeAngle }, [buf]);
  }).catch((e: Error) => (broken ? parseHere(copy, edgeAngle) : Promise.reject(e)));
}

/** three.js meshes for a parsed model, named "face_<i>" where a face index is known. Each
 * mesh gets `edgeMat` line segments as a child when edges were extracted. */
export function buildGroup(p: ParsedGlb, material: (face: number | null) => Material, edgeMat: Material | null): { root: Group; meshes: Mesh[]; modelQuat: Quaternion } {
  const root = new Group();
  const meshes: Mesh[] = [];
  const m4 = new Matrix4();
  for (const pm of p.meshes) {
    const g = new BufferGeometry();
    g.setAttribute("position", new BufferAttribute(pm.position, 3));
    if (pm.normal) g.setAttribute("normal", new BufferAttribute(pm.normal, 3));
    else g.computeVertexNormals();
    if (pm.index) g.setIndex(new BufferAttribute(pm.index, 1));
    const mesh = new Mesh(g, material(pm.face));
    mesh.name = pm.face != null ? `face_${pm.face}` : pm.name;
    m4.fromArray(pm.matrix);
    m4.decompose(mesh.position, mesh.quaternion, mesh.scale);
    if (pm.edges && edgeMat) {
      const eg = new BufferGeometry();
      eg.setAttribute("position", new BufferAttribute(pm.edges, 3));
      const ls = new LineSegments(eg, edgeMat);
      ls.raycast = () => {};
      mesh.add(ls);
    }
    root.add(mesh);
    meshes.push(mesh);
  }
  return { root, meshes, modelQuat: new Quaternion(...p.modelQuat) };
}
