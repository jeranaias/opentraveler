// Client-side thumbnail for a draft with no server thumbnail: one offscreen renderer shared by
// every card, renders queued one at a time, the GLB parsed in the worker. Loaded on demand
// (three.js stays out of the parts list's first paint).

import * as THREE from "three";
import { RoomEnvironment } from "three/examples/jsm/environments/RoomEnvironment.js";
import { api } from "../api";
import { buildGroup, parseGlb } from "./glbClient";

let shared: { renderer: THREE.WebGLRenderer; envTarget: THREE.WebGLRenderTarget; env: THREE.Texture } | null = null;
let queue: Promise<unknown> = Promise.resolve();
const MAX_CACHE = 64;
const cache = new Map<string, Promise<string>>();

function disposeObject3D(root: THREE.Object3D) {
  root.traverse((o) => {
    const m = o as THREE.Mesh;
    m.geometry?.dispose?.();
    const list = Array.isArray(m.material) ? m.material : m.material ? [m.material] : [];
    for (const mat of list) mat?.dispose?.();
  });
}

function renderer() {
  if (!shared) {
    const r = new THREE.WebGLRenderer({ antialias: false, alpha: true, preserveDrawingBuffer: true });
    r.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    r.setSize(520, 390, false);
    r.toneMapping = THREE.NeutralToneMapping;
    const pm = new THREE.PMREMGenerator(r);
    const room = new RoomEnvironment();
    const envTarget = pm.fromScene(room, 0.04);
    disposeObject3D(room);
    pm.dispose();
    shared = { renderer: r, envTarget, env: envTarget.texture };
  }
  return shared;
}

export function disposeThumbs() {
  cache.clear();
  if (shared) {
    shared.env.dispose();
    shared.envTarget.dispose();
    shared.renderer.dispose();
    shared = null;
  }
}

export function invalidateThumb(draftId: string) {
  for (const k of [...cache.keys()]) {
    if (k.startsWith(`${draftId}|`)) cache.delete(k);
  }
}

async function renderGlb(draftId: string, dark: boolean, stillWanted: () => boolean): Promise<string> {
  if (!draftId || /[\\/?#]|\.\./.test(draftId)) {
    throw new Error(`Invalid draftId for thumbnail: ${draftId}`);
  }
  const ctl = new AbortController();
  const buf = await (await api()).getFile(draftId, "model.glb", "binary", ctl.signal);
  if (!stillWanted()) throw new DOMException("skipped", "AbortError");
  const parsed = await parseGlb(buf, 28, { signal: ctl.signal });
  if (!stillWanted()) throw new DOMException("skipped", "AbortError");
  const { renderer: r, env } = renderer();
  const scene = new THREE.Scene();
  scene.environment = env;
  scene.add(new THREE.HemisphereLight("#ffffff", "#8090a0", 0.6));
  const key = new THREE.DirectionalLight("#ffffff", 1.6);
  key.position.set(1, 2, 1.4);
  scene.add(key);
  const mat = new THREE.MeshStandardMaterial({ color: dark ? "#aab3bd" : "#c9d0d8", metalness: 0.45, roughness: 0.38, side: THREE.DoubleSide });
  const edge = new THREE.LineBasicMaterial({ color: "#26303a", transparent: true, opacity: 0.55 });
  const { root, dispose } = buildGroup(parsed, () => mat, edge);
  try {
    scene.add(root);
    const box = new THREE.Box3().setFromObject(root);
    const s = box.getBoundingSphere(new THREE.Sphere());
    if (box.isEmpty() || !Number.isFinite(s.radius) || s.radius <= 0) {
      throw new Error("Empty model geometry");
    }
    const cam = new THREE.PerspectiveCamera(26, 4 / 3, Math.max(1e-4, s.radius / 50), s.radius * 50);
    const dir = new THREE.Vector3(1, 0.8, 1.2).normalize();
    cam.position.copy(s.center).addScaledVector(dir, s.radius / Math.sin((26 * Math.PI) / 360) * 1.02);
    cam.lookAt(s.center);
    r.render(scene, cam);
    return r.domElement.toDataURL("image/png");
  } finally {
    dispose();
    mat.dispose();
    edge.dispose();
  }
}

/** A queued render; `stillWanted` is asked just before the render starts: false skips it
 * (the card scrolled out of view first) and the next request renders afresh. */
export function glbThumb(draftId: string, dark: boolean, stillWanted: () => boolean, revKey = ""): Promise<string> {
  const k = `${draftId}|${dark}|${revKey}`;
  const hit = cache.get(k);
  if (hit) {
    cache.delete(k);
    cache.set(k, hit);
    return hit;
  }
  const p = queue.then(() => {
    if (!stillWanted()) throw new DOMException("skipped", "AbortError");
    return renderGlb(draftId, dark, stillWanted);
  });
  queue = p.catch(() => undefined);
  if (cache.size >= MAX_CACHE) {
    const oldest = cache.keys().next().value;
    if (oldest !== undefined) cache.delete(oldest);
  }
  cache.set(k, p);
  p.catch(() => {
    if (cache.get(k) === p) cache.delete(k);
  });
  return p;
}
