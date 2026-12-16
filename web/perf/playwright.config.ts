import { defineConfig } from "@playwright/test";
import {
  DEFAULT_PERF_CALIBRATED_GL,
  DEVICE_SCALE_FACTOR,
  VIEWPORT,
  glLaunchArgs,
  resolveGlBackend,
  validateLoopbackBase,
} from "../scripts/pw-shared.mjs";

// Default to SwiftShader across every host OS so perf budgets are calibrated on one deterministic
// renderer; override explicitly with PERF_GL=d3d11|vulkan|egl when measuring native GPU.
const GL = resolveGlBackend(process.env.PERF_GL, DEFAULT_PERF_CALIBRATED_GL);
const GL_ARGS = glLaunchArgs(GL);
const baseURL = validateLoopbackBase(process.env.PERF_BASE ?? "http://127.0.0.1:8893", "PERF_BASE");

// Run through `npm run perf` (perf/run.mjs builds and serves the mock app first).
export default defineConfig({
  testDir: ".",
  testMatch: /.*\.spec\.ts/,
  workers: 1,
  fullyParallel: false,
  retries: 0,
  timeout: 60_000,
  expect: { timeout: 15_000 },
  reporter: [["list"]],
  outputDir: "./.artifacts",
  use: {
    baseURL,
    viewport: VIEWPORT,
    deviceScaleFactor: DEVICE_SCALE_FACTOR,
    colorScheme: "light",
  },
  projects: [
    {
      name: "chromium",
      use: {
        launchOptions: { args: GL_ARGS },
      },
    },
  ],
});
