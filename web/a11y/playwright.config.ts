import { defineConfig } from "@playwright/test";

// Run through `npm run a11y` (a11y/run.mjs builds and serves the mock app first).
// Contrast does not depend on the GPU: software GL keeps the run the same on every machine.
export default defineConfig({
  testDir: ".",
  testMatch: /.*\.spec\.ts/,
  workers: 1,
  fullyParallel: false,
  retries: 0,
  timeout: 120_000,
  reporter: [["list"]],
  outputDir: "../test-results/a11y",
  use: {
    baseURL: process.env.A11Y_BASE ?? "http://127.0.0.1:8894",
    viewport: { width: 1600, height: 900 },
    deviceScaleFactor: 1,
    reducedMotion: "reduce", // no mid-animation colours (the app turns animations off for it)
    launchOptions: { args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"] },
  },
});
