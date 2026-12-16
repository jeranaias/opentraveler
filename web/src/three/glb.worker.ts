// Parses GLB models off the main thread (see glbParse.ts). Messages:
//   in:  {id, buf: ArrayBuffer (transferred), edgeAngle: number | null (degrees in (0, 180])}
//        or {id, cancel: true}
//   out: {id, ok: true, glb: ParsedGlb} (buffers transferred)
//        | {id, ok: false, error_code: "parse"|"limit"|"transfer"|"cancelled", phase: string, error: string}
import { MAX_GLB_BYTES, parseGlbBuffer, transferables } from "./glbParse";

type Req =
  | { id: number; cancel: true }
  | { id: number; cancel?: false; buf: ArrayBuffer; edgeAngle: number | null };

const cancelled = new Set<number>();
let chain: Promise<void> = Promise.resolve();
const wself = self as unknown as Worker;

function replyErr(id: number | null, error_code: "parse" | "limit" | "transfer" | "cancelled", phase: string, err: unknown) {
  wself.postMessage({
    id,
    ok: false,
    error_code,
    phase,
    error: String((err as Error)?.message ?? err ?? "unknown error"),
  });
}

self.onmessage = (e: MessageEvent<Req>) => {
  let reqId: number | null = null;
  try {
    const data = e.data as Partial<Req> | null | undefined;
    if (!data || typeof data.id !== "number") {
      replyErr(null, "parse", "validate", "malformed worker message");
      return;
    }
    reqId = data.id;
    if ("cancel" in data && data.cancel) {
      cancelled.add(reqId);
      return;
    }
    const payload = data as { id: number; buf?: unknown; edgeAngle?: unknown };
    if (!(payload.buf instanceof ArrayBuffer) || payload.buf.byteLength === 0) {
      replyErr(reqId, "parse", "validate", "missing or empty GLB buffer");
      return;
    }
    if (payload.buf.byteLength > MAX_GLB_BYTES) {
      replyErr(reqId, "limit", "validate", `GLB exceeds ${MAX_GLB_BYTES} bytes`);
      return;
    }
    const edgeAngle = payload.edgeAngle ?? null;
    if (edgeAngle !== null && (typeof edgeAngle !== "number" || !Number.isFinite(edgeAngle) || edgeAngle <= 0 || edgeAngle > 180)) {
      replyErr(reqId, "parse", "validate", "edgeAngle must be finite in (0, 180] degrees");
      return;
    }

    const buf = payload.buf;
    const id = reqId;
    chain = chain.then(async () => {
      if (cancelled.has(id)) {
        cancelled.delete(id);
        replyErr(id, "cancelled", "parse", "request cancelled");
        return;
      }
      let glb;
      try {
        glb = await parseGlbBuffer(buf, edgeAngle);
      } catch (err) {
        replyErr(id, "parse", "parse", err);
        return;
      }
      if (cancelled.has(id)) {
        cancelled.delete(id);
        replyErr(id, "cancelled", "transfer", "request cancelled");
        return;
      }
      try {
        const xfer = transferables(glb);
        wself.postMessage({ id, ok: true, glb }, xfer);
      } catch (err) {
        replyErr(id, "transfer", "transfer", err);
      }
    });
  } catch (err) {
    replyErr(reqId, "parse", "dispatch", err);
  }
};
