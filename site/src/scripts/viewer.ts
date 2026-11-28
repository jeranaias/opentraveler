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
}

export async function mountViewer(host: HTMLElement, glbUrl: string): Promise<Viewer | null> {
  if (!canUse3D()) return null;
  const THREE = await import('three');
  const { GLTFLoader } = await import('three/examples/jsm/loaders/GLTFLoader.js');
  const { OrbitControls } = await import('three/examples/jsm/controls/OrbitControls.js');

  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(30, 1, 0.1, 10000);
  scene.add(new THREE.HemisphereLight(0xffffff, 0x8090a0, 1.6));
  const key = new THREE.DirectionalLight(0xffffff, 1.8);
  key.position.set(1, 1.5, 2);
  scene.add(key);

  const gltf = await new GLTFLoader().loadAsync(glbUrl);
  const model = gltf.scene;
  const base = new THREE.MeshStandardMaterial({ color: 0xc9ced6, metalness: 0.35, roughness: 0.45 });
  const accent = new THREE.MeshStandardMaterial({ color: 0xff7a45, metalness: 0.2, roughness: 0.5 });
  const meshes: any[] = [];
  model.traverse((o: any) => {
    if (o.isMesh) {
      o.material = base;
      meshes.push(o);
    }
  });
  const box = new THREE.Box3().setFromObject(model);
  const size = box.getSize(new THREE.Vector3()).length();
  model.position.sub(box.getCenter(new THREE.Vector3()));
  scene.add(model);
  camera.position.set(size * 0.9, size * 0.7, size * 0.9);
  camera.lookAt(0, 0, 0);

  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.autoRotate = true;
  controls.autoRotateSpeed = 0.8;

  host.innerHTML = '';
  host.appendChild(renderer.domElement);
  const resize = () => {
    const w = host.clientWidth, h = host.clientHeight || w * 0.75;
    renderer.setSize(w, h, false);
    renderer.domElement.style.width = '100%';
    renderer.domElement.style.height = '100%';
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
  };
  new ResizeObserver(resize).observe(host);
  resize();
  const tick = () => {
    controls.update();
    renderer.render(scene, camera);
    requestAnimationFrame(tick);
  };
  tick();

  return {
    // GLB meshes are named "face_<id>" by the geometry module when per-face meshes exist.
    highlight(faceIds) {
      const want = new Set((faceIds ?? []).map((f) => `face_${f}`));
      for (const m of meshes) m.material = want.has(m.name) ? accent : base;
    },
    setSpin(on) {
      controls.autoRotate = on;
    },
  };
}
