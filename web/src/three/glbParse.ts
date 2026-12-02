// GLB -> plain typed arrays, so the parse (and the edge extraction, the costly part) can run
// in a Web Worker and the result travel back as transferable buffers. Also used on the main
// thread when workers are unavailable.

import { BufferAttribute, BufferGeometry, EdgesGeometry, Mesh, Quaternion, type InterleavedBufferAttribute, type Object3D } from "three";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";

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
  /** feature edges (EdgesGeometry at `edgeAngle`), mesh-local line-segment positions */
  edges: Float32Array | null;
}

export interface ParsedGlb {
  meshes: ParsedMesh[];
  /** world rotation of the first mesh's parent: the model (Z-up part) -> glTF (Y-up) */
  modelQuat: [number, number, number, number];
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

export async function parseGlbBuffer(buf: ArrayBuffer, edgeAngle: number | null): Promise<ParsedGlb> {
  const gltf = await new GLTFLoader().parseAsync(buf, "");
  const root = gltf.scene;
  root.updateMatrixWorld(true);
  const meshes: ParsedMesh[] = [];
  let quat: Quaternion | null = null;
  root.traverse((o) => {
    const m = o as Mesh;
    if (!m.isMesh) return;
    if (!quat) { quat = new Quaternion(); m.parent?.getWorldQuaternion(quat); }
    const g = m.geometry as BufferGeometry;
    const pos = g.getAttribute("position") as BufferAttribute | undefined;
    if (!pos) return;
    const nor = g.getAttribute("normal") as BufferAttribute | undefined;
    const idx = g.getIndex();
    let edges: Float32Array | null = null;
    if (edgeAngle != null) {
      const e = new EdgesGeometry(g, edgeAngle);
      edges = plain(e.getAttribute("position") as BufferAttribute);
      e.dispose();
    }
    meshes.push({
      name: m.name || (m.parent?.name ?? ""), face: faceIndexOf(m), matrix: m.matrixWorld.toArray(),
      position: plain(pos), normal: nor ? plain(nor) : null,
      index: idx ? (idx.array instanceof Uint16Array ? idx.array.slice() : Uint32Array.from(idx.array as ArrayLike<number>)) : null,
      edges,
    });
    g.dispose();
  });
  const q = (quat as Quaternion | null) ?? new Quaternion();
  return { meshes, modelQuat: [q.x, q.y, q.z, q.w] };
}

/** The buffers to transfer for a parsed model. */
export function transferables(p: ParsedGlb): ArrayBuffer[] {
  const out: ArrayBuffer[] = [];
  for (const m of p.meshes) for (const a of [m.position, m.normal, m.index, m.edges]) if (a) out.push(a.buffer as ArrayBuffer);
  return out;
}
