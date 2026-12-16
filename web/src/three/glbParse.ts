// GLB -> plain typed arrays, so the parse (and the edge extraction, the costly part) can run
// in a Web Worker and the result travel back as transferable buffers. Also used on the main
// thread when workers are unavailable.

import { BufferAttribute, BufferGeometry, EdgesGeometry, Matrix4, Mesh, Quaternion, Vector3, type InterleavedBufferAttribute, type Material, type Object3D, type Texture } from "three";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";

export const MAX_GLB_BYTES = 128 * 1024 * 1024;
export const MAX_GLB_VERTICES = 10_000_000;

export interface ParsedMesh {
  /** node name ("face_12", "lod", ...) */
  name: string;
  /** B-rep face index from the nearest "face_<i>" node, or null */
  face: number | null;
  /** the mesh's world matrix inside the glTF scene (column-major, 16 numbers) */
  matrix: number[];
  position: Float32Array;
  normal: Float32Array | null;
  index: Uint32Array | Uint16Array | null;
  /** feature edges (EdgesGeometry at `edgeAngle` degrees), mesh-local line-segment positions */
  edges: Float32Array | null;
}

export interface ParsedGlb {
  meshes: ParsedMesh[];
  /** world rotation of the first mesh's parent: the model (Z-up part) -> glTF (Y-up) */
  modelQuat: [number, number, number, number];
  _transferred?: boolean;
}

export function faceIndexOf(o: Object3D | null): number | null {
  for (let n: Object3D | null = o; n; n = n.parent) {
    const m = /^face_(\d+)$/.exec(n.name);
    if (m) return Number(m[1]);
  }
  return null;
}

/** A standalone copy of an attribute's values (de-interleaved). */
function plain(a: BufferAttribute | InterleavedBufferAttribute): Float32Array {
  if ((a as BufferAttribute).isBufferAttribute && !(a as BufferAttribute).normalized && a.array instanceof Float32Array) {
    return (a.array as Float32Array).slice();
  }
  const out = new Float32Array(a.count * a.itemSize);
  for (let i = 0; i < a.count; i++) for (let k = 0; k < a.itemSize; k++) out[i * a.itemSize + k] = a.getComponent(i, k);
  return out;
}

function disposeGltfResources(root: Object3D) {
  const mats = new Set<Material>();
  root.traverse((o) => {
    const m = o as Mesh;
    if (m.geometry && typeof m.geometry.dispose === "function") m.geometry.dispose();
    const list = Array.isArray(m.material) ? m.material : m.material ? [m.material] : [];
    for (const mat of list) if (mat) mats.add(mat);
  });
  const texKeys = ["map", "normalMap", "roughnessMap", "metalnessMap", "emissiveMap", "aoMap", "alphaMap"] as const;
  for (const mat of mats) {
    const rec = mat as unknown as Record<string, unknown>;
    for (const k of texKeys) {
      const t = rec[k] as Texture | undefined;
      if (t && typeof t.dispose === "function") {
        const img = t.image as { close?: () => void } | undefined;
        if (img && typeof img.close === "function") try { img.close(); } catch { /* ignore */ }
        t.dispose();
      }
    }
    if (typeof mat.dispose === "function") mat.dispose();
  }
}

export async function parseGlbBuffer(buf: ArrayBuffer, edgeAngle: number | null): Promise<ParsedGlb> {
  if (!(buf instanceof ArrayBuffer) || buf.byteLength === 0) {
    throw new Error("Empty or invalid GLB buffer");
  }
  if (buf.byteLength > MAX_GLB_BYTES) {
    throw new Error(`GLB exceeds ${MAX_GLB_BYTES} byte limit (${buf.byteLength} bytes)`);
  }
  if (edgeAngle != null && (!Number.isFinite(edgeAngle) || edgeAngle <= 0 || edgeAngle > 180)) {
    throw new RangeError(`edgeAngle must be finite in (0, 180] degrees (got ${edgeAngle})`);
  }

  const gltf = await new GLTFLoader().parseAsync(buf, "");
  const root = gltf.scene;
  root.updateMatrixWorld(true);
  const meshes: ParsedMesh[] = [];
  let quat: Quaternion | null = null;
  let totalVerts = 0;

  try {
    const tmpPos = new Vector3();
    const tmpQuat = new Quaternion();
    const tmpScale = new Vector3();
    const mList: Mesh[] = [];
    root.traverse((o) => {
      const m = o as Mesh & { isSkinnedMesh?: boolean };
      if (m.isSkinnedMesh) throw new Error("Skinned GLB meshes are not supported");
      if (m.isMesh) mList.push(m);
    });

    // Deterministic order by node name / hierarchy order for modelQuat extraction
    for (const m of mList) {
      if (!quat) {
        const refObj = m.parent ?? root;
        new Matrix4().copy(refObj.matrixWorld).decompose(tmpPos, tmpQuat, tmpScale);
        quat = tmpQuat.clone();
      }
      const g = m.geometry as BufferGeometry;
      try {
        const pos = g.getAttribute("position") as BufferAttribute | undefined;
        if (!pos) continue;
        totalVerts += pos.count;
        if (totalVerts > MAX_GLB_VERTICES) {
          throw new Error(`GLB vertex count exceeds limit (${MAX_GLB_VERTICES})`);
        }
        const nor = g.getAttribute("normal") as BufferAttribute | undefined;
        const idx = g.getIndex();
        let edges: Float32Array | null = null;
        if (edgeAngle != null) {
          const e = new EdgesGeometry(g, edgeAngle);
          try {
            edges = plain(e.getAttribute("position") as BufferAttribute);
          } finally {
            e.dispose();
          }
        }
        meshes.push({
          name: m.name || (m.parent?.name ?? ""),
          face: faceIndexOf(m),
          matrix: m.matrixWorld.toArray(),
          position: plain(pos),
          normal: nor ? plain(nor) : null,
          index: idx ? (idx.array instanceof Uint16Array ? idx.array.slice() : new Uint32Array(idx.array as ArrayLike<number>)) : null,
          edges,
        });
      } finally {
        g.dispose();
      }
    }
  } finally {
    disposeGltfResources(root);
  }

  const q = quat ?? new Quaternion();
  return { meshes, modelQuat: [q.x, q.y, q.z, q.w] };
}

/** The buffers to transfer for a parsed model. */
export function transferables(p: ParsedGlb): ArrayBuffer[] {
  if (p._transferred) throw new Error("ParsedGlb buffers already transferred");
  p._transferred = true;
  const seen = new Set<ArrayBuffer>();
  for (const m of p.meshes) {
    for (const a of [m.position, m.normal, m.index, m.edges]) {
      if (a && a.buffer.byteLength > 0) seen.add(a.buffer as ArrayBuffer);
    }
  }
  return [...seen];
}
