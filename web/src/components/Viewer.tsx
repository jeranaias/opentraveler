import { useEffect, useRef, useState, type ReactNode } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { RoomEnvironment } from "three/examples/jsm/environments/RoomEnvironment.js";
import { MOCK, api } from "../api";
import type { Vec3 } from "../types";
import { ViewCube, type View } from "./ViewCube";
import { cssVar as css, reducedMotion } from "./theme";
import { buildGroup, parseGlb } from "../three/glbClient";
import type { ParsedGlb } from "../three/glbParse";

const EASE_MS = 140; // colour ease
const CAM_MS = 520; // camera moves
const FLIP_MS = 760; // setup flip

export interface SetupView {
  /** Outward access direction of the setup's features, model coordinates (Feature.axis). */
  axis: Vec3;
  label: string;
  color: string;
}

export interface ColorGroup { key: string; label: string; color: string; faces: number[]; detail?: string }
export type ColorMode = "plain" | "setups" | "features";

interface FaceMat { mat: THREE.MeshStandardMaterial; face: number | null; from: THREE.Color; to: THREE.Color; fromO: number; toO: number; fromE: number; toE: number }

interface Ctx {
  renderer: THREE.WebGLRenderer;
  scene: THREE.Scene;
  camera: THREE.PerspectiveCamera;
  controls: OrbitControls;
  holder: THREE.Group; // setup rotation + lift are applied here
  faces: Map<number, THREE.Mesh[]>;
  mats: Map<THREE.Mesh, FaceMat>;
  edges: THREE.LineBasicMaterial;
  metalness: number;
  modelQuat: THREE.Quaternion; // model (Z-up part) -> world, from the GLB
  floor: THREE.Group;
  grid: THREE.ShaderMaterial | null;
  key: THREE.DirectionalLight;
  /** the theme's lighting (tokens --light-*), re-read when the theme changes */
  light: () => void;
  arrow: THREE.Group;
  measure: THREE.Group;
  section: THREE.Plane;
  sectionOn: boolean;
  anims: Set<(t: number) => boolean>;
  needs: boolean;
  /** true while the model's shaders compile in parallel: nothing renders (a render would compile them synchronously) */
  hold: boolean;
  raf: number;
}

function disposeGroup(group: THREE.Object3D, skipMat?: THREE.Material, skipMap?: THREE.Texture | null) {
  group.traverse((o) => {
    const m = o as THREE.Mesh;
    m.geometry?.dispose?.();
    const list = Array.isArray(m.material) ? m.material : m.material ? [m.material] : [];
    for (const mat of list) {
      if (!mat || mat === skipMat) continue;
      const map = (mat as { map?: THREE.Texture | null }).map;
      if (map && map !== skipMap) map.dispose?.();
      mat.dispose?.();
    }
  });
  group.clear();
}

// One WebGL renderer and environment map for the session: the canvas moves between part pages,
// so shader programs compile once and the environment is filtered once. If two Viewers mount
// simultaneously, the second creates a dedicated renderer cleanly.
let sharedRenderer: THREE.WebGLRenderer | null = null;
let sharedEnv: THREE.Texture | null = null;
function makeRenderer(): THREE.WebGLRenderer {
  const r = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  r.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  r.toneMapping = THREE.NeutralToneMapping;
  r.toneMappingExposure = 1.0;
  r.shadowMap.enabled = true;
  r.shadowMap.type = THREE.PCFSoftShadowMap;
  r.localClippingEnabled = true;
  r.debug.checkShaderErrors = import.meta.env.DEV;
  return r;
}
function stageRenderer(forHost?: HTMLDivElement | null): { renderer: THREE.WebGLRenderer; owned: boolean } {
  if (!sharedRenderer) {
    sharedRenderer = makeRenderer();
    return { renderer: sharedRenderer, owned: false };
  }
  const curParent = sharedRenderer.domElement.parentElement;
  if (curParent && forHost && curParent !== forHost) {
    return { renderer: makeRenderer(), owned: true };
  }
  return { renderer: sharedRenderer, owned: false };
}
let envPending: Promise<THREE.Texture> | null = null;
/** The filtered room environment. The room's shaders compile in parallel first (as PMREM draws
 * them: into a render target, no tone mapping), so only the blur shader compiles in line. */
function stageEnv(r: THREE.WebGLRenderer): Promise<THREE.Texture> {
  if (sharedEnv && r === sharedRenderer) return Promise.resolve(sharedEnv);
  if (r !== sharedRenderer) {
    const room = new RoomEnvironment();
    const pmrem = new THREE.PMREMGenerator(r);
    const tex = pmrem.fromScene(room, 0.04).texture;
    disposeGroup(room);
    pmrem.dispose();
    return Promise.resolve(tex);
  }
  envPending ??= (async () => {
    const room = new RoomEnvironment();
    const rt = new THREE.WebGLRenderTarget(16, 16, { type: THREE.HalfFloatType });
    const cam = new THREE.PerspectiveCamera(90, 1, 0.1, 100);
    const prev = r.getRenderTarget(), tm = r.toneMapping;
    r.setRenderTarget(rt);
    r.toneMapping = THREE.NoToneMapping;
    const compiling = r.compileAsync(room, cam).catch(() => undefined);
    r.setRenderTarget(prev);
    r.toneMapping = tm;
    await compiling;
    rt.dispose();
    await nextTask();
    const pmrem = new THREE.PMREMGenerator(r);
    sharedEnv = pmrem.fromScene(room, 0.04).texture;
    disposeGroup(room);
    pmrem.dispose();
    return sharedEnv;
  })();
  return envPending;
}
/** Create the shared renderer and environment ahead of the first part page, one step per idle
 * period (the page's first WebGL context can take hundreds of ms to open). */
export function prewarmStage(): void {
  const w = window as Window & { requestIdleCallback?: (cb: (d: { timeRemaining(): number }) => void, o?: { timeout: number }) => number };
  if (sharedEnv || !w.requestIdleCallback) return;
  const idle = (fn: () => void) => {
    const go = (d: { timeRemaining(): number }) => { if (d.timeRemaining() >= 40) fn(); else w.requestIdleCallback!(go); };
    w.requestIdleCallback!(go);
  };
  idle(() => { const { renderer: r } = stageRenderer(); idle(() => void stageEnv(r)); });
}

