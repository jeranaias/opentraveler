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
import { dialogOpen } from "../components/Dialog";
import { parseGlb } from "../three/glbClient";
import { asmApi } from "./api";
import { DEFAULT_DIR, deltaFixtures, easeOutQuad, isClashWaived, limitLabel, opParts, resolveMoveLeader, stepAnimTiming, stepCamera, stepView, TURN_MS, waiversForOp } from "./logic";
import type { AssemblyView, Scene } from "./types";

const NEW = ["#2f6fd6", "#e07b22", "#2e9e66", "#9b51c0", "#d63f59", "#1a9bb3"];
const AMBER = "#f0b232";
const FIXTURE = "#6b8cc0";

/** World-frame waypoints -> product frame (the work group is turned by R: world = R * product). */
function toProduct(r: number[], p: number[]): THREE.Vector3 {
  return new THREE.Vector3(r[0] * p[0] + r[3] * p[1] + r[6] * p[2], r[1] * p[0] + r[4] * p[1] + r[7] * p[2],
    r[2] * p[0] + r[5] * p[1] + r[8] * p[2]);
}

/** The point at share k (0..1) of the move along a polyline. */
function along(pts: THREE.Vector3[], k: number): THREE.Vector3 {
  if (pts.length === 0) return new THREE.Vector3();
  if (pts.length === 1) return pts[0].clone();
  const seg = pts.slice(1).map((p, i) => p.distanceTo(pts[i]));
  const total = seg.reduce((a, b) => a + b, 0) || 1;
  let left = k * total;
  for (let i = 0; i < seg.length; i++) {
    if (left <= seg[i] || i === seg.length - 1) return pts[i].clone().lerp(pts[i + 1], seg[i] ? Math.min(1, left / seg[i]) : 1);
    left -= seg[i];
  }
  return pts[pts.length - 1].clone();
}

/** The camera side for a step: the one it gives, else the side most parts come in from, else the default. */

interface Props {
  view: AssemblyView;
  scene: Scene;
  seq: number | null;
  onStep: (seq: number) => void;
  /** compact: no step card (the Routing tab shows the op beside it) */
  compact?: boolean;
  /** dwell time (ms) after all step animations finish in "Play build" mode (default 600) */
  playDwellMs?: number;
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

export function StepPlayer({ view, scene, seq, onStep, compact, playDwellMs = 600 }: Props) {
  const compactRef = useRef(!!compact);
  compactRef.current = !!compact;
  const wrapRef = useRef<HTMLDivElement>(null);
  const host = useRef<HTMLDivElement>(null);
  const ctx = useRef<Ctx | null>(null);
  const geomKeys = useRef<Map<string, string>>(new Map());
  const [loaded, setLoaded] = useState(0);
  const [missing, setMissing] = useState<string[]>([]);
  const [playing, setPlaying] = useState(false);
  const [replay, setReplay] = useState(0);
  const [err, setErr] = useState<string | null>(null);
  const ops = useMemo(() => [...view.operations].sort((a, b) => a.seq - b.seq), [view.operations]);
  const matchedIdx = seq == null ? -1 : ops.findIndex((o) => o.seq === seq);
  const stepMissing = ops.length === 0 || (seq != null && matchedIdx < 0);
  const idx = Math.max(0, matchedIdx);
  const op = ops[idx];

  useEffect(() => {
    if (ops.length > 0 && matchedIdx < 0) onStep(ops[0].seq);
  }, [ops, matchedIdx, onStep]);

  // ---------- renderer ----------
  useEffect(() => {
    const el = host.current!;
    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.toneMapping = THREE.NeutralToneMapping;
    el.appendChild(renderer.domElement);
    const sc = new THREE.Scene();
    const pmrem = new THREE.PMREMGenerator(renderer);
    const roomEnv = new RoomEnvironment();
    const envRt = pmrem.fromScene(roomEnv, 0.04);
    sc.environment = envRt.texture;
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
      c.anims.clear();
      c.holder.clear();
      c.floor.clear();
      sc.environment?.dispose();
      envRt.dispose();
      roomEnv.traverse((obj) => {
        const m = obj as THREE.Mesh;
        m.geometry?.dispose?.();
        if (Array.isArray(m.material)) m.material.forEach((mat) => mat.dispose());
        else m.material?.dispose?.();
      });
      (roomEnv as unknown as { dispose?: () => void }).dispose?.();
      controls.dispose();
      for (const g of c.geoms.values()) g.dispose();
      for (const g of c.edges.values()) g.dispose();
      c.geoms.clear();
      c.edges.clear();
      geomKeys.current.clear();
      renderer.dispose();
      renderer.forceContextLoss();
      if (renderer.domElement.parentElement === el) el.removeChild(renderer.domElement);
      ctx.current = null;
    };
  }, []);

