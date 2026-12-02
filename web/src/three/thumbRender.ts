// Client-side thumbnail for a draft with no server thumbnail: one offscreen renderer shared by
// every card, renders queued one at a time, the GLB parsed in the worker. Loaded on demand
// (three.js stays out of the parts list's first paint).

import * as THREE from "three";
import { RoomEnvironment } from "three/examples/jsm/environments/RoomEnvironment.js";
import { api } from "../api";
import { buildGroup, parseGlb } from "./glbClient";

let shared: { renderer: THREE.WebGLRenderer; env: THREE.Texture } | null = null;
let queue: Promise<unknown> = Promise.resolve();
const cache = new Map<string, Promise<string>>();

function renderer() {
  if (!shared) {
    const r = new THREE.WebGLRenderer({ antialias: true, alpha: true, preserveDrawingBuffer: true });
    r.setPixelRatio(1);
    r.setSize(520, 390, false);
    r.toneMapping = THREE.NeutralToneMapping;
    const pm = new THREE.PMREMGenerator(r);
    const env = pm.fromScene(new RoomEnvironment(), 0.04).texture;
    pm.dispose();
    shared = { renderer: r, env };
  }
  return shared;
}

async function renderGlb(draftId: string, dark: boolean): Promise<string> {
  const buf = await (await api()).getFile(draftId, "model.glb", "binary");
  const parsed = await parseGlb(buf, 28);
  const { renderer: r, env } = renderer();
  const scene = new THREE.Scene();
  scene.environment = env;
  scene.add(new THREE.HemisphereLight("#ffffff", "#8090a0", 0.6));
  const key = new THREE.DirectionalLight("#ffffff", 1.6);
  key.position.set(1, 2, 1.4);
  scene.add(key);
  const mat = new THREE.MeshStandardMaterial({ color: dark ? "#aab3bd" : "#c9d0d8", metalness: 0.45, roughness: 0.38, side: THREE.DoubleSide });
  const edge = new THREE.LineBasicMaterial({ color: "#26303a", transparent: true, opacity: 0.55 });
  const { root } = buildGroup(parsed, () => mat, edge);
  scene.add(root);
  const box = new THREE.Box3().setFromObject(root);
  const s = box.getBoundingSphere(new THREE.Sphere());
  const cam = new THREE.PerspectiveCamera(26, 4 / 3, s.radius / 50, s.radius * 50);
  const dir = new THREE.Vector3(1, 0.8, 1.2).normalize();
  cam.position.copy(s.center).addScaledVector(dir, s.radius / Math.sin((26 * Math.PI) / 360) * 1.02);
  cam.lookAt(s.center);
  r.render(scene, cam);
  const url = r.domElement.toDataURL("image/png");
  scene.traverse((o) => { const m = o as THREE.Mesh; m.geometry?.dispose?.(); });
  mat.dispose(); edge.dispose();
  return url;
}

/** A queued render; `stillWanted` is asked just before the render starts: false skips it
 * (the card scrolled out of view first) and the next request renders afresh. */
export function glbThumb(draftId: string, dark: boolean, stillWanted: () => boolean): Promise<string> {
  const k = `${draftId}|${dark}`;
  const hit = cache.get(k);
  if (hit) return hit;
  const p = queue.then(() => {
    if (!stillWanted()) { cache.delete(k); throw new DOMException("skipped", "AbortError"); }
    return renderGlb(draftId, dark);
  });
  queue = p.catch(() => undefined);
  cache.set(k, p);
  p.catch((e) => { if ((e as Error)?.name !== "AbortError") return; if (cache.get(k) === p) cache.delete(k); });
  return p;
}
