// Landing-page viewport: the hero parts' GLBs (written by mfgr.geometry.analyze) in a
// slow turn, one after another. Loaded only after the page is idle, on wide screens,
// with WebGL and without reduced motion; the static render stays until the first
// model is ready.
import * as THREE from 'three';
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js';

export interface HeroPart { glb: string; tint: string }

export interface Hero3D {
  show(i: number): Promise<void>;
  setTheme(dark: boolean): void;
  setRunning(on: boolean): void;
  dispose(): void;
}

const ease = (t: number) => 1 - Math.pow(1 - t, 3);

function disposeObject(obj: THREE.Object3D, skipMaterials: Set<THREE.Material>) {
  const mats = new Set<THREE.Material>();
  obj.traverse((o: any) => {
    if (o.geometry && typeof o.geometry.dispose === 'function') o.geometry.dispose();
    if (o.material) {
      const arr = Array.isArray(o.material) ? o.material : [o.material];
      for (const m of arr) {
        if (m && !skipMaterials.has(m)) mats.add(m);
      }
    }
  });
  for (const m of mats) m.dispose();
}

export async function mountHero3D(host: HTMLElement, parts: HeroPart[], dark: boolean): Promise<Hero3D> {
  if (!parts || parts.length === 0) {
    throw new Error('mountHero3D requires at least one part');
  }

  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: 'low-power' });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = dark ? 0.82 : 1.05;
  const scene = new THREE.Scene();
  const pmrem = new THREE.PMREMGenerator(renderer);
  const roomEnv = new RoomEnvironment();
  const envRT = pmrem.fromScene(roomEnv, 0.04);
  roomEnv.dispose();
  scene.environment = envRT.texture;
  const key = new THREE.DirectionalLight(0xffffff, 1.2);
  key.position.set(1.5, 2.5, 2);
  scene.add(key);
  const camera = new THREE.PerspectiveCamera(26, 1, 1, 20000);
  const stage = new THREE.Group();
  scene.add(stage);

  const canvas = renderer.domElement;
  canvas.setAttribute('aria-hidden', 'true');
  host.appendChild(canvas);
  const controls = new OrbitControls(camera, canvas);
  controls.enableZoom = false;
  controls.enablePan = false;
  controls.enableDamping = true;
  controls.autoRotate = true;
  controls.autoRotateSpeed = 0.9;

  // Edge lines stay dark on the metal in both themes; that is what keeps them readable.
  const edgeMat = new THREE.LineBasicMaterial({ color: 0x1a1e23, transparent: true, opacity: dark ? 0.62 : 0.5 });
  const sharedMats = new Set<THREE.Material>([edgeMat]);
  const loader = new GLTFLoader();
  const cache = new Map<number, Promise<THREE.Object3D>>();
  const loadedHolders = new Set<THREE.Object3D>();
  let disposed = false;

  function load(i: number): Promise<THREE.Object3D> {
    const idx = ((i % parts.length) + parts.length) % parts.length;
    if (!cache.has(idx)) {
      const p = loader.loadAsync(parts[idx].glb).then((g) => {
        const root = g.scene;
        const mat = new THREE.MeshStandardMaterial({ color: new THREE.Color(parts[idx].tint), metalness: 0.55, roughness: 0.38 });
        const lines: THREE.LineSegments[] = [];
        const replaced = new Set<THREE.Material>();
        root.traverse((o: any) => {
          if (!o.isMesh) return;
          if (!o.geometry.attributes.normal) o.geometry.computeVertexNormals();
          if (o.material) {
            const arr = Array.isArray(o.material) ? o.material : [o.material];
            for (const old of arr) if (old && old !== mat) replaced.add(old);
          }
          o.material = mat;
          // Thin edge lines: B-rep face boundaries and sharp creases only.
          const edgeGeo = new THREE.EdgesGeometry(o.geometry, 28);
          const seg = new THREE.LineSegments(edgeGeo, edgeMat);
          seg.userData.parent = o;
          lines.push(seg);
        });
        for (const old of replaced) old.dispose();
        for (const l of lines) (l.userData.parent as THREE.Object3D).add(l);
        const holder = new THREE.Group();
        holder.add(root);
        root.updateMatrixWorld(true);
        const box = new THREE.Box3().setFromObject(root);
        const radius = box.isEmpty() ? 1 : Math.max(box.getSize(new THREE.Vector3()).length() / 2, 1e-3);
        if (!box.isEmpty()) root.position.sub(box.getCenter(new THREE.Vector3()));
        holder.userData.radius = radius;
        if (disposed) {
          disposeObject(holder, sharedMats);
          throw new Error('hero3d disposed');
        }
        loadedHolders.add(holder);
        return holder;
      }).catch((err) => {
        if (cache.get(idx) === p) cache.delete(idx);
        throw err;
      });
      cache.set(idx, p);
    }
    return cache.get(idx)!;
  }

  let current: THREE.Object3D | null = null;
  let framedHolder: THREE.Object3D | null = null;
  let anim: { from: THREE.Object3D | null; to: THREE.Object3D; t0: number } | null = null;
  let showSeq = 0;
  const DUR = 650;

  function frame(radius: number) {
    const r = Math.max(radius, 1e-3);
    // bounding-sphere fit is loose for long parts; 0.8 fills the viewport without clipping on turn
    const dist = r / Math.sin(THREE.MathUtils.degToRad(camera.fov / 2)) * 0.8;
    const dir = camera.position.clone().sub(controls.target);
    if (dir.lengthSq() < 1e-6) dir.set(1, 0.72, 1.15);
    camera.position.copy(dir.normalize().multiplyScalar(dist));
    controls.target.set(0, 0, 0);
    camera.near = Math.max(dist / 50, 1e-4);
    camera.far = Math.max(dist * 10, camera.near + 10);
    camera.updateProjectionMatrix();
  }

  const resize = () => {
    if (disposed) return;
    const w = host.clientWidth, h = host.clientHeight;
    if (w <= 0 || h <= 0) return;
    renderer.setSize(w, h, false);
    camera.aspect = Math.max(w / h, 1e-3);
    camera.updateProjectionMatrix();
  };
  const ro = new ResizeObserver(resize);
  ro.observe(host);
  resize();

  let running = true;
  let raf = 0;
  const tick = (now: number) => {
    if (!running || disposed) return;
    raf = requestAnimationFrame(tick);
    if (anim) {
      const t = Math.min(1, (now - anim.t0) / DUR);
      if (anim.from) {
        const k = 1 - ease(Math.min(1, t * 2));
        anim.from.scale.setScalar(0.85 + 0.15 * k);
        anim.from.visible = t < 0.5;
      }
      const k2 = ease(Math.max(0, t * 2 - 1));
      anim.to.visible = t >= 0.5;
      anim.to.scale.setScalar(0.85 + 0.15 * k2);
      anim.to.rotation.y = (1 - k2) * -0.6;
      if (t >= 0.5 && anim.from) { stage.remove(anim.from); anim.from.scale.setScalar(1); }
      if (t >= 0.5 && framedHolder !== anim.to) {
        framedHolder = anim.to;
        frame(anim.to.userData.radius);
      }
      if (t >= 1) anim = null;
    }
    controls.update();
    renderer.render(scene, camera);
  };
  raf = requestAnimationFrame(tick);

  return {
    async show(i) {
      if (disposed || !parts.length) return;
      const idx = ((i % parts.length) + parts.length) % parts.length;
      const seq = ++showSeq;
      const next = await load(idx);
      if (disposed || seq !== showSeq) return;
      if (parts.length > 1) load((idx + 1) % parts.length).catch(() => {}); // preload the next one
      if (next === current) return;
      // Clear any leftover transition holders before inserting the new pair.
      for (const child of [...stage.children]) {
        if (child !== current) {
          stage.remove(child);
          child.scale.setScalar(1);
        }
      }
      next.visible = false;
      stage.add(next);
      if (!current) {
        framedHolder = next;
        frame(next.userData.radius);
      }
      anim = { from: current, to: next, t0: performance.now() };
      current = next;
    },
    setTheme(d) {
      if (disposed) return;
      edgeMat.opacity = d ? 0.62 : 0.5;
      renderer.toneMappingExposure = d ? 0.82 : 1.05;
    },
    setRunning(on) {
      if (disposed || on === running) return;
      running = on;
      cancelAnimationFrame(raf);
      raf = on ? requestAnimationFrame(tick) : 0;
    },
    dispose() {
      if (disposed) return;
      disposed = true;
      running = false;
      cancelAnimationFrame(raf);
      raf = 0;
      ro.disconnect();
      controls.dispose();
      stage.clear();
      for (const h of loadedHolders) disposeObject(h, sharedMats);
      loadedHolders.clear();
      cache.clear();
      edgeMat.dispose();
      scene.environment = null;
      envRT.dispose();
      pmrem.dispose();
      renderer.dispose();
      renderer.forceContextLoss();
      canvas.remove();
    },
  };
}
