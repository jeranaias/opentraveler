// 3D work-instruction player: one step per op. Parts fitted earlier are grey, parts added
// at the step are coloured and fly in from the side away from what holds them, parts worked
// on again are amber. The fixtures and build surfaces active at the step are drawn (jigs
// see-through), the work is turned to the op's orientation (gravity is down the screen's
// floor grid) and the camera frames the work area. The card says what holds each new part.
// Item meshes are shared: each GLB is parsed once in a worker and instanced per occurrence.

import { useEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { RoomEnvironment } from "three/examples/jsm/environments/RoomEnvironment.js";
import { cssVar, isDark, reducedMotion } from "../components/theme";
import { parseGlb } from "../three/glbClient";
import { asmApi } from "./api";
import { limitLabel, opParts, stepView } from "./logic";
import type { AssemblyView, Scene } from "./types";

const NEW = ["#2f6fd6", "#e07b22", "#2e9e66", "#9b51c0", "#d63f59", "#1a9bb3"];
const AMBER = "#f0b232";
const FIXTURE = "#6b8cc0";
const FLY_MS = 900;

interface Props {
  view: AssemblyView;
  scene: Scene;
  seq: number | null;
  onStep: (seq: number) => void;
  /** compact: no step card (the Routing tab shows the op beside it) */
  compact?: boolean;
}

interface Ctx {
  renderer: THREE.WebGLRenderer;
  scene: THREE.Scene;
  camera: THREE.PerspectiveCamera;
  controls: OrbitControls;
  /** turned to the op's orientation (product frame -> shop frame) */
  work: THREE.Group;
  holder: THREE.Group;
  floor: THREE.Group;
  geoms: Map<string, THREE.BufferGeometry>;
  edges: Map<string, THREE.BufferGeometry>;
  anims: Set<(t: number) => boolean>;
  needs: boolean;
  raf: number;
  /** px on the left covered by the step card: the view centres in what is left */
  inset: number;
}

const CARD_W = 354;

function fitView(c: Ctx, w: number, h: number, card: boolean) {
  c.inset = card && w >= 2.2 * CARD_W ? CARD_W : 0;
  c.camera.aspect = w / h;
  if (c.inset) c.camera.setViewOffset(w, h, -c.inset / 2, 0, w, h);
  else c.camera.clearViewOffset();
  c.camera.updateProjectionMatrix();
}

function matrix(m: number[]): THREE.Matrix4 {
  const M = new THREE.Matrix4();
  M.set(m[0], m[1], m[2], m[3], m[4], m[5], m[6], m[7], m[8], m[9], m[10], m[11], m[12], m[13], m[14], m[15]);
  return M;
}

export function StepPlayer({ view, scene, seq, onStep, compact }: Props) {
  const compactRef = useRef(!!compact);
  compactRef.current = !!compact;
  const host = useRef<HTMLDivElement>(null);
  const ctx = useRef<Ctx | null>(null);
  const [loaded, setLoaded] = useState(0);
  const [missing, setMissing] = useState<string[]>([]);
  const [playing, setPlaying] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const ops = useMemo(() => [...view.operations].sort((a, b) => a.seq - b.seq), [view.operations]);
  const idx = Math.max(0, ops.findIndex((o) => o.seq === seq));
  const op = ops[idx];

  // ---------- renderer ----------
  useEffect(() => {
    const el = host.current!;
    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.toneMapping = THREE.NeutralToneMapping;
    el.appendChild(renderer.domElement);
    const sc = new THREE.Scene();
    const pmrem = new THREE.PMREMGenerator(renderer);
    sc.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
    sc.environmentIntensity = 0.85;
    pmrem.dispose();
    const key = new THREE.DirectionalLight("#ffffff", 1.4);
    key.position.set(1, -1.2, 2);
    sc.add(key, new THREE.HemisphereLight("#ffffff", "#7c8896", 0.4));
    const camera = new THREE.PerspectiveCamera(30, 1, 1, 100000);
    camera.up.set(0, 0, 1);
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.16;
    const work = new THREE.Group();
    const holder = new THREE.Group();
    const floor = new THREE.Group();
    work.add(holder);
    sc.add(work, floor);
    const c: Ctx = { renderer, scene: sc, camera, controls, work, holder, floor, geoms: new Map(), edges: new Map(), anims: new Set(), needs: true, raf: 0, inset: 0 };
    ctx.current = c;
    controls.addEventListener("change", () => { c.needs = true; });
    const loop = (t: number) => {
      c.raf = requestAnimationFrame(loop);
      for (const a of [...c.anims]) { if (!a(t)) c.anims.delete(a); c.needs = true; }
      if (controls.update()) c.needs = true;
      if (c.needs) { renderer.render(sc, camera); c.needs = false; }
    };
    c.raf = requestAnimationFrame(loop);
    const ro = new ResizeObserver(() => {
      const w = el.clientWidth, h = el.clientHeight;
      if (!w || !h) return;
      renderer.setSize(w, h);
      fitView(c, w, h, !compactRef.current);
      c.needs = true;
    });
    ro.observe(el);
    return () => {
      ro.disconnect();
      cancelAnimationFrame(c.raf);
      controls.dispose();
      renderer.dispose();
      for (const g of c.geoms.values()) g.dispose();
      for (const g of c.edges.values()) g.dispose();
      el.removeChild(renderer.domElement);
      ctx.current = null;
    };
  }, []);

  // ---------- meshes (once per item) ----------
  useEffect(() => {
    let off = false;
    (async () => {
      const c = ctx.current!;
      const a = await asmApi();
      const want = new Set<string>();
      for (const i of scene.instances) if (i.mesh) want.add(i.item);
      for (const [pn, f] of Object.entries(scene.fixtures)) if (f.mesh) want.add(pn);
      const miss: string[] = [];
      await Promise.all([...want].map(async (pn) => {
        if (c.geoms.has(pn)) return;
        try {
          // parsed (and its feature edges found) in the GLB worker, off the main thread
          const p = await parseGlb(await a.mesh(view.id, pn, scene.blobs?.[pn]), 28);
          const geos: THREE.BufferGeometry[] = [];
          const edges: THREE.BufferGeometry[] = [];
          const m4 = new THREE.Matrix4();
          for (const pm of p.meshes) {
            m4.fromArray(pm.matrix);
            const g = new THREE.BufferGeometry();
            g.setAttribute("position", new THREE.BufferAttribute(pm.position, 3));
            if (pm.index) g.setIndex(new THREE.BufferAttribute(pm.index, 1));
            geos.push(g.applyMatrix4(m4));
            if (pm.edges) {
              const e = new THREE.BufferGeometry();
              e.setAttribute("position", new THREE.BufferAttribute(pm.edges, 3));
              edges.push(e.applyMatrix4(m4));
            }
          }
          if (!geos.length) return;
          const geo = geos.length === 1 ? geos[0] : mergeGeoms(geos);
          geo.computeVertexNormals();
          c.geoms.set(pn, geo);
          c.edges.set(pn, edges.length === 1 ? edges[0] : edges.length ? mergeLines(edges) : new THREE.EdgesGeometry(geo, 28));
        } catch { miss.push(pn); }
      }));
      if (!off) { setMissing(miss); setLoaded((n) => n + 1); }
    })().catch((e) => setErr(String(e)));
    return () => { off = true; };
  }, [view.id, scene]);

  // ---------- step ----------
  const sv = useMemo(() => (op ? stepView(view, scene, op.seq) : null), [view, scene, op]);
  const lastOwner = useRef<string | null>(null);
  const lastOrient = useRef<string | null>(null);
  const lastBox = useRef<THREE.Box3 | null>(null);
  useEffect(() => {
    const c = ctx.current;
    if (!c || !sv || !loaded) return;
    c.anims.clear();
    c.holder.clear();
    const dark = isDark();
    const edgeCol = cssVar("--edge", dark ? "#c6cfdb" : "#2a323c");
    const grey = new THREE.MeshStandardMaterial({ color: dark ? "#8b95a3" : "#c9ced6", roughness: 0.65, metalness: 0.05 });
    const amber = new THREE.MeshStandardMaterial({ color: AMBER, roughness: 0.55 });
    const edgeMat = new THREE.LineBasicMaterial({ color: edgeCol, transparent: true, opacity: 0.45 });
    const lineColour = new Map<string, string>();
    const reduce = reducedMotion();
    const t0 = performance.now();
    for (const inst of scene.instances) {
      const state = sv.pieces.get(inst.id);
      if (!state) continue;
      const geo = c.geoms.get(inst.item);
      if (!geo) continue;
      let mat: THREE.Material = state === "worked" ? amber : grey;
      if (state === "new") {
        const col = lineColour.get(inst.line) ?? NEW[lineColour.size % NEW.length];
        lineColour.set(inst.line, col);
        mat = new THREE.MeshStandardMaterial({ color: col, roughness: 0.5, metalness: 0.05 });
      }
      const g = new THREE.Group();
      g.add(new THREE.Mesh(geo, mat));
      g.add(new THREE.LineSegments(c.edges.get(inst.item)!, edgeMat));
      g.matrixAutoUpdate = false;
      const M = matrix(inst.matrix);
      g.matrix.copy(M);
      c.holder.add(g);
      if (state === "new" && !reduce) {
        const off = new THREE.Vector3(...(inst.approach as [number, number, number]));
        const delay = (lineColour.size - 1) * 120;
        const set = (k: number) => {
          const e = 1 - Math.pow(1 - k, 3);
          g.matrix.copy(M);
          g.matrix.elements[12] += off.x * (1 - e);
          g.matrix.elements[13] += off.y * (1 - e);
          g.matrix.elements[14] += off.z * (1 - e);
        };
        set(0);
        c.anims.add((t) => { const k = Math.min(1, Math.max(0, (t - t0 - delay) / FLY_MS)); set(k); return k < 1; });
      }
    }
    // the fixtures and build surfaces active at the step
    const shown: { geo: THREE.BufferGeometry; M: THREE.Matrix4; surface?: boolean }[] = [];
    for (const f of sv.fixtures) {
      const fx = scene.fixtures[f];
      let geo = c.geoms.get(f);
      if (!geo && fx?.box_mm && fx.matrix) {
        const [x, y, z] = fx.box_mm;
        geo = new THREE.BoxGeometry(x, y, z).translate(0, 0, z / 2);
      }
      if (!geo) continue;
      const M = fx?.matrix ? matrix(fx.matrix) : new THREE.Matrix4();
      const surface = !!fx?.surface;
      const m = new THREE.Mesh(geo, new THREE.MeshStandardMaterial(surface
        ? { color: dark ? "#3a4656" : "#b9c3d0", roughness: 0.9, transparent: true, opacity: 0.85 }
        : { color: FIXTURE, transparent: true, opacity: 0.3, depthWrite: false }));
      m.matrixAutoUpdate = false;
      m.matrix.copy(M);
      c.holder.add(m);
      shown.push({ geo, M, surface });
    }
    for (const inst of scene.instances) {
      if (!sv.pieces.has(inst.id)) continue;
      const geo = c.geoms.get(inst.item);
      if (geo) shown.push({ geo, M: matrix(inst.matrix) });
    }
    // the op's orientation: turn the work (animated when it changes, as the shop turns it over)
    const r = sv.rotation;
    const R = new THREE.Matrix4().set(r[0], r[1], r[2], 0, r[3], r[4], r[5], 0, r[6], r[7], r[8], 0, 0, 0, 0, 1);
    const q1 = new THREE.Quaternion().setFromRotationMatrix(R);
    const turned = lastOrient.current != null && lastOrient.current !== sv.orientation;
    if (turned && !reduce) {
      const q0 = c.work.quaternion.clone(), ts = performance.now();
      c.anims.add((t) => { const k = Math.min(1, (t - ts) / 800); c.work.quaternion.slerpQuaternions(q0, q1, 1 - Math.pow(1 - k, 3)); return k < 1; });
    } else c.work.quaternion.copy(q1);
    lastOrient.current = sv.orientation;
    // the work area in the shop frame: the floor grid under it, and the camera on it
    // (a build surface sets the floor but is not framed: it is much bigger than the work)
    const box = new THREE.Box3(), all = new THREE.Box3();
    for (const { geo, M, surface } of shown) {
      if (!geo.boundingBox) geo.computeBoundingBox();
      const b = geo.boundingBox!.clone().applyMatrix4(new THREE.Matrix4().multiplyMatrices(R, M));
      all.union(b);
      if (!surface) box.union(b);
    }
    if (box.isEmpty()) box.copy(all);
    c.floor.clear();
    if (!box.isEmpty()) {
      const size = box.getSize(new THREE.Vector3());
      const span = Math.max(size.x, size.y) * 1.6 || 1000;
      const grid = new THREE.GridHelper(span, 16, dark ? "#4a5565" : "#b6bfcb", dark ? "#2c343f" : "#dde2e8");
      grid.rotation.x = Math.PI / 2;
      const ctr = box.getCenter(new THREE.Vector3());
      grid.position.set(ctr.x, ctr.y, all.min.z - 0.5);
      (grid.material as THREE.Material).transparent = true;
      (grid.material as THREE.Material).opacity = 0.55;
      c.floor.add(grid);
      const grown = !lastBox.current || !lastBox.current.clone().expandByScalar(size.length() * 0.08).containsBox(box);
      if (lastOwner.current !== sv.owner || turned || grown) {
        const first = lastOwner.current == null;
        lastOwner.current = sv.owner;
        lastBox.current = box.clone();
        frame(c, box, !reduce && !first);
      }
    }
    c.needs = true;
  }, [sv, loaded, scene, view]);

  // ---------- play ----------
  useEffect(() => {
    if (!playing) return;
    const t = window.setTimeout(() => {
      if (idx + 1 < ops.length) onStep(ops[idx + 1].seq);
      else setPlaying(false);
    }, FLY_MS + 1500);
    return () => window.clearTimeout(t);
  }, [playing, idx, ops, onStep]);

  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement)?.closest("input,textarea,select")) return;
      if (e.key === "ArrowRight" && idx + 1 < ops.length) onStep(ops[idx + 1].seq);
      if (e.key === "ArrowLeft" && idx > 0) onStep(ops[idx - 1].seq);
    };
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  }, [idx, ops, onStep]);

  const byLine = new Map(view.mbom.lines.map((l) => [l.id, l]));
  const wc = view.shop_work_centers.find((w) => w.id === op?.work_center_id);
  const parts = op ? opParts(op, view) : 0;

  return (
    <div className="sp">
      <div className="sp-canvas" ref={host} />
      {!loaded && <div className="viewer-msg">Loading parts…</div>}
      {err && <div className="viewer-msg err">{err}</div>}
      {op && !compact && (
        <div className="sp-card">
          <div className="sp-k">Step {idx + 1} of {ops.length} · Op {op.seq}</div>
          <div className="sp-t">{op.title}</div>
          <div className="sp-meta">
            <span className="rchip">{wc ? wc.name : op.work_center_id || "no work centre"}</span>
            {op.partner && <span className="rchip">{op.partner}</span>}
            {parts > 0 && <span className="rchip">{parts} part{parts === 1 ? "" : "s"}</span>}
          </div>
          {op.text && <div className="sp-text">{op.text}</div>}
          {op.callouts.map((c, i) => <div key={i} className="sp-call">{c}</div>)}
          {sv && (sv.orientation !== "upright" || op.kind === "flip") && (
            <div className="sp-orient" title="How the work sits for this op: support is judged against gravity in it">
              <svg width="11" height="11" viewBox="0 0 11 11" aria-hidden="true"><path d="M5.5 1v8M2.5 6.5l3 3 3-3" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" /></svg>
              {op.kind === "flip" ? `Turn to: ${sv.orientationLabel}` : sv.orientationLabel}
            </div>
          )}
          {sv && sv.fixtures.length > 0 && <div className="sp-fx">{sv.restsOn.length ? "Rests on" : "Fixture"}: {(sv.restsOn.length ? sv.restsOn : sv.fixtures.map((f) => view.mbom.items[f]?.description || f)).join(", ")}</div>}
          {op.consumes.length > 0 && (
            <ul className="sp-parts">
              {op.consumes.map((c) => {
                const ln = byLine.get(c.line);
                const it = ln ? view.mbom.items[ln.child] : undefined;
                const by = sv?.supportedBy[c.line];
                const bad = sv?.unsupported[c.line];
                return (
                  <li key={c.line}><span className="num find">{ln?.find}</span>
                    <span className="sp-pn">{it?.description || ln?.child}
                      {by && <span className="sp-on faint">{by[0]?.startsWith("held") ? by.join(", ") : `on ${by.join(", ")}`}</span>}
                      {bad && <span className="sp-on bad" title={bad}>nothing holds it yet</span>}
                    </span>
                    <span className="faint num">{c.qty} {ln?.unit}</span></li>
                );
              })}
            </ul>
          )}
          {op.inspection.length > 0 && (
            <div className="sp-ips">{op.inspection.map((ip) => <div key={ip.id}><b className="num">{ip.id}</b> {ip.characteristic} <span className="faint">[{limitLabel(ip)}]</span></div>)}</div>
          )}
        </div>
      )}
      {missing.length > 0 && <div className="sp-missing faint" title={missing.join(", ")}>{missing.length} item{missing.length > 1 ? "s" : ""} without a model</div>}
      <div className="sp-bar">
        <button className="btn small icon tool" title="First step" disabled={idx === 0} onClick={() => onStep(ops[0].seq)}>
          <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M2.5 2v8M10 2.5L5 6l5 3.5z" fill="currentColor" stroke="currentColor" strokeWidth="1" strokeLinejoin="round" /></svg>
        </button>
        <button className="btn small icon tool" title="Previous step (←)" disabled={idx === 0} onClick={() => onStep(ops[idx - 1].seq)}>
          <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M7.5 2.5L4 6l3.5 3.5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>
        </button>
        <button className={`btn small tool${playing ? " on" : ""}`} title="Play the whole build" onClick={() => {
          if (!playing && idx === ops.length - 1) onStep(ops[0].seq);
          setPlaying((p) => !p);
        }}>
          {playing
            ? <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M3.5 2.5v7M8.5 2.5v7" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" /></svg>
            : <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M3.5 2.2v7.6L10 6z" fill="currentColor" /></svg>}
          {playing ? "Pause" : "Play build"}
        </button>
        <button className="btn small icon tool" title="Next step (→)" disabled={idx >= ops.length - 1} onClick={() => onStep(ops[idx + 1].seq)}>
          <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M4.5 2.5L8 6l-3.5 3.5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>
        </button>
        <div className="sp-dots" role="tablist" aria-label="Steps">
          {ops.map((o, i) => (
            <button key={o.seq} role="tab" aria-selected={i === idx} title={`Op ${o.seq}: ${o.title}`}
              className={`sp-dot k-${o.kind}${i === idx ? " cur" : ""}${i < idx ? " past" : ""}`} onClick={() => onStep(o.seq)} />
          ))}
        </div>
      </div>
    </div>
  );
}

