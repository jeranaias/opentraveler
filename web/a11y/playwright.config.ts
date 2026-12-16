import { defineConfig } from "@playwright/test";
import { DEVICE_SCALE_FACTOR, VIEWPORT, glLaunchArgs, validateLoopbackBase } from "../scripts/pw-shared.mjs";

const baseURL = validateLoopbackBase(process.env.A11Y_BASE ?? "http://127.0.0.1:8894", "A11Y_BASE");
const GL_ARGS = glLaunchArgs("swiftshader");

// Run through `npm run a11y` (a11y/run.mjs builds and serves the mock app first).
// Contrast does not depend on the GPU: software GL keeps the run the same on every machine.
export default defineConfig({
  testDir: ".",
  testMatch: /.*\.spec\.ts/,
  // A single shared JSONL sink (A11Y_RESULTS) and stateful mock server run sequentially.
  workers: 1,
  fullyParallel: false,
  retries: 0,
  timeout: 120_000,
  reporter: [["list"]],
  outputDir: "../test-results/a11y",
  use: {
    baseURL,
    viewport: VIEWPORT,
    deviceScaleFactor: DEVICE_SCALE_FACTOR,
    reducedMotion: "reduce", // no mid-animation colours (the app turns animations off for it)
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