const nextTask = () => new Promise<void>((ok) => { const ch = new MessageChannel(); ch.port1.onmessage = () => ok(); ch.port2.postMessage(0); });
/** After the page has painted and settled: frames arriving on time again (the GPU process has
 * rasterized the new page) and the main thread idle. A WebGL call made while the GPU process is
 * busy blocks the main thread on it, for hundreds of ms on a loaded machine. */
const afterPaint = () => new Promise<void>((ok) => {
  const w = window as Window & { requestIdleCallback?: (cb: () => void, o?: { timeout: number }) => number };
  const t0 = performance.now();
  let last = -1, smooth = 0;
  const frame = (t: number) => {
    smooth = last >= 0 && t - last <= 20 ? smooth + 1 : 0;
    last = t;
    if (smooth >= 3 || t - t0 > 1500) {
      if (w.requestIdleCallback) w.requestIdleCallback(() => ok(), { timeout: 300 }); else void nextTask().then(ok);
    } else requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);
});

const ease = (t: number) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);

function faceIndex(o: THREE.Object3D | null): number | null {
  for (let n: THREE.Object3D | null = o; n; n = n.parent) {
    const m = /^face_(\d+)$/.exec(n.name);
    if (m) return Number(m[1]);
  }
  return null;
}

const VIEW_DIRS: Record<View, THREE.Vector3> = {
  iso: new THREE.Vector3(1, 0.8, 1.2),
  top: new THREE.Vector3(0, 1, 0.0001),
  bottom: new THREE.Vector3(0, -1, 0.0001),
  front: new THREE.Vector3(0, 0, 1),
  back: new THREE.Vector3(0, 0, -1),
  right: new THREE.Vector3(1, 0, 0),
  left: new THREE.Vector3(-1, 0, 0),
};

// Blueprint ground: anti-aliased minor/major grid lines that fade out radially.
const GRID_VS = `
varying vec3 vW;
void main() { vec4 w = modelMatrix * vec4(position, 1.0); vW = w.xyz; gl_Position = projectionMatrix * viewMatrix * w; }`;
const GRID_FS = `
uniform vec3 uMinor; uniform vec3 uMajor; uniform float uStep; uniform float uFade; uniform vec2 uCenter; uniform float uOpacity;
varying vec3 vW;
float line(vec2 p, float s) { vec2 q = p / s; vec2 g = abs(fract(q - 0.5) - 0.5) / fwidth(q); return 1.0 - min(min(g.x, g.y), 1.0); }
void main() {
  float mi = line(vW.xz, uStep);
  float ma = line(vW.xz, uStep * 10.0);
  float d = length(vW.xz - uCenter);
  float f = 1.0 - smoothstep(uFade * 0.25, uFade, d);
  float a = max(mi * 0.55, ma) * f * uOpacity;
  if (a < 0.003) discard;
  gl_FragColor = vec4(mix(uMinor, uMajor, ma), a);
}`;

/** Soft elliptical contact shadow texture (drawn once). */
let contactTex: THREE.Texture | null = null;
function contactShadow(): THREE.Texture {
  if (contactTex) return contactTex;
  const c = document.createElement("canvas");
  c.width = c.height = 128;
  const g = c.getContext("2d")!;
  const grad = g.createRadialGradient(64, 64, 0, 64, 64, 64);
  grad.addColorStop(0, "rgba(0,0,0,0.85)");
  grad.addColorStop(0.45, "rgba(0,0,0,0.42)");
  grad.addColorStop(1, "rgba(0,0,0,0)");
  g.fillStyle = grad;
  g.fillRect(0, 0, 128, 128);
  contactTex = new THREE.CanvasTexture(c);
  return contactTex;
}