function frame(c: Ctx, box: THREE.Box3, animate: boolean) {
  const centre = box.getCenter(new THREE.Vector3());
  const r = box.getSize(new THREE.Vector3()).length() / 2 || 100;
  const vfov = (c.camera.fov * Math.PI) / 180;
  const w = c.renderer.domElement.clientWidth || 1;
  // the step card covers the left: fit the part in the width beside it
  const hfov = 2 * Math.atan(Math.tan(vfov / 2) * c.camera.aspect * Math.max(0.3, (w - c.inset) / w));
  const dist = r / Math.sin(Math.min(vfov, hfov) / 2) * 1.18;
  const dir = new THREE.Vector3(1, -1.25, 0.95).normalize();
  const to = centre.clone().add(dir.multiplyScalar(dist));
  c.camera.near = Math.max(0.5, dist / 200);
  c.camera.far = dist * 20;
  c.camera.updateProjectionMatrix();
  if (!animate) {
    c.camera.position.copy(to);
    c.controls.target.copy(centre);
    c.controls.update();
    return;
  }
  const p0 = c.camera.position.clone(), t0c = c.controls.target.clone(), s = performance.now();
  c.anims.add((t) => {
    const k = Math.min(1, (t - s) / 600), e = 1 - Math.pow(1 - k, 3);
    c.camera.position.lerpVectors(p0, to, e);
    c.controls.target.lerpVectors(t0c, centre, e);
    return k < 1;
  });
}

function mergeLines(geos: THREE.BufferGeometry[]): THREE.BufferGeometry {
  const parts = geos.map((g) => g.getAttribute("position").array as Float32Array);
  const out = new Float32Array(parts.reduce((n, a) => n + a.length, 0));
  let o = 0;
  for (const a of parts) { out.set(a, o); o += a.length; }
  const g = new THREE.BufferGeometry();
  g.setAttribute("position", new THREE.BufferAttribute(out, 3));
  return g;
}

function mergeGeoms(geos: THREE.BufferGeometry[]): THREE.BufferGeometry {
  const pos: number[] = [];
  for (const g0 of geos) {
    const g = g0.index ? g0.toNonIndexed() : g0;
    const a = g.getAttribute("position");
    for (let i = 0; i < a.count; i++) pos.push(a.getX(i), a.getY(i), a.getZ(i));
  }
  const out = new THREE.BufferGeometry();
  out.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
  return out;
}
