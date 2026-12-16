import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

const LOOPBACK_HOSTS = new Set(["localhost", "127.0.0.1", "::1", "[::1]"]);

function escapeRegex(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function resolveApiTarget(env: Record<string, string | undefined>): string {
  // SECURITY: MFGR_API must never point to a production Carbon-connected API from a dev machine.
  const raw = (env.MFGR_API ?? "http://localhost:8000").trim() || "http://localhost:8000";
  let parsed: URL;
  try {
    parsed = new URL(raw);
  } catch {
    throw new Error(`Invalid MFGR_API URL: ${raw}`);
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error(`Unsupported MFGR_API protocol: ${parsed.protocol}`);
  }
  const allowRemote = env.MFGR_API_ALLOW_REMOTE === "1";
  if (!LOOPBACK_HOSTS.has(parsed.hostname.toLowerCase()) && !allowRemote) {
    throw new Error(
      `Refusing non-loopback MFGR_API host '${parsed.hostname}' without MFGR_API_ALLOW_REMOTE=1`,
    );
  }
  return parsed.toString().replace(/\/+$/, "");
}

function resolveApiBase(env: Record<string, string | undefined>): string {
  const raw = (env.VITE_API_BASE ?? "/api").trim();
  const base = (raw || "/api").replace(/\/+$/, "");
  return base || "/api";
}

// Dev: requests under VITE_API_BASE (default /api/*) are proxied to the FastAPI app (MFGR_API, default :8000)
// with the prefix stripped to match FastAPI's root-mounted routes.
// Production: VITE_API_BASE must match your reverse-proxy prefix (or "" / FastAPI origin if served without /api).
export default defineConfig(({ command, mode }) => {
  const env = { ...loadEnv(mode, process.cwd(), ""), ...process.env };
  const apiTarget = resolveApiTarget(env);
  const apiBase = resolveApiBase(env);
  const proxyPrefix = apiBase.startsWith("/") ? `^${escapeRegex(apiBase)}(?:/|$)` : "^/api(?:/|$)";
  const rewriteRe = apiBase.startsWith("/") ? new RegExp(`^${escapeRegex(apiBase)}`) : /^\/api/;

  if (command === "serve") {
    console.info(`[vite] API proxy ${apiBase}/* -> ${apiTarget}`);
  }

  return {
    plugins: [react()],
    server: {
      // Pin loopback by default so dev proxy is never accidentally exposed with --host unless overridden.
      host: "127.0.0.1",
      proxy: {
        [proxyPrefix]: {
          target: apiTarget,
          changeOrigin: true,
          timeout: 30_000,
          proxyTimeout: 30_000,
          rewrite: (p) => p.replace(rewriteRe, "") || "/",
          configure: (proxy) => {
            proxy.on("error", (err, _req, res) => {
              if ("headersSent" in res && !res.headersSent) {
                res.writeHead(502, { "Content-Type": "application/json" });
                res.end(JSON.stringify({ detail: `API proxy error: ${err.message}` }));
              }
            });
          },
        },
      },
    },
    build: {
      chunkSizeWarningLimit: 550,
      rollupOptions: {
        output: {
          manualChunks(id) {
            if (id.includes("node_modules/three/") || id.includes("node_modules\\three\\")) return "three-vendor";
            if (
              id.includes("node_modules/react") ||
              id.includes("node_modules\\react") ||
              id.includes("node_modules/@tanstack/") ||
              id.includes("node_modules\\@tanstack\\")
            ) {
              return "ui-vendor";
            }
            return undefined;
          },
        },
      },
    },
  };
});