export function Viewer(props: {
  draftId: string;
  glbName: string | null;
  /** the full model as an immutable asset URL (Draft.assets.glb); else GET /files/{id}/{glbName} */
  glbUrl?: string | null;
  /** low-detail model shown first (one mesh, same placement), swapped for the full one */
  lodUrl?: string | null;
  /** faces lit now (hover wins over selection) */
  highlight: number[];
  /** faces of the selected line; the camera frames these when they change */
  frame: number[];
  /** access direction of the selected feature, model coordinates; the camera swings toward it */
  frameAxis?: Vec3 | null;
  label?: ReactNode;
  setup?: SetupView | null;
  colorMode: ColorMode;
  onColorMode: (m: ColorMode) => void;
  /** colour groups for the current mode (legend + face colours) */
  groups: ColorGroup[];
  /** feature-recognition replay on first load: faces lit in order */
  reveal?: ColorGroup[] | null;
  facts?: { v: string; l: string }[];
  unitLabel?: string;
  onPickFace?: (face: number) => void;
  onHoverFace?: (face: number | null) => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const ctx = useRef<Ctx | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "error" | "none">(props.glbName || props.glbUrl ? "loading" : "none");
  /** which model is showing: the low-detail one has no faces to pick or light */
  const [detail, setDetail] = useState<"lod" | "full" | null>(null);
  const [degraded, setDegraded] = useState<string | null>(null);
  const [err, setErr] = useState("");
  const [hover, setHover] = useState<number | null>(null);
  const [legendHover, setLegendHover] = useState<string | null>(null);
  const [sectionOn, setSectionOn] = useState(false);
  const [sectionAxis, setSectionAxis] = useState<"x" | "y" | "z">("x");
  const [sectionPos, setSectionPos] = useState(0.5);
  const [measureOn, setMeasureOn] = useState(false);
  const [measurePts, setMeasurePts] = useState<{ p: THREE.Vector3; face: number }[]>([]);
  const [camQuat, setCamQuat] = useState<THREE.Quaternion>(new THREE.Quaternion());
  const [revealAt, setRevealAt] = useState<number | null>(null); // index of the last revealed group
  const [themeTick, setThemeTick] = useState(0);
  const pickRef = useRef(props.onPickFace);
  pickRef.current = props.onPickFace;
  const hoverRef = useRef(props.onHoverFace);
  hoverRef.current = props.onHoverFace;
  const measureRef = useRef(measureOn);
  measureRef.current = measureOn;
  const revealRef = useRef(props.reveal);
  revealRef.current = props.reveal;

  const request = () => { if (ctx.current) ctx.current.needs = true; };
  // resolves with the stage once the renderer and environment are up (after the page's first paint)
  const stageReady = useRef<{ p: Promise<Ctx>; ok: (c: Ctx) => void } | null>(null);
  const ensureStageReady = () => {
    if (!stageReady.current) {
      let ok!: (c: Ctx) => void;
      const p = new Promise<Ctx>((r) => { ok = r; });
      stageReady.current = { p, ok };
    }
    return stageReady.current;
  };
  ensureStageReady();

  // ---------- renderer lifecycle: started after the page paints, one step per task ----------
  useEffect(() => {
    let disposed = false;
    let teardown: (() => void) | null = null;
    ensureStageReady();
    void (async () => {
      await afterPaint();
      if (disposed) return;
      const { renderer, owned } = stageRenderer(host.current);
      await nextTask();
      if (disposed) { if (owned) renderer.dispose(); return; }
      const env = await stageEnv(renderer);
      await nextTask();
      if (disposed) {
        if (owned) { env.dispose(); renderer.dispose(); }
        return;
      }
      teardown = start(renderer, env, owned);
    })();
    return () => {
      disposed = true;
      teardown?.();
      ctx.current = null;
      stageReady.current = null;
      setMeasurePts([]);
    };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const start = (renderer: THREE.WebGLRenderer, env: THREE.Texture, owned: boolean) => {
    const el = host.current!;
    el.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    scene.environment = env;
    const key = new THREE.DirectionalLight("#ffffff", 1.5);
    key.castShadow = true;
    key.shadow.mapSize.set(2048, 2048);
    key.shadow.bias = -0.0004;
    key.shadow.normalBias = 0.02;
    key.shadow.radius = 6;
    const rim = new THREE.DirectionalLight("#cfe0ff", 0.55);
    rim.position.set(-1, 0.6, -1.2);
    const hemi = new THREE.HemisphereLight("#ffffff", "#7c8896", 0.35);
    const ambient = new THREE.AmbientLight("#ffffff", 0);
    scene.add(key, key.target, rim, hemi, ambient);

    const camera = new THREE.PerspectiveCamera(30, 1, 0.1, 10000);
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.16;
    const holder = new THREE.Group();
    const floor = new THREE.Group();
    const arrow = new THREE.Group();
    const measure = new THREE.Group();
    scene.add(holder, floor, arrow, measure);

    const c: Ctx = {
      renderer, scene, camera, controls, holder, faces: new Map(), mats: new Map(),
      edges: new THREE.LineBasicMaterial({ color: css("--edge", "#2a323c"), transparent: true, opacity: 0.62 }),
      metalness: 0.5,
      modelQuat: new THREE.Quaternion(), floor, grid: null, key, light: () => undefined,
      arrow, measure, section: new THREE.Plane(new THREE.Vector3(-1, 0, 0), 0), sectionOn: false, anims: new Set(), needs: true, hold: false, raf: 0,
    };
    ctx.current = c;
    // lighting and surface from theme tokens: the dark theme lights the part more evenly and
    // less metallic, so its darkest face still stands off the dark viewport (WCAG 1.4.11, 3:1)
    c.light = () => {
      const n = (name: string, fb: number) => { const v = Number(css(name, String(fb))); return Number.isFinite(v) ? v : fb; };
      key.intensity = n("--light-key", 1.5);
      rim.intensity = n("--light-rim", 0.55);
      hemi.intensity = n("--light-hemi", 0.35);
      hemi.groundColor.set(css("--light-ground", "#7c8896"));
      ambient.intensity = n("--light-ambient", 0);
      scene.environmentIntensity = n("--light-env", 0.9);
      c.metalness = n("--model-metalness", 0.5);
      const rough = n("--model-roughness", 0.36);
      for (const fm of c.mats.values()) { fm.mat.metalness = c.metalness; fm.mat.roughness = rough; }
      c.edges.opacity = n("--edge-opacity", 0.62);
      c.needs = true;
    };
    c.light();
    controls.addEventListener("change", () => { c.needs = true; });
    controls.addEventListener("start", () => { c.anims.forEach((a) => (a as { cam?: boolean }).cam && c.anims.delete(a)); });

    let lastQ = new THREE.Quaternion();
    let lastQuatPush = 0;
    const loop = (t: number) => {
      c.raf = requestAnimationFrame(loop);
      for (const a of [...c.anims]) { if (!a(t)) c.anims.delete(a); c.needs = true; }
      if (controls.update()) c.needs = true;
      if (!c.needs || c.hold) return;
      c.needs = false;
      renderer.render(scene, camera);
      if (!camera.quaternion.equals(lastQ) && (t - lastQuatPush >= 100 || c.anims.size === 0)) {
        lastQ = camera.quaternion.clone();
        lastQuatPush = t;
        setCamQuat(lastQ);
      }
    };
    c.raf = requestAnimationFrame(loop);

    const resize = () => {
      const w = el.clientWidth, h = el.clientHeight;
      if (!w || !h) return;
      renderer.setSize(w, h);
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
      c.needs = true;
    };
    const ro = new ResizeObserver(resize);
    ro.observe(el);
    resize();

    const ray = new THREE.Raycaster();
    const pick = (ev: PointerEvent): THREE.Intersection | null => {
      const r = renderer.domElement.getBoundingClientRect();
      const p = new THREE.Vector2(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
      ray.setFromCamera(p, camera);
      const hits = ray.intersectObjects([...c.faces.values()].flat(), false);
      return hits.find((h) => !c.sectionOn || c.section.distanceToPoint(h.point) >= 0) ?? null;
    };
    let down: [number, number] | null = null;
    let hoverFace: number | null = null;
    const onDown = (e: PointerEvent) => { down = [e.clientX, e.clientY]; };
    const onUp = (e: PointerEvent) => {
      if (down && Math.hypot(e.clientX - down[0], e.clientY - down[1]) < 4) {
        const h = pick(e);
        const f = h ? faceIndex(h.object) : null;
        if (h && f != null) {
          if (measureRef.current) setMeasurePts((pts) => (pts.length >= 2 ? [{ p: h.point.clone(), face: f }] : [...pts, { p: h.point.clone(), face: f }]));
          else pickRef.current?.(f);
        }
      }
      down = null;
    };
    // hover picking once per frame, not per pointer event
    let moveEv: PointerEvent | null = null, moveRaf = 0;
    const onMove = (e: PointerEvent) => {
      if (down) return;
      moveEv = e;
      if (moveRaf) return;
      moveRaf = requestAnimationFrame(() => {
        moveRaf = 0;
        if (!moveEv || down) return;
        const h = pick(moveEv);
        const f = h ? faceIndex(h.object) : null;
        if (f !== hoverFace) { hoverFace = f; setHover(f); hoverRef.current?.(f); }
      });
    };
    const onLeave = () => { if (hoverFace != null) { hoverFace = null; setHover(null); hoverRef.current?.(null); } };
    const dom = renderer.domElement;
    dom.addEventListener("pointerdown", onDown);
    dom.addEventListener("pointerup", onUp);
    dom.addEventListener("pointermove", onMove);
    dom.addEventListener("pointerleave", onLeave);

    stageReady.current!.ok(c);
    // sample-data builds only: the contrast audit (a11y/) draws the stage with the floor or the
    // model hidden, to read the part's own pixels against the background
    const w = window as unknown as { __otStage?: (show: { floor: boolean; model: boolean; edges?: boolean }) => Promise<void> };
    if (MOCK) {
      w.__otStage = (show) => new Promise((done) => {
        floor.visible = show.floor;
        holder.visible = show.model;
        c.edges.visible = show.edges ?? true;
        c.needs = true;
        requestAnimationFrame(() => requestAnimationFrame(() => done()));
      });
    }

    return () => {
      if (MOCK) delete w.__otStage;
      cancelAnimationFrame(c.raf);
      cancelAnimationFrame(moveRaf);
      ro.disconnect();
      controls.dispose();
      dom.removeEventListener("pointerdown", onDown);
      dom.removeEventListener("pointerup", onUp);
      dom.removeEventListener("pointermove", onMove);
      dom.removeEventListener("pointerleave", onLeave);
      disposeGroup(floor, undefined, contactTex);
      disposeGroup(arrow);
      disposeGroup(measure);
      scene.traverse((o) => {
        const m = o as THREE.Mesh;
        m.geometry?.dispose?.();
        const mat = m.material as THREE.Material | THREE.Material[] | undefined;
        if (Array.isArray(mat)) mat.forEach((x) => x.dispose()); else mat?.dispose?.();
      });
      scene.environment = null;
      if (owned) {
        env.dispose();
        renderer.dispose();
      } else {
        renderer.renderLists.dispose();
      }
      if (dom.parentElement === el) el.removeChild(dom);
      ctx.current = null;
    };
  };

  // ---------- camera helpers ----------
  const flyTo = (target: THREE.Vector3, position: THREE.Vector3, ms = CAM_MS) => {
    const c = ctx.current;
    if (!c) return;
    for (const a of [...c.anims]) if ((a as { cam?: boolean }).cam) c.anims.delete(a);
    if (reducedMotion()) ms = 1;
    const p0 = c.camera.position.clone(), t0 = c.controls.target.clone();
    // travel on an arc around the target so the move reads as an orbit, not a zoom
    const r0 = p0.clone().sub(t0), r1 = position.clone().sub(target);
    const l0 = r0.length(), l1 = r1.length();
    if (l0 < 1e-6 || l1 < 1e-6) {
      let start = -1;
      const anim = (t: number) => {
        if (start < 0) start = t;
        const k = ease(Math.min(1, (t - start) / ms));
        c.camera.position.copy(p0).lerp(position, k);
        c.controls.target.copy(t0).lerp(target, k);
        return k < 1;
      };
      (anim as { cam?: boolean }).cam = true;
      c.anims.add(anim);
      return;
    }
    const q = new THREE.Quaternion().setFromUnitVectors(r0.clone().normalize(), r1.clone().normalize());
    const qi = new THREE.Quaternion();
    let start = -1;
    const anim = (t: number) => {
      if (start < 0) start = t;
      const k = ease(Math.min(1, (t - start) / ms));
      const tg = t0.clone().lerp(target, k);
      qi.identity().slerp(q, k);
      const dir = r0.clone().normalize().applyQuaternion(qi).multiplyScalar(l0 + (l1 - l0) * k);
      c.camera.position.copy(tg).add(dir);
      c.controls.target.copy(tg);
      return k < 1;
    };
    (anim as { cam?: boolean }).cam = true;
    c.anims.add(anim);
  };

  const fitBox = (box: THREE.Box3, dir: THREE.Vector3, pad = 1.04) => {
    const c = ctx.current;
    if (!c) return { target: new THREE.Vector3(), position: new THREE.Vector3(1, 1, 1) };
    const sphere = box.getBoundingSphere(new THREE.Sphere());
    const radius = Math.max(sphere.radius, 1e-3);
    const vfov = (c.camera.fov * Math.PI) / 180;
    const hfov = 2 * Math.atan(Math.tan(vfov / 2) * c.camera.aspect);
    const dist = (radius * pad) / Math.sin(Math.min(vfov, hfov) / 2);
    c.camera.near = Math.max(0.01, dist / 100);
    c.camera.far = dist * 100;
    c.camera.updateProjectionMatrix();
    return { target: sphere.center.clone(), position: sphere.center.clone().addScaledVector(dir.clone().normalize(), dist) };
  };

  const partBox = () => (ctx.current ? new THREE.Box3().setFromObject(ctx.current.holder) : new THREE.Box3());

  const setView = (v: View, ms = CAM_MS) => {
    const c = ctx.current;
    if (!c || !c.faces.size) return;
    const f = fitBox(partBox(), VIEW_DIRS[v]);
    flyTo(f.target, f.position, ms);
  };

  /** Blueprint grid, contact shadow and key light under the part box `box`. */
  const layoutStage = (box: THREE.Box3) => {
    const c = ctx.current;
    if (!c || box.isEmpty()) return;
    const size = box.getSize(new THREE.Vector3());
    const center = box.getCenter(new THREE.Vector3());
    const span = Math.max(size.x, size.z, size.y, 1e-3);
    const y = box.min.y;
    disposeGroup(c.floor, undefined, contactTex);
    const step = Math.pow(10, Math.floor(Math.log10(span / 4)));
    const grid = new THREE.ShaderMaterial({
      vertexShader: GRID_VS, fragmentShader: GRID_FS, transparent: true, depthWrite: false,
      uniforms: {
        uMinor: { value: new THREE.Color(css("--grid-minor", "#c9d3de")) },
        uMajor: { value: new THREE.Color(css("--grid-major", "#8fb0d6")) },
        uStep: { value: step }, uFade: { value: span * 2.4 }, uCenter: { value: new THREE.Vector2(center.x, center.z) },
        uOpacity: { value: Number(css("--grid-opacity", "0.9")) },
      },
    });
    c.grid = grid;
    const plane = new THREE.Mesh(new THREE.PlaneGeometry(span * 8, span * 8), grid);
    plane.rotation.x = -Math.PI / 2;
    plane.position.set(center.x, y - span * 0.002, center.z);
    plane.renderOrder = -2;
    const contact = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), new THREE.MeshBasicMaterial({
      map: contactShadow(), transparent: true, depthWrite: false, opacity: Number(css("--contact", "0.42")), color: css("--contact-color", "#1d2a38"),
    }));
    contact.rotation.x = -Math.PI / 2;
    contact.scale.set(size.x * 1.35 + span * 0.12, size.z * 1.35 + span * 0.12, 1);
    contact.position.set(center.x, y - span * 0.001, center.z);
    contact.renderOrder = -1;
    const shadow = new THREE.Mesh(new THREE.PlaneGeometry(span * 6, span * 6), new THREE.ShadowMaterial({ opacity: Number(css("--shadow", "0.14")) }));
    shadow.rotation.x = -Math.PI / 2;
    shadow.position.set(center.x, y, center.z);
    shadow.receiveShadow = true;
    for (const m of [plane, contact, shadow]) m.raycast = () => {};
    c.floor.add(plane, contact, shadow);
    const r = size.length();
    c.key.position.set(center.x + r * 0.5, center.y + r * 1.8, center.z + r * 0.7);
    c.key.target.position.copy(center);
    const cam = c.key.shadow.camera;
    cam.left = cam.bottom = -r; cam.right = cam.top = r; cam.near = r * 0.1; cam.far = r * 5;
    cam.updateProjectionMatrix();
    c.needs = true;
  };

  // ---------- load model: parsed in a worker; the low-detail model first when there is one ----------
  useEffect(() => {
    const name = props.glbName, full = props.glbUrl ?? null, lod = props.lodUrl ?? null;
    if (!name && !full) { setState("none"); return; }
    let cancelled = false, fullIn = false, shown = false, seq = 0;
    const ctl = new AbortController();
    setState("loading");
    setDetail(null);
    setDegraded(null);

    /** Put a parsed model on the stage. The first one frames the camera; a swap keeps it. Its
     * shaders compile in parallel (KHR_parallel_shader_compile) before it is drawn. */
    const install = async (p: ParsedGlb, kind: "lod" | "full") => {
      const my = ++seq;
      const c = await stageReady.current!.p;
      if (cancelled || ctx.current !== c || my !== seq) return;
      const old: THREE.Object3D[] = [...c.holder.children];
      const base = new THREE.Color(css("--model", "#c3cad2"));
      c.faces.clear();
      c.mats.clear();
      const { root, meshes, modelQuat } = buildGroup(p, () => new THREE.MeshStandardMaterial({
        color: base.clone(), metalness: c.metalness, roughness: 0.36, side: THREE.DoubleSide, envMapIntensity: 1.0,
        polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1,
      }), c.edges);
      c.modelQuat.copy(modelQuat);
      for (const mesh of meshes) {
        const mat = mesh.material as THREE.MeshStandardMaterial;
        mesh.castShadow = true;
        if (c.sectionOn) mat.clippingPlanes = [c.section];
        const f = faceIndex(mesh);
        c.mats.set(mesh, { mat, face: f, from: base.clone(), to: base.clone(), fromO: 1, toO: 1, fromE: 0, toE: 0 });
        if (f != null) c.faces.set(f, [...(c.faces.get(f) ?? []), mesh]);
      }
      c.light(); // the theme's surface on the new materials
      c.holder.clear();
      for (const o of old) o.traverse((x) => {
        const m = x as THREE.Mesh;
        m.geometry?.dispose?.();
        if (m.material && m.material !== c.edges) (m.material as THREE.Material).dispose?.();
      });
      if (!shown) { c.holder.quaternion.identity(); c.holder.position.set(0, 0, 0); }
      c.holder.add(root);
      // centre the part on the origin so setup rotations pivot about its middle
      const box = new THREE.Box3().setFromObject(root);
      root.position.sub(box.getCenter(new THREE.Vector3()));
      if (!shown) layoutStage(partBox());
      c.hold = true;
      // the shadow pass's depth shader, compiled with the rest (it is not in the scene graph)
      const depth = new THREE.Mesh(meshes[0]?.geometry ?? new THREE.BufferGeometry(), new THREE.MeshDepthMaterial({ depthPacking: THREE.RGBADepthPacking }));
      const depthScene = new THREE.Scene();
      depthScene.add(depth);
      const rt = new THREE.WebGLRenderTarget(4, 4);
      try {
        const prev = c.renderer.getRenderTarget();
        c.renderer.setRenderTarget(rt);
        const d = c.renderer.compileAsync(depthScene, c.key.shadow.camera);
        c.renderer.setRenderTarget(prev);
        await Promise.all([d, c.renderer.compileAsync(c.scene, c.camera)]);
      } catch { /* compiled on first draw instead */ }
      (depth.material as THREE.Material).dispose();
      rt.dispose();
      c.hold = false;
      if (cancelled || ctx.current !== c || my !== seq) return; // a newer model took its place
      setDetail(kind);
      if (shown) { c.needs = true; return; } // the swap keeps the camera where the user put it
      shown = true;
      const f = fitBox(partBox(), VIEW_DIRS.iso);
      if (reducedMotion()) {
        c.camera.position.copy(f.position);
      } else {
        // enter from a wider, lower angle
        const off = f.position.clone().sub(f.target).applyAxisAngle(new THREE.Vector3(0, 1, 0), -0.7).multiplyScalar(1.35);
        off.y *= 0.55;
        c.camera.position.copy(f.target).add(off);
      }
      c.controls.target.copy(f.target);
      c.needs = true;
      setState("ready");
      if (!reducedMotion()) flyTo(f.target, f.position, 1100);
    };

    const replay = () => {
      // feature-recognition replay, once the faces are there
      const rv = revealRef.current;
      if (!rv || !rv.length || reducedMotion()) return;
      const stepMs = Math.max(45, Math.min(110, 1500 / rv.length));
      let i = 0;
      const next = () => {
        if (cancelled) return;
        if (i < rv.length) { setRevealAt(i); i++; window.setTimeout(next, stepMs); }
        else window.setTimeout(() => { if (!cancelled) setRevealAt(null); }, 650);
      };
      window.setTimeout(next, 420);
    };

    (async () => {
      const a = await api();
      const fullBuf = full
        ? a.getAsset(full, "binary", ctl.signal)
        : a.getFile(props.draftId, name!, "binary", ctl.signal);
      if (lod) {
        // the low-detail model shows unless the full one is already in
        void a.getAsset(lod, "binary", ctl.signal)
          .then((b) => parseGlb(b, 30, { signal: ctl.signal }))
          .then((p) => (fullIn ? undefined : install(p, "lod")))
          .catch(() => { /* the full model follows */ });
      }
      try {
        const p = await parseGlb(await fullBuf, 30, { signal: ctl.signal });
        if (cancelled) return;
        fullIn = true;
        await install(p, "full");
        if (!cancelled) replay();
      } catch (e) {
        if (cancelled || (e as Error)?.name === "AbortError") return;
        if (shown) setDegraded(String((e as Error).message ?? e));
        else { setErr(String((e as Error).message ?? e)); setState("error"); }
      }
    })();
    return () => { cancelled = true; ctl.abort(); };
  }, [props.draftId, props.glbName, props.glbUrl, props.lodUrl]); // eslint-disable-line react-hooks/exhaustive-deps

  // ---------- theme: model, edge, grid colours come from CSS tokens ----------
  useEffect(() => {
    const on = () => {
      const c = ctx.current;
      if (!c || !c.faces.size) return;
      c.edges.color.set(css("--edge", "#2a323c"));
      c.light();
      layoutStage(partBox());
      setThemeTick((n) => n + 1);
    };
    window.addEventListener("themechange", on);
    return () => window.removeEventListener("themechange", on);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // ---------- face colours: mode groups, reveal, highlight (eased) ----------
  const legendFaces = legendHover ? props.groups.find((g) => g.key === legendHover)?.faces ?? [] : [];
  const lit = legendFaces.length ? legendFaces : props.highlight;
  const groupsKey = props.groups.map((g) => {
    const f = g.faces;
    const sum = f.reduce((a, b) => a + b, 0);
    return `${g.key}:${g.color}:${f.length}:${f[0] ?? ""}:${f[f.length - 1] ?? ""}:${sum}`;
  }).join("|");
  const colorKey = `${lit.join(",")}|${props.colorMode}|${groupsKey}|${revealAt}|${themeTick}|${detail}`;
  useEffect(() => {
    const c = ctx.current;
    if (!c || state !== "ready") return;
    const base = new THREE.Color(css("--model", "#c3cad2"));
    const accent = new THREE.Color(css("--hl", "#f08c1a"));
    const faceColor = new Map<number, THREE.Color>();
    if (revealAt != null && props.reveal) {
      for (let i = 0; i <= revealAt && i < props.reveal.length; i++) {
        const col = new THREE.Color(props.reveal[i].color);
        for (const f of props.reveal[i].faces) faceColor.set(f, col);
      }
    } else if (props.colorMode !== "plain") {
      for (const g of props.groups) {
        const col = base.clone().lerp(new THREE.Color(g.color), 0.78);
        for (const f of g.faces) if (!faceColor.has(f)) faceColor.set(f, col);
      }
    }
    const set = new Set(lit);
    const dim = set.size > 0 ? 0.45 : 1;
    for (const fm of c.mats.values()) {
      const on = fm.face != null && set.has(fm.face);
      fm.from = fm.mat.color.clone();
      fm.fromO = fm.mat.opacity;
      fm.fromE = fm.mat.emissiveIntensity;
      const mode = fm.face != null ? faceColor.get(fm.face) : undefined;
      fm.to = on ? accent : mode ?? base;
      fm.toO = on || set.size === 0 ? 1 : dim;
      fm.toE = on ? 0.22 : mode && revealAt != null ? 0.18 : 0;
      fm.mat.emissive.copy(on ? accent : mode ?? new THREE.Color(0));
      fm.mat.metalness = mode && !on ? 0.18 : c.metalness;
      const nextTransparent = fm.toO < 1 || fm.fromO < 1;
      if (fm.mat.transparent !== nextTransparent) {
        fm.mat.transparent = nextTransparent;
        fm.mat.needsUpdate = true;
      }
      fm.mat.depthWrite = fm.toO === 1 && fm.fromO === 1;
    }
    let start = -1;
    c.anims.add((t) => {
      if (start < 0) start = t;
      const k = reducedMotion() ? 1 : Math.min(1, (t - start) / EASE_MS);
      for (const fm of c.mats.values()) {
        fm.mat.color.lerpColors(fm.from, fm.to, k);
        fm.mat.opacity = fm.fromO + (fm.toO - fm.fromO) * k;
        fm.mat.emissiveIntensity = fm.fromE + (fm.toE - fm.fromE) * k;
        if (k === 1) {
          const finalT = fm.toO < 1;
          if (fm.mat.transparent !== finalT) {
            fm.mat.transparent = finalT;
            fm.mat.needsUpdate = true;
          }
          fm.mat.depthWrite = fm.toO === 1;
        }
      }
      return k < 1;
    });
  }, [colorKey, state]); // eslint-disable-line react-hooks/exhaustive-deps

  // ---------- frame the selection ----------
  const fr = props.frame.join(",");
  const axisKey = props.frameAxis ? `${props.frameAxis.x},${props.frameAxis.y},${props.frameAxis.z}` : "";
  const setupKey = props.setup ? `${props.setup.axis.x},${props.setup.axis.y},${props.setup.axis.z}` : "";
  useEffect(() => {
    const c = ctx.current;
    if (!c || state !== "ready" || !props.frame.length || props.setup) return;
    const box = new THREE.Box3();
    for (const f of props.frame) for (const m of c.faces.get(f) ?? []) box.expandByObject(m);
    if (box.isEmpty()) return;
    // never zoom closer than about half the part, so context stays visible
    const part = partBox();
    const minR = part.getSize(new THREE.Vector3()).length() / 2.8;
    const s = box.getBoundingSphere(new THREE.Sphere());
    if (s.radius < minR) box.expandByScalar(minR - s.radius);
    const dir = c.camera.position.clone().sub(c.controls.target).normalize();
    const a = props.frameAxis;
    if (a) {
      // swing toward the feature's access direction, keeping some of the current angle
      const w = new THREE.Vector3(a.x, a.y, a.z).normalize().applyQuaternion(c.modelQuat).applyQuaternion(c.holder.quaternion);
      dir.multiplyScalar(0.55).addScaledVector(w, 0.85);
      if (Math.abs(dir.clone().normalize().y) > 0.97) dir.add(new THREE.Vector3(0.25, 0, 0.35));
      dir.normalize();
    }
    const f = fitBox(box, dir, 1.3);
    flyTo(f.target, f.position);
  }, [fr, axisKey, setupKey, state, detail]); // eslint-disable-line react-hooks/exhaustive-deps

  // ---------- setup pose: flip with a lift ----------
  useEffect(() => {
    const c = ctx.current;
    if (!c || state !== "ready") return;
    const q0 = c.holder.quaternion.clone();
    let q1 = new THREE.Quaternion();
    if (props.setup) {
      const a = props.setup.axis;
      // the features' access direction points up: the tool comes down onto them
      const world = new THREE.Vector3(a.x, a.y, a.z).normalize().applyQuaternion(c.modelQuat);
      q1 = new THREE.Quaternion().setFromUnitVectors(world, new THREE.Vector3(0, 1, 0));
    }
    // final box, to place the floor before the move ends
    c.holder.quaternion.copy(q1);
    const endBox = partBox();
    c.holder.quaternion.copy(q0);
    const size = endBox.getSize(new THREE.Vector3()).length();
    disposeGroup(c.arrow);
    let start = -1;
    const ms = reducedMotion() ? 1 : FLIP_MS;
    if (!q0.equals(q1)) {
      c.anims.add((t) => {
        if (start < 0) start = t;
        const k = Math.min(1, (t - start) / ms);
        c.holder.quaternion.slerpQuaternions(q0, q1, ease(k));
        c.holder.position.y = Math.sin(Math.PI * k) * size * 0.18;
        if (k === 1) { c.holder.position.y = 0; layoutStage(endBox); }
        return k < 1;
      });
    }
    if (props.setup) {
      const center = endBox.getCenter(new THREE.Vector3());
      const top = new THREE.Vector3(center.x, endBox.max.y + size * 0.5, center.z);
      const len = size * 0.4;
      const col = new THREE.Color(props.setup.color);
      const mat = new THREE.MeshStandardMaterial({ color: col, emissive: col, emissiveIntensity: 0.35, metalness: 0.1, roughness: 0.5, transparent: true, opacity: 0.92 });
      const shaft = new THREE.Mesh(new THREE.CylinderGeometry(len * 0.035, len * 0.035, len * 0.72, 20), mat);
      shaft.position.set(top.x, top.y - len * 0.36, top.z);
      const tip = new THREE.Mesh(new THREE.ConeGeometry(len * 0.11, len * 0.28, 28), mat);
      tip.rotation.x = Math.PI;
      tip.position.set(top.x, top.y - len * 0.86, top.z);
      for (const m of [shaft, tip]) m.raycast = () => {};
      c.arrow.add(shaft, tip);
      const f = fitBox(endBox.clone().expandByPoint(top), VIEW_DIRS.iso, 1.05);
      flyTo(f.target, f.position, ms + 120);
    } else if (!q0.equals(q1)) {
      const f = fitBox(endBox, VIEW_DIRS.iso);
      flyTo(f.target, f.position, ms);
    }
  }, [setupKey, state]); // eslint-disable-line react-hooks/exhaustive-deps

  // ---------- section plane (clipping attachment split from slider plane constant) ----------
  useEffect(() => {
    const c = ctx.current;
    if (!c || state !== "ready") return;
    c.sectionOn = sectionOn;
    const planes = sectionOn ? [c.section] : null;
    for (const fm of c.mats.values()) { fm.mat.clippingPlanes = planes; fm.mat.needsUpdate = true; }
    c.edges.clippingPlanes = planes;
    c.edges.needsUpdate = true;
    request();
  }, [sectionOn, state, detail]);

  useEffect(() => {
    const c = ctx.current;
    if (!c || state !== "ready" || !sectionOn) return;
    const box = partBox();
    if (box.isEmpty()) return;
    const n = { x: new THREE.Vector3(-1, 0, 0), y: new THREE.Vector3(0, -1, 0), z: new THREE.Vector3(0, 0, -1) }[sectionAxis];
    const lo = box.min[sectionAxis], hi = box.max[sectionAxis];
    const d = lo + (hi - lo) * sectionPos;
    if (!Number.isFinite(lo) || !Number.isFinite(hi) || !Number.isFinite(d)) return;
    c.section.set(n, d);
    request();
  }, [sectionOn, sectionAxis, sectionPos, state, detail]);

  // ---------- measure markers ----------
  useEffect(() => {
    const c = ctx.current;
    if (!c) return;
    disposeGroup(c.measure);
    if (measureOn && measurePts.length) {
      const box = partBox();
      const span = box.isEmpty() ? 10 : Math.max(box.getSize(new THREE.Vector3()).length(), 1e-3);
      const r = span / 160;
      const col = css("--accent-3d", "#2f7fd8");
      for (const m of measurePts) {
        const dot = new THREE.Mesh(new THREE.SphereGeometry(r, 16, 12), new THREE.MeshBasicMaterial({ color: col, depthTest: false }));
        dot.position.copy(m.p);
        dot.renderOrder = 10;
        c.measure.add(dot);
      }
      if (measurePts.length === 2) {
        const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints([measurePts[0].p, measurePts[1].p]),
          new THREE.LineBasicMaterial({ color: col, depthTest: false }));
        line.renderOrder = 10;
        c.measure.add(line);
      }
    }
    request();
  }, [measureOn, measurePts]);

  useEffect(() => { if (!measureOn) setMeasurePts([]); }, [measureOn]);

  const dist = measurePts.length === 2 ? measurePts[0].p.distanceTo(measurePts[1].p) : null;
  const delta = measurePts.length === 2 && ctx.current ? (() => {
    // report the delta in model axes (X/Y/Z of the part), not viewer axes
    const c = ctx.current;
    const inv = c.holder.quaternion.clone().multiply(c.modelQuat).invert();
    return measurePts[1].p.clone().sub(measurePts[0].p).applyQuaternion(inv);
  })() : null;
  const unitText = props.unitLabel ?? "mm";

  const revealing = revealAt != null && !!props.reveal;
  const rv = props.reveal ?? [];
  const legend = revealing ? null : props.colorMode !== "plain" ? props.groups : null;

  return (
    <div className={`viewer${revealing ? " revealing" : ""}`}>
      <div ref={host} className="viewer-canvas" />
      {state === "loading" && (
        <div className="viewer-skeleton" aria-label="Loading model">
          <div className="sk-cube"><i /><i /><i /></div>
          <span className="faint">Loading model</span>
        </div>
      )}
      {state === "none" && <div className="viewer-msg">No model for this draft.</div>}
      {state === "error" && <div className="viewer-msg">Model failed to load: {err}</div>}
      {state === "ready" && (
        <>
          <div className="viewer-hud">
            {props.facts && (
              <div className="facts-row">
                {props.facts.map((f) => <span key={f.l} className="fact"><b className="num">{f.v}</b>{f.l}</span>)}
              </div>
            )}
            <div className="viewer-tools">
              <div className="seg small" role="radiogroup" aria-label="Colour faces by">
                {(["plain", "setups", "features"] as const).map((m) => (
                  <button key={m} role="radio" aria-checked={props.colorMode === m} className={props.colorMode === m ? "on" : ""}
                    title={m === "plain" ? "Plain material (c cycles)" : m === "setups" ? "Colour faces by machining setup (c)" : "Colour faces by recognised feature (c)"}
                    onClick={() => props.onColorMode(m)}>
                    {m === "plain" ? "Material" : m === "setups" ? "Setups" : "Features"}
                  </button>
                ))}
              </div>
              <button className={`btn small tool${sectionOn ? " on" : ""}`} aria-pressed={sectionOn} title="Section plane" onClick={() => setSectionOn((v) => !v)}>
                <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M1.5 3.5L6 1l4.5 2.5v5L6 11 1.5 8.5z" stroke="currentColor" fill="none" strokeWidth="1.1" /><path d="M1.5 6.5L10.5 4" stroke="currentColor" strokeWidth="1.1" strokeDasharray="1.5 1" /></svg>
                Section
              </button>
              {sectionOn && (
                <span className="tool-group">
                  {(["x", "y", "z"] as const).map((a) => (
                    <button key={a} className={`btn small${sectionAxis === a ? " on" : ""}`} onClick={() => setSectionAxis(a)}>{a.toUpperCase()}</button>
                  ))}
                  <input type="range" min={0} max={1} step={0.005} value={sectionPos} aria-label="Section position"
                    onChange={(e) => setSectionPos(Number(e.target.value))} onKeyDown={(e) => e.stopPropagation()} />
                </span>
              )}
              <button className={`btn small tool${measureOn ? " on" : ""}`} aria-pressed={measureOn} title="Measure: click two faces" onClick={() => setMeasureOn((v) => !v)}>
                <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M1 8.5L8.5 1 11 3.5 3.5 11z" stroke="currentColor" fill="none" strokeWidth="1.1" /><path d="M3.5 6l1 1M5 4.5l1.5 1.5M6.5 3l1 1" stroke="currentColor" strokeWidth="1" /></svg>
                Measure
              </button>
            </div>
          </div>
          <ViewCube quat={camQuat} onView={(v) => setView(v)} />
          {revealing && (
            <div className="reveal-hud" aria-live="polite">
              <span className="rv-k">Features</span>
              <span className="rv-n num">{Math.min(revealAt! + 1, rv.length)}<span className="faint">/{rv.length}</span></span>
              <span className="rv-l" style={{ color: rv[revealAt!]?.color }}>{rv[revealAt!]?.label}</span>
            </div>
          )}
          {legend && legend.length > 0 && (
            <div className="legend" onMouseLeave={() => setLegendHover(null)}>
              {legend.map((g) => (
                <span key={g.key} className={`lg${legendHover === g.key ? " on" : ""}`} onMouseEnter={() => setLegendHover(g.key)}>
                  <i style={{ background: g.color }} />{g.label}{g.detail && <span className="faint"> {g.detail}</span>}
                </span>
              ))}
            </div>
          )}
        </>
      )}
      <div className="viewer-info">
        <span className="box">
          {props.setup ? <span className="setup-label"><i style={{ background: props.setup.color }} />{props.setup.label}</span>
            : measureOn ? (dist == null ? `Measure: click ${measurePts.length ? "the second" : "a"} face` : null)
              : props.label ?? <span className="faint">Hover or select a line to light its faces. Click a face to find its line.</span>}
          {measureOn && dist != null && delta && (
            <span className="num">
              {dist.toFixed(2)}<span className="unit"> {unitText}</span>
              <span className="faint"> · ΔX {Math.abs(delta.x).toFixed(2)} ΔY {Math.abs(delta.y).toFixed(2)} ΔZ {Math.abs(delta.z).toFixed(2)} · face_{measurePts[0].face} → face_{measurePts[1].face}</span>
            </span>
          )}
        </span>
        {hover != null && <span className="box num">face_{hover}</span>}
        {state === "ready" && detail === "lod" && !degraded && <span className="box faint">Loading full detail…</span>}
        {state === "ready" && degraded && <span className="box warn" title={degraded}>Preview only (full detail failed)</span>}
      </div>
    </div>
  );
}
