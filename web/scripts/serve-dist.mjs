// Minimal static server for a built dist/ (no dependencies), used to show the
// mock build on loopback by default, or LAN with `--public` (`vite preview`
// inside WSL is only reachable on localhost).
// usage: node serve-dist.mjs <dist> [port] [host] [--public]
import { createReadStream } from "node:fs";
import { realpath, stat } from "node:fs/promises";
import { createServer } from "node:http";
import { extname, join, resolve, sep } from "node:path";
import { pathToFileURL } from "node:url";

const MAX_SERVE_BYTES = 256 * 1024 * 1024;
const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "::1"]);

export const TYPES = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".mjs": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".webp": "image/webp",
  ".ico": "image/x-icon",
  ".json": "application/json; charset=utf-8",
  ".map": "application/json; charset=utf-8",
  ".wasm": "application/wasm",
  ".woff2": "font/woff2",
  ".glb": "model/gltf-binary",
  ".txt": "text/plain; charset=utf-8",
};

function isContained(baseReal, targetReal) {
  return targetReal === baseReal || targetReal.startsWith(baseReal.endsWith(sep) ? baseReal : baseReal + sep);
}

export async function createStaticServer(distDir) {
  const root = await realpath(resolve(distDir));
  const server = createServer(async (req, res) => {
    const method = (req.method ?? "GET").toUpperCase();
    const rawUrl = req.url ?? "/";
    const finishLog = (status) => {
      console.log(`${method} ${rawUrl} -> ${status}`);
    };
    try {
      if (method !== "GET" && method !== "HEAD") {
        res.writeHead(405, { Allow: "GET, HEAD" }).end();
        finishLog(405);
        return;
      }

      const rawPathPart = rawUrl.split("?")[0].split("#")[0];
      let decodedRawPath;
      try {
        decodedRawPath = decodeURIComponent(rawPathPart);
      } catch {
        res.writeHead(400, { "Content-Type": "text/plain; charset=utf-8" }).end("400 Bad Request");
        finishLog(400);
        return;
      }
      if (decodedRawPath.includes("\0")) {
        res.writeHead(400, { "Content-Type": "text/plain; charset=utf-8" }).end("400 Bad Request");
        finishLog(400);
        return;
      }
      if (decodedRawPath.includes("\\") || decodedRawPath.split("/").some((seg) => seg === "..")) {
        res.writeHead(403, { "Content-Type": "text/plain; charset=utf-8" }).end("403 Forbidden");
        finishLog(403);
        return;
      }

      const url = new URL(rawUrl, "http://127.0.0.1");
      const pathname = decodeURIComponent(url.pathname);

      const rel = pathname.replace(/^\/+/, "");
      let candidate = resolve(root, rel);
      if (!isContained(root, candidate)) {
        res.writeHead(403, { "Content-Type": "text/plain; charset=utf-8" }).end("403 Forbidden");
        finishLog(403);
        return;
      }

      let st = await stat(candidate).catch(() => null);
      if (st && st.isDirectory()) {
        candidate = join(candidate, "index.html");
        st = await stat(candidate).catch(() => null);
      } else if (!st) {
        const ext = extname(candidate);
        const acceptsHtml = String(req.headers.accept ?? "").includes("text/html") || !req.headers.accept;
        if (!ext && acceptsHtml) {
          candidate = join(root, "index.html");
          st = await stat(candidate).catch(() => null);
        }
      }

      if (!st || !st.isFile()) {
        res.writeHead(404, { "Content-Type": "application/json; charset=utf-8" }).end('{"error":"not found"}');
        finishLog(404);
        return;
      }

      const realTarget = await realpath(candidate).catch(() => null);
      if (!realTarget || !isContained(root, realTarget)) {
        res.writeHead(403, { "Content-Type": "text/plain; charset=utf-8" }).end("403 Forbidden");
        finishLog(403);
        return;
      }

      if (st.size > MAX_SERVE_BYTES) {
        res.writeHead(413, { "Content-Type": "text/plain; charset=utf-8" }).end("413 Payload Too Large");
        finishLog(413);
        return;
      }

      const headers = {
        "Content-Type": TYPES[extname(realTarget).toLowerCase()] ?? "application/octet-stream",
        "Content-Length": String(st.size),
        "Cache-Control": "no-cache",
      };
      if (method === "HEAD") {
        res.writeHead(200, headers).end();
        finishLog(200);
        return;
      }

      res.writeHead(200, headers);
      finishLog(200);
      await new Promise((resolveStream, rejectStream) => {
        const stream = createReadStream(realTarget);
        stream.on("error", rejectStream);
        res.on("close", resolveStream);
        res.on("finish", resolveStream);
        stream.pipe(res);
      });
    } catch {
      if (!res.headersSent) {
        res.writeHead(500, { "Content-Type": "text/plain; charset=utf-8" }).end("500 Internal Server Error");
        finishLog(500);
      } else if (!res.destroyed) {
        res.destroy();
      }
    }
  });

  server.on("clientError", (err, socket) => {
    if (err.code === "ECONNRESET" || !socket.writable) return;
    socket.end("HTTP/1.1 400 Bad Request\r\n\r\n");
  });

  return { server, root };
}

async function main() {
  const flags = new Set(process.argv.slice(2).filter((a) => a.startsWith("--")));
  const pos = process.argv.slice(2).filter((a) => !a.startsWith("--"));
  const distDir = pos[0] ?? "dist";
  const port = pos[1] !== undefined ? Number(pos[1]) : 5180;
  const host = pos[2] ?? "127.0.0.1";
  const allowPublic = flags.has("--public") || process.env.SERVE_PUBLIC === "1";

  if (!Number.isInteger(port) || port < 0 || port > 65535) {
    console.error(`invalid port: ${pos[1]}`);
    process.exit(2);
  }
  if (!LOOPBACK_HOSTS.has(host) && !allowPublic) {
    console.error(`refusing non-loopback host "${host}" without --public`);
    process.exit(2);
  }

  process.on("unhandledRejection", (reason) => {
    console.error("unhandledRejection in serve-dist:", reason);
  });

  const { server, root } = await createStaticServer(distDir);
  server.on("error", (err) => {
    console.error(`serve-dist server error: ${err instanceof Error ? err.message : String(err)}`);
    process.exit(1);
  });

  const shutdown = () => {
    server.close(() => process.exit(0));
    setTimeout(() => process.exit(1), 2000).unref();
  };
  process.on("SIGINT", shutdown);
  process.on("SIGTERM", shutdown);

  server.listen(port, host, () => console.log(`serving ${root} on http://${host}:${port}`));
}

const isMain = process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href;
if (isMain) {
  await main();
}
