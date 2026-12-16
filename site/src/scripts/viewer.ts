// Lazy 3D viewer: only loads three.js when a GLB exists, WebGL works, the screen is
// wide enough and the visitor has not asked for reduced motion. Otherwise the static
// render stays in place.
export function canUse3D(): boolean {
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) return false;
  if (matchMedia('(max-width: 760px)').matches) return false;
  try {
    const c = document.createElement('canvas');
    return !!(c.getContext('webgl2') || c.getContext('webgl'));
  } catch {
    return false;
  }
}

export interface Viewer {
  highlight(faceIds: number[] | null): void;
  setSpin(on: boolean): void;
  dispose(): void;
}

export async function mountViewer(host: HTMLElement, glbUrl: string): Promise<Viewer | null> {
  if (!canUse3D()) return null;
  const THREE = await import('three');
  const { GLTFLoader } = await import('three/examples/jsm/loaders/GLTFLoader.js');
  const { OrbitControls } = await import('three/examples/jsm/controls/OrbitControls.js');

  let gltf: any;
  try {
    gltf = await new GLTFLoader().loadAsync(glbUrl);
  } catch (err) {
    console.warn(`viewer: failed to load ${glbUrl}`, err);
    return null;
  }

  const model = gltf.scene;
  const box = new THREE.Box3().setFromObject(model);
  const size = box.getSize(new THREE.Vector3()).length();
  if (box.isEmpty() || !Number.isFinite(size) || size <= 1e-6) {
    model.traverse((o: any) => {
      if (o.geometry?.dispose) o.geometry.dispose();
      const mats = Array.isArray(o.material) ? o.material : [o.material];
      for (const m of mats) if (m?.dispose) m.dispose();
    });
    console.warn(`viewer: degenerate geometry bounds for ${glbUrl}`);
    return null;
  }

  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(30, 1, 0.05, 25);
  scene.add(new THREE.HemisphereLight(0xffffff, 0x8090a0, 1.6));
  const key = new THREE.DirectionalLight(0xffffff, 1.8);
  key.position.set(1, 1.5, 2);
  scene.add(key);

  const base = new THREE.MeshStandardMaterial({ color: 0xc9ced6, metalness: 0.35, roughness: 0.45 });
  const accent = new THREE.MeshStandardMaterial({ color: 0xff7a45, metalness: 0.2, roughness: 0.5 });
  const meshes: any[] = [];
  const defaultMat = new Map<any, any>();
  const disposableMats = new Set<any>([base, accent]);
  const replacedDefaults = new Set<any>();

  model.traverse((o: any) => {
    if (!o.isMesh) return;
    const orig = o.material;
    // Preserve explicit named materials from GLB; replace unnamed GLTF placeholder material with base.
    const hasExplicitMat = orig && !Array.isArray(orig) && typeof orig.name === 'string' && orig.name.length > 0;
    if (hasExplicitMat) {
      defaultMat.set(o, orig);
      disposableMats.add(orig);
    } else {
      if (orig) {
        const arr = Array.isArray(orig) ? orig : [orig];
        for (const m of arr) if (m && m !== base) replacedDefaults.add(m);
      }
      o.material = base;
      defaultMat.set(o, base);
    }
    meshes.push(o);
  });
  for (const m of replacedDefaults) m.dispose();

  // Normalize scale so framing and depth precision work uniformly in mm or m.
  const norm = 1 / size;
  const center = box.getCenter(new THREE.Vector3());
  model.scale.setScalar(norm);
  model.position.copy(center).multiplyScalar(-norm);
  scene.add(model);
  camera.position.set(0.9, 0.7, 0.9);
  camera.lookAt(0, 0, 0);

  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.autoRotate = true;
  controls.autoRotateSpeed = 0.8;

  host.innerHTML = '';
  host.appendChild(renderer.domElement);
  let disposed = false;
  let inView = true;
  let pageVisible = !document.hidden;
  let needsRender = true;
  let raf = 0;

  const resize = () => {
    if (disposed) return;
    const w = host.clientWidth, h = host.clientHeight || Math.round(w * 0.75);
    if (w <= 0 || h <= 0) return;
    renderer.setSize(w, h, false);
    renderer.domElement.style.width = '100%';
    renderer.domElement.style.height = '100%';
    camera.aspect = Math.max(w / h, 1e-3);
    camera.updateProjectionMatrix();
    needsRender = true;
    schedule();
  };
  const ro = new ResizeObserver(resize);
  ro.observe(host);

  const schedule = () => {
    if (disposed || raf || !inView || !pageVisible) return;
    if (!controls.autoRotate && !needsRender) return;
    raf = requestAnimationFrame(tick);
  };

  const tick = () => {
    raf = 0;
    if (disposed || !inView || !pageVisible) return;
    const moved = controls.update();
    if (controls.autoRotate || needsRender || moved) {
      renderer.render(scene, camera);
      needsRender = false;
    }
    if (controls.autoRotate || moved) schedule();
  };

  const onControlsChange = () => { needsRender = true; schedule(); };
  controls.addEventListener('change', onControlsChange);

  const io = new IntersectionObserver((entries) => {
    inView = entries[0]?.isIntersecting ?? true;
    if (inView) { needsRender = true; schedule(); }
  });
  io.observe(host);

  const onVis = () => {
    pageVisible = !document.hidden;
    if (pageVisible) { needsRender = true; schedule(); }
    else { cancelAnimationFrame(raf); raf = 0; }
  };
  document.addEventListener('visibilitychange', onVis);

  resize();
  let warnedMissing = false;

  return {
    // GLB meshes are named "face_<id>" (with extras.face_id) by mfgr.geometry.
    highlight(faceIds) {
      if (disposed) return;
      const list = faceIds ?? [];
      const wantNames = new Set(list.map((f) => `face_${f}`));
      const wantIds = new Set(list.map((f) => Number(f)));
      let matched = 0;
      for (const m of meshes) {
        const hit = wantNames.has(m.name) || (m.userData?.face_id !== undefined && wantIds.has(Number(m.userData.face_id)));
        if (hit) matched++;
        m.material = hit ? accent : (defaultMat.get(m) ?? base);
      }
      if (list.length > 0 && matched === 0 && !warnedMissing) {
        warnedMissing = true;
        console.warn(`viewer: highlight matched 0 meshes for faceIds=[${list.join(',')}]`);
      }
      needsRender = true;
      schedule();
    },
    setSpin(on) {
      if (disposed) return;
      controls.autoRotate = on;
      needsRender = true;
      schedule();
    },
    dispose() {
      if (disposed) return;
      disposed = true;
      cancelAnimationFrame(raf);
      raf = 0;
      ro.disconnect();
      io.disconnect();
      document.removeEventListener('visibilitychange', onVis);
      controls.removeEventListener('change', onControlsChange);
      controls.dispose();
      model.traverse((o: any) => {
        if (o.geometry?.dispose) o.geometry.dispose();
      });
      for (const m of disposableMats) m.dispose();
      disposableMats.clear();
      defaultMat.clear();
      renderer.dispose();
      renderer.forceContextLoss();
      renderer.domElement.remove();
    },
  };
}
