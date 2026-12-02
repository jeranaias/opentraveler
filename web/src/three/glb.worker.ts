// Parses GLB models off the main thread (see glbParse.ts). Messages:
//   in:  {id, buf: ArrayBuffer (transferred), edgeAngle: number | null}
//   out: {id, ok: true, glb: ParsedGlb} (buffers transferred) | {id, ok: false, error}
import { parseGlbBuffer, transferables } from "./glbParse";

interface Req { id: number; buf: ArrayBuffer; edgeAngle: number | null }

self.onmessage = async (e: MessageEvent<Req>) => {
  const { id, buf, edgeAngle } = e.data;
  try {
    const glb = await parseGlbBuffer(buf, edgeAngle);
    (self as unknown as Worker).postMessage({ id, ok: true, glb }, transferables(glb));
  } catch (err) {
    (self as unknown as Worker).postMessage({ id, ok: false, error: String((err as Error)?.message ?? err) });
  }
};
