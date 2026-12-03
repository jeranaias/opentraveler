import { defineConfig } from "@playwright/test";

// Headless Chromium draws in software (SwiftShader) unless told to use the GPU. Users have GPUs,
// so on Windows the suite uses Direct3D 11 through ANGLE; PERF_GL=swiftshader forces software
// (rendering-bound budgets then measure the CPU raster, not the app).
const GL = process.env.PERF_GL ?? (process.platform === "win32" ? "d3d11" : "swiftshader");
const GL_ARGS = GL === "swiftshader"
  ? ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]
  : ["--use-gl=angle", `--use-angle=${GL}`, "--ignore-gpu-blocklist", "--enable-gpu-rasterization"];

// Run through `npm run perf` (perf/run.mjs builds and serves the mock app first).
export default defineConfig({
  testDir: ".",
  testMatch: /.*\.spec\.ts/,
  workers: 1,
  fullyParallel: false,
  retries: 0,
  timeout: 180_000,
  reporter: [["list"]],
  outputDir: "../test-results/perf",
  use: {
    baseURL: process.env.PERF_BASE ?? "http://127.0.0.1:8893",
    viewport: { width: 1600, height: 900 },
    deviceScaleFactor: 1,
    colorScheme: "light",
    launchOptions: { args: GL_ARGS },
  },
});
