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
}

const ease = (t: number) => 1 - Math.pow(1 - t, 3);

export async function mountHero3D(host: HTMLElement, parts: HeroPart[], dark: boolean): Promise<Hero3D> {
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: 'low-power' });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = dark ? 0.82 : 1.05;
  const scene = new THREE.Scene();
  const pmrem = new THREE.PMREMGenerator(renderer);
  scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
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
  const loader = new GLTFLoader();
  const cache = new Map<number, Promise<THREE.Object3D>>();

  function load(i: number): Promise<THREE.Object3D> {
    if (!cache.has(i)) {
      cache.set(i, loader.loadAsync(parts[i].glb).then((g) => {
        const root = g.scene;
        const mat = new THREE.MeshStandardMaterial({ color: new THREE.Color(parts[i].tint), metalness: 0.55, roughness: 0.38 });
        const lines: THREE.LineSegments[] = [];
        root.traverse((o: any) => {
          if (!o.isMesh) return;
          if (!o.geometry.attributes.normal) o.geometry.computeVertexNormals();
          o.material = mat;
          // Thin edge lines: B-rep face boundaries and sharp creases only.
          lines.push(new THREE.LineSegments(new THREE.EdgesGeometry(o.geometry, 28), edgeMat));
          lines[lines.length - 1].userData.parent = o;
        });
        for (const l of lines) (l.userData.parent as THREE.Object3D).add(l);
        const holder = new THREE.Group();
        holder.add(root);
        root.updateMatrixWorld(true);
        const box = new THREE.Box3().setFromObject(root);
        root.position.sub(box.getCenter(new THREE.Vector3()));
        holder.userData.radius = box.getSize(new THREE.Vector3()).length() / 2;
        return holder;
      }));
    }
    return cache.get(i)!;
  }

  let current: THREE.Object3D | null = null;
  let anim: { from: THREE.Object3D | null; to: THREE.Object3D; t0: number } | null = null;
  const DUR = 650;

  function frame(radius: number) {
    // bounding-sphere fit is loose for long parts; 0.8 fills the viewport without clipping on turn
    const dist = radius / Math.sin(THREE.MathUtils.degToRad(camera.fov / 2)) * 0.8;
    const dir = camera.position.clone().sub(controls.target);
    if (dir.lengthSq() < 1e-6) dir.set(1, 0.72, 1.15);
    camera.position.copy(dir.normalize().multiplyScalar(dist));
    controls.target.set(0, 0, 0);
    camera.near = dist / 50;
    camera.far = dist * 10;
    camera.updateProjectionMatrix();
  }

  const resize = () => {
    const w = host.clientWidth, h = host.clientHeight;
    if (!w || !h) return;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
  };
  new ResizeObserver(resize).observe(host);
  resize();

  let running = true;
  let raf = 0;
  const tick = (now: number) => {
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
      if (t >= 0.5 && camera.userData.radius !== anim.to.userData.radius) {
        camera.userData.radius = anim.to.userData.radius;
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
      const next = await load(i);
      load((i + 1) % parts.length).catch(() => {}); // preload the next one
      if (next === current) return;
      next.visible = false;
      stage.add(next);
      if (!current) {
        camera.userData.radius = next.userData.radius;
        frame(next.userData.radius);
      }
      anim = { from: current, to: next, t0: performance.now() };
      current = next;
    },
    setTheme(d) {
      edgeMat.opacity = d ? 0.62 : 0.5;
      renderer.toneMappingExposure = d ? 0.82 : 1.05;
    },
    setRunning(on) {
      if (on === running) return;
      running = on;
      if (on) raf = requestAnimationFrame(tick);
      else cancelAnimationFrame(raf);
    },
  };
}