  // ---------- meshes (once per item) ----------
  useEffect(() => {
    let off = false;
    const c = ctx.current;
    if (!c) return;
    setLoaded(0);
    setErr(null);
    setMissing([]);
    (async () => {
      const a = await asmApi();
      const want = new Set<string>();
      for (const i of scene.instances) if (i.mesh) want.add(i.item);
      for (const [pn, f] of Object.entries(scene.fixtures)) if (f.mesh) want.add(pn);
      for (const [pn, prevKey] of [...geomKeys.current.entries()]) {
        const nextKey = want.has(pn) ? `${view.id}:${pn}:${scene.blobs?.[pn] ?? ""}` : null;
        if (nextKey !== prevKey) {
          c.geoms.get(pn)?.dispose();
          c.edges.get(pn)?.dispose();
          c.geoms.delete(pn);
          c.edges.delete(pn);
          geomKeys.current.delete(pn);
        }
      }
      const miss: string[] = [];
      await Promise.all([...want].map(async (pn) => {
        if (off || ctx.current !== c) return;
        const key = `${view.id}:${pn}:${scene.blobs?.[pn] ?? ""}`;
        if (c.geoms.has(pn) && geomKeys.current.get(pn) === key) return;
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
          if (off || ctx.current !== c || !geos.length) {
            geos.forEach((g) => g.dispose());
            edges.forEach((g) => g.dispose());
            return;
          }
          const geo = geos.length === 1 ? geos[0] : mergeGeoms(geos);
          if (geos.length > 1) geos.forEach((g) => g.dispose());
          geo.computeVertexNormals();
          const edgeGeo = edges.length === 1 ? edges[0] : edges.length ? mergeLines(edges) : new THREE.EdgesGeometry(geo, 28);
          if (edges.length > 1) edges.forEach((g) => g.dispose());
          c.geoms.get(pn)?.dispose();
          c.edges.get(pn)?.dispose();
          c.geoms.set(pn, geo);
          c.edges.set(pn, edgeGeo);
          geomKeys.current.set(pn, key);
        } catch { miss.push(pn); }
      }));
      if (!off && ctx.current === c) { setMissing(miss); setLoaded((n) => n + 1); }
    })().catch((e) => { if (!off && ctx.current === c) setErr(String(e)); });
    return () => { off = true; };
  }, [view.id, scene]);

  // ---------- step ----------
  const sv = useMemo(() => (op ? stepView(view, scene, op.seq) : null), [view, scene, op]);
  const lastOwner = useRef<string | null>(null);
  const lastOrient = useRef<string | null>(null);
  const lastBox = useRef<THREE.Box3 | null>(null);
  const lastDir = useRef<string>("");
  useEffect(() => {
    const c = ctx.current;
    if (!c || !sv || !loaded) return;
    const stepGeos: THREE.BufferGeometry[] = [];
    const stepMats: THREE.Material[] = [];
    const trackGeo = <T extends THREE.BufferGeometry>(g: T): T => { stepGeos.push(g); return g; };
    const trackMat = <T extends THREE.Material>(m: T): T => { stepMats.push(m); return m; };
    c.anims.clear();
    c.holder.clear();
    const dark = isDark();
    const edgeCol = cssVar("--edge", dark ? "#c6cfdb" : "#2a323c");
    const grey = trackMat(new THREE.MeshStandardMaterial({ color: dark ? "#8b95a3" : "#c9ced6", roughness: 0.65, metalness: 0.05 }));
    const amber = trackMat(new THREE.MeshStandardMaterial({ color: AMBER, roughness: 0.55 }));
    const edgeMat = trackMat(new THREE.LineBasicMaterial({ color: edgeCol, transparent: true, opacity: 0.45 }));
    const lineColour = new Map<string, string>();
    const reduce = reducedMotion();
    const t0 = performance.now();
    const st = scene.steps?.[String(sv.seq)];
    const r = sv.rotation;
    const errCol = cssVar("--err", dark ? "#f08a80" : "#b4362c");
    const red = trackMat(new THREE.MeshStandardMaterial({ color: errCol, roughness: 0.5, emissive: errCol, emissiveIntensity: 0.25 }));
    const locCol = cssVar("--accent", dark ? "#5ea2ff" : "#2f6fd6");
    // collision on: parts that overlap, and what a blocked part hits, are red; a blocked part stops where it hits
    const curOp = view.operations.find((o) => o.seq === sv.seq);
    const consumedNow = new Set((curOp?.consumes ?? []).map((x) => x.line));
    const redKeys = new Set<string>();
    const stopAt = new Map<string, number>();
    for (const cl of st?.clashes ?? []) {
      if (cl.allowed) continue;
      redKeys.add(cl.b);
      if (cl.kind === "path") {
        stopAt.set(cl.a, cl.fraction ?? 0);
        redKeys.add(cl.a);
      } else {
        redKeys.add(cl.a);
        // Also key by consumed line segment so move_with followers of an overlapping leader turn red too
        for (const seg of cl.a.split("/").map((s) => s.split("#")[0])) {
          if (consumedNow.has(seg)) redKeys.add(seg);
        }
      }
    }
    // the parts go in one move at a time, in the op's order (the order the insertion check swept them);
    // lines that move with another go in with it. Orientation turns finish before move 0 starts, and
    // fixtures_after_insert stay hidden until all moves finish seating.
    const turned = lastOrient.current != null && lastOrient.current !== sv.orientation;
    const moves: string[] = [];
    for (const cn of curOp?.consumes ?? []) {
      const lead = curOp?.move_with?.[cn.line] ?? cn.line;
      if (!moves.includes(lead)) moves.push(lead);
    }
    const moveOf = (key: string) => Math.max(0, moves.indexOf(curOp?.move_with?.[key] ?? key));
    const timing = stepAnimTiming(moves.length, turned, reduce);
    const afterInsertSet = new Set(sv.fixturesAfterInsert);
    const locBy = new Set<string>(Object.values(st?.locate ?? {}).flatMap((l) => l.by));
    for (const inst of scene.instances) {
      const state = sv.pieces.get(inst.id);
      if (!state) continue;
      const geo = c.geoms.get(inst.item);
      if (!geo) continue;
      let mat: THREE.Material = state === "worked" ? amber : grey;
      const segs = inst.id.split("/").map((s) => s.split("#")[0]);
      // Resolve move_with leader so followers inherit leader's path, stopAt fraction, and red state
      const mv = resolveMoveLeader(inst.id, inst.line, consumedNow, curOp?.move_with, st?.paths, stopAt, redKeys);
      const { colKey, pathKey } = mv;
      if (state === "new") {
        const col = lineColour.get(mv.leadKey) ?? NEW[lineColour.size % NEW.length];
        lineColour.set(mv.leadKey, col);
        mat = trackMat(new THREE.MeshStandardMaterial({ color: col, roughness: 0.5, metalness: 0.05 }));
      } else if (segs.some((x) => locBy.has(x))) {
        // carries the locating feature of a part going in now
        mat = trackMat(new THREE.MeshStandardMaterial({ color: dark ? "#8b95a3" : "#c9ced6", roughness: 0.6, emissive: locCol, emissiveIntensity: 0.35 }));
      }
      if (mv.isRed) mat = red;
      const g = new THREE.Group();
      g.add(new THREE.Mesh(geo, mat));
      const edgeGeo = c.edges.get(inst.item);
      if (edgeGeo) g.add(new THREE.LineSegments(edgeGeo, edgeMat));
      g.matrixAutoUpdate = false;
      const M = matrix(inst.matrix);
      g.matrix.copy(M);
      c.holder.add(g);
      if (state === "new") {
        // along its real path from staging (or the plain approach offset when there is none); a blocked
        // part (and any move_with follower) stops where the leader hits and stays there, red
        const rawPts = pathKey ? st?.paths?.[pathKey] : undefined;
        const approach = inst.approach ?? [0, 0, 0];
        const pts = rawPts?.length ? rawPts.map((p) => toProduct(r, p))
          : [new THREE.Vector3(approach[0] ?? 0, approach[1] ?? 0, approach[2] ?? 0), new THREE.Vector3()];
        const end = mv.blocked ? Math.min(1, Math.max(0, mv.stopFraction ?? 1)) : 1;
        const delay = timing.moveStartMs(moveOf(colKey));
        const set = (k: number) => {
          const e = easeOutQuad(k);
          const o = along(pts, e * end);
          g.matrix.copy(M);
          g.matrix.elements[12] += o.x;
          g.matrix.elements[13] += o.y;
          g.matrix.elements[14] += o.z;
        };
        set(reduce ? 1 : 0);
        if (!reduce) {
          // not on the bench until its turn: nothing hovers in the way of the moves before it
          g.visible = delay === 0;
          c.anims.add((t) => {
            const k = Math.min(1, Math.max(0, (t - t0 - delay) / timing.moveDurationMs));
            g.visible = t - t0 >= delay;
            set(k);
            return k < 1;
          });
        }
      }
    }
    // the fixtures and build surfaces active at the step
    const shown: { geo: THREE.BufferGeometry; M: THREE.Matrix4; surface?: boolean }[] = [];
    for (const f of sv.fixtures) {
      const fx = scene.fixtures[f];
      let geo = c.geoms.get(f);
      if (!geo && fx?.box_mm && fx.matrix) {
        const [x, y, z] = fx.box_mm;
        geo = trackGeo(new THREE.BoxGeometry(x, y, z).translate(0, 0, z / 2));
      }
      if (!geo) continue;
      const M = fx?.matrix ? matrix(fx.matrix) : new THREE.Matrix4();
      const surface = !!fx?.surface;
      const hit = redKeys.has(`fx:${f}`), loc = locBy.has(`fx:${f}`);
      const m = new THREE.Mesh(geo, hit ? red : trackMat(new THREE.MeshStandardMaterial(surface
        ? { color: dark ? "#3a4656" : "#b9c3d0", roughness: 0.9, transparent: true, opacity: 0.85, ...(loc ? { emissive: locCol, emissiveIntensity: 0.3 } : {}) }
        : { color: loc ? locCol : FIXTURE, transparent: true, opacity: loc ? 0.5 : 0.3, depthWrite: false })));
      m.matrixAutoUpdate = false;
      m.matrix.copy(M);
      if (afterInsertSet.has(f) && !reduce && moves.length > 0) {
        // Post-insertion clamps/cauls/push-rods appear only after all parts finish seating
        m.visible = false;
        c.anims.add((t) => {
          if (t - t0 >= timing.insertDoneMs) {
            m.visible = true;
            return false;
          }
          m.visible = false;
          return true;
        });
      }
      c.holder.add(m);
      shown.push({ geo, M, surface });
    }
    for (const inst of scene.instances) {
      if (!sv.pieces.has(inst.id)) continue;
      const geo = c.geoms.get(inst.item);
      if (geo) shown.push({ geo, M: matrix(inst.matrix) });
    }
    // the locating features' points (product frame), and where a clash is
    const dot = (p: number[], col: string, rad: number) => {
      const s = new THREE.Mesh(
        trackGeo(new THREE.SphereGeometry(rad, 16, 12)),
        trackMat(new THREE.MeshBasicMaterial({ color: col, depthTest: false, transparent: true, opacity: 0.9 })),
      );
      s.position.set(p[0], p[1], p[2]);
      s.renderOrder = 10;
      c.holder.add(s);
    };
    const markR = Math.max(3, (scene.size_mm || 1000) / 250);
    for (const l of Object.values(st?.locate ?? {})) for (const p of l.at_mm) dot(p, locCol, markR);
    for (const cl of st?.clashes ?? []) if (cl.at && !cl.allowed) dot(cl.at, errCol, markR * 1.2);
    // the op's orientation: turn the work (animated when it changes, as the shop turns it over)
    const R = new THREE.Matrix4().set(r[0], r[1], r[2], 0, r[3], r[4], r[5], 0, r[6], r[7], r[8], 0, 0, 0, 0, 1);
    const q1 = new THREE.Quaternion().setFromRotationMatrix(R);
    if (turned && !reduce) {
      const q0 = c.work.quaternion.clone();
      c.anims.add((t) => { const k = Math.min(1, (t - t0) / TURN_MS); c.work.quaternion.slerpQuaternions(q0, q1, 1 - Math.pow(1 - k, 3)); return k < 1; });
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
      trackGeo(grid.geometry);
      if (Array.isArray(grid.material)) grid.material.forEach(trackMat);
      else trackMat(grid.material);
      grid.rotation.x = Math.PI / 2;
      const ctr = box.getCenter(new THREE.Vector3());
      grid.position.set(ctr.x, ctr.y, all.min.z - 0.5);
      (grid.material as THREE.Material).transparent = true;
      (grid.material as THREE.Material).opacity = 0.55;
      c.floor.add(grid);
      const grown = !lastBox.current || !lastBox.current.clone().expandByScalar(size.length() * 0.08).containsBox(box);
      const dir = stepCamera(st);
      const side = dir.join(",") !== lastDir.current;
      if (lastOwner.current !== sv.owner || turned || grown || side) {
        const first = lastOwner.current == null;
        lastOwner.current = sv.owner;
        lastBox.current = box.clone();
        lastDir.current = dir.join(",");
        frame(c, box, !reduce && !first, dir);
      }
    }
    c.needs = true;
    return () => {
      c.anims.clear();
      c.holder.clear();
      c.floor.clear();
      for (const g of stepGeos) g.dispose();
      for (const m of stepMats) m.dispose();
    };
  }, [sv, loaded, scene, view, replay]);

  // ---------- play ----------
  useEffect(() => {
    if (!playing || !loaded) return;
    let rafId = 0;
    let timer: number | undefined;
    let cancelled = false;
    let settledFrames = 0;
    const dwell = Math.max(0, playDwellMs);

    const check = () => {
      if (cancelled) return;
      const c = ctx.current;
      // Wait for at least two animation frames so step animations have been queued, then
      // wait until c.anims.size === 0 before starting the post-animation dwell timer.
      if (!c || c.anims.size > 0 || settledFrames < 2) {
        settledFrames = c && c.anims.size === 0 ? settledFrames + 1 : 0;
        if (timer !== undefined) { window.clearTimeout(timer); timer = undefined; }
        rafId = requestAnimationFrame(check);
        return;
      }
      if (timer === undefined) {
        timer = window.setTimeout(() => {
          if (cancelled) return;
          if (ctx.current && ctx.current.anims.size > 0) {
            timer = undefined;
            rafId = requestAnimationFrame(check);
            return;
          }
          if (idx + 1 < ops.length) onStep(ops[idx + 1].seq);
          else setPlaying(false);
        }, dwell);
      }
    };
    rafId = requestAnimationFrame(check);
    return () => {
      cancelled = true;
      cancelAnimationFrame(rafId);
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [playing, loaded, idx, ops, onStep, playDwellMs]);

  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const on = (e: KeyboardEvent) => {
      if (dialogOpen() || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return;
      if ((e.target as HTMLElement)?.closest("input,textarea,select")) return;
      if (e.key === "ArrowRight" && idx + 1 < ops.length) { e.preventDefault(); onStep(ops[idx + 1].seq); }
      if (e.key === "ArrowLeft" && idx > 0) { e.preventDefault(); onStep(ops[idx - 1].seq); }
    };
    el.addEventListener("keydown", on);
    return () => el.removeEventListener("keydown", on);
  }, [idx, ops, onStep]);

  const byLine = new Map(view.mbom.lines.map((l) => [l.id, l]));
  const wc = view.shop_work_centers.find((w) => w.id === op?.work_center_id);
  const parts = op ? opParts(op, view) : 0;
  const stp = op ? scene.steps?.[String(op.seq)] : undefined;
  const clashes = (stp?.clashes ?? []).filter((c) => !c.allowed);
  const opWaivers = useMemo(() => (op ? waiversForOp(view, op.seq) : []), [view, op]);
  const unwaivedClashes = useMemo(() => clashes.filter((c) => !isClashWaived(c, opWaivers)), [clashes, opWaivers]);
  const waivedClashes = useMemo(() => clashes.filter((c) => isClashWaived(c, opWaivers)), [clashes, opWaivers]);
  const fxDelta = useMemo(() => (op ? deltaFixtures(view, scene, op.seq) : null), [view, scene, op]);
  const fxLabel = (pn: string) => view.mbom.items[pn]?.description || pn;
  const methodRows = useMemo(() => {
    if (!stp?.method?.length) return [];
    const out: [string, string][] = [];
    const seen = new Set<string>();
    const normText = (op?.text ?? "").trim().toLowerCase();
    for (const [k, val] of stp.method) {
      const kl = k.trim().toLowerCase();
      const vl = val.trim().toLowerCase();
      if (!vl) continue;
      if (kl === "notes" && normText && (vl === normText || normText.includes(vl))) continue;
      if (kl === "notes" && out.some(([ek]) => ek.trim().toLowerCase() === "notes")) continue;
      const sig = `${kl}::${vl}`;
      if (seen.has(sig)) continue;
      seen.add(sig);
      out.push([k, val]);
    }
    return out;
  }, [stp, op]);

  return (
    <div className="sp" ref={wrapRef} tabIndex={0}>
      <div className="sp-canvas" ref={host} />
      {!loaded && <div className="viewer-msg">Loading parts…</div>}
      {err && <div className="viewer-msg err">{err}</div>}
      {!err && stepMissing && <div className="viewer-msg err">{ops.length === 0 ? "No operations in routing" : `Step Op ${seq} not found`}</div>}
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
          {opWaivers.map((w) => (
            <div key={w.id} className="sp-waiver" role="note">
              <b>Waiver {w.id} ({w.gate}{(w.part_ref ?? w.ref) ? ` · ${w.part_ref ?? w.ref}` : ""}):</b> {w.reason}{" "}
              <span className="faint">— {w.by}{w.role ? ` (${w.role})` : ""}</span>
            </div>
          ))}
          {sv && (
            <div className={`sp-orient${sv.orientation !== "upright" || op.kind === "flip" ? " turned" : ""}`}
              title="How the work sits for this op: support is judged against gravity in it">
              <svg width="11" height="11" viewBox="0 0 11 11" aria-hidden="true"><path d="M5.5 1v8M2.5 6.5l3 3 3-3" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" /></svg>
              {op.kind === "flip" ? `Turn to: ${sv.orientationLabel}` : `Orientation: ${sv.orientationLabel}`}
            </div>
          )}
          {sv && sv.restsOn.length > 0 && (
            <div className="sp-fx">Rests on: {sv.restsOn.join(", ")}</div>
          )}
          {fxDelta && (fxDelta.added.length > 0 || fxDelta.removed.length > 0) && (
            <div className="sp-fx-delta">
              {fxDelta.added.length > 0 && <div className="sp-fx-add"><b>Added fixtures:</b> {fxDelta.added.map(fxLabel).join(", ")}</div>}
              {fxDelta.removed.length > 0 && <div className="sp-fx-rem"><b>Removed fixtures:</b> {fxDelta.removed.map(fxLabel).join(", ")}</div>}
            </div>
          )}
          {sv && sv.fixtures.length > 0 && (
            <details className="sp-fx-drawer">
              <summary>Active fixtures ({sv.fixtures.length})</summary>
              <ul>
                {sv.fixtures.map((f) => <li key={f}><span className="num">{f}</span> {view.mbom.items[f]?.description ? `— ${view.mbom.items[f].description}` : ""}</li>)}
              </ul>
            </details>
          )}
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
                      {stp?.locate[c.line] && (
                        <span className="sp-loc">
                          {stp.locate[c.line].text}
                          {stp.suggested_locates?.includes(c.line) && <span className="rchip">suggested</span>}
                        </span>
                      )}
                      {stp?.suggested_paths?.includes(c.line) && <span className="sp-loc">Path: <span className="rchip">suggested</span></span>}
                    </span>
                    <span className="faint num">{c.qty} {ln?.unit}</span></li>
                );
              })}
            </ul>
          )}
          {unwaivedClashes.length > 0 && (
            <div className="sp-clash" role="alert">{unwaivedClashes.map((c, i) => <div key={i}>{c.text}</div>)}</div>
          )}
          {waivedClashes.length > 0 && (
            <div className="sp-clash waived" role="note">
              <span className="sp-clash-tag">Waived blocker{waivedClashes.length > 1 ? "s" : ""}</span>
              {waivedClashes.map((c, i) => <div key={i}>{c.text}</div>)}
            </div>
          )}
          {methodRows.length > 0 && (
            <dl className="sp-method">{methodRows.map(([k, v], i) => <div key={`${k}-${i}`}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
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
        <button className="btn small icon tool" title="Replay this step" onClick={() => setReplay((r) => r + 1)}>
          <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M9.5 6a3.5 3.5 0 1 1-1-2.45M9.5 2v2.2H7.3" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" /></svg>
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

function frame(c: Ctx, box: THREE.Box3, animate: boolean, side: [number, number, number] = DEFAULT_DIR) {
  const centre = box.getCenter(new THREE.Vector3());
  const r = box.getSize(new THREE.Vector3()).length() / 2 || 100;
  const vfov = (c.camera.fov * Math.PI) / 180;
  const w = c.renderer.domElement.clientWidth || 1;
  // the step card covers the left: fit the part in the width beside it
  const hfov = 2 * Math.atan(Math.tan(vfov / 2) * c.camera.aspect * Math.max(0.3, (w - c.inset) / w));
  const dist = r / Math.sin(Math.min(vfov, hfov) / 2) * 1.18;
  const dir = new THREE.Vector3(...side).normalize();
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
