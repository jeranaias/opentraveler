// Shared Playwright + script configuration helpers (a11y, perf, shots).
import { createServer } from "node:net";

export const VIEWPORT = Object.freeze({ width: 1600, height: 900 });
export const DEVICE_SCALE_FACTOR = 1;

export const VALID_GL_BACKENDS = Object.freeze(["d3d11", "swiftshader", "vulkan", "egl"]);
export const DEFAULT_PERF_CALIBRATED_GL = "swiftshader";

export const MOCK_FIXTURES = Object.freeze({
  primaryDraftId: "d-ot1001",
  releasedDraftId: "d-ot1004",
  viewerContrastDraftIds: Object.freeze(["d-ot1005", "d-ot1003", "d-ot1001"]),
  primaryAssemblyId: "asm_5a3b1e0c9d",
  labels: Object.freeze({
    uploadBtn: "New item",
    acceptFlagged: "Accept flagged…",
    releaseBtn: "Release…",
  }),
});

export function resolveGlBackend(raw, fallback = DEFAULT_PERF_CALIBRATED_GL) {
  const backend = (raw ?? fallback).trim().toLowerCase();
  if (!VALID_GL_BACKENDS.includes(backend)) {
    throw new Error(`Unsupported GL backend "${backend}". Expected one of: ${VALID_GL_BACKENDS.join(", ")}`);
  }
  return backend;
}

export function glLaunchArgs(backend) {
  const b = resolveGlBackend(backend);
  return b === "swiftshader"
    ? ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]
    : ["--use-gl=angle", `--use-angle=${b}`, "--ignore-gpu-blocklist", "--enable-gpu-rasterization"];
}

export function validateLoopbackBase(raw, envName, expectedPort) {
  let u;
  try {
    u = new URL(raw);
  } catch {
    throw new Error(`Invalid ${envName} URL: "${raw}"`);
  }
  if (u.protocol !== "http:" && u.protocol !== "https:") {
    throw new Error(`Refusing non-HTTP ${envName} protocol: ${u.protocol}`);
  }
  const host = u.hostname.toLowerCase();
  if (host !== "127.0.0.1" && host !== "localhost" && host !== "::1" && host !== "[::1]") {
    throw new Error(`Refusing non-loopback ${envName} host: ${u.hostname}`);
  }
  if (expectedPort !== undefined && Number(u.port || (u.protocol === "https:" ? 443 : 80)) !== expectedPort) {
    throw new Error(`${envName} port mismatch: expected ${expectedPort}, got ${u.port || "default"}`);
  }
  return u.origin;
}

export function parsePositiveInt(raw, name, min = 1, max = Number.MAX_SAFE_INTEGER) {
  const s = String(raw).trim();
  if (!/^\d+$/.test(s)) {
    throw new Error(`Invalid ${name}: "${raw}" (must be an integer between ${min} and ${max})`);
  }
  const n = Number(s);
  if (!Number.isSafeInteger(n) || n < min || n > max) {
    throw new Error(`Invalid ${name}: ${n} (must be between ${min} and ${max})`);
  }
  return n;
}

export async function findFreePort(startPort, host = "127.0.0.1", attempts = 25) {
  for (let i = 0; i < attempts; i++) {
    const port = startPort + i;
    const free = await new Promise((resolve) => {
      const srv = createServer();
      srv.once("error", () => resolve(false));
      srv.once("listening", () => srv.close(() => resolve(true)));
      srv.listen(port, host);
    });
    if (free) return port;
  }
  throw new Error(`No free port found starting at ${startPort}`);
}
