// Sample drafts for VITE_MOCK=1: the hero parts in examples/hero, drafted by the
// real geometry, routing and inspection stages (web/scripts/hero_mock.py, run on
// the test machine). Each folder in ./hero holds draft.json, model.glb (one node per
// B-rep face), drawing.svg and thumbnails.
//
// Every sample starts as drafted, with nothing in its history but the "drafted"
// event: no seeded confirmations, answers, approvals or releases. Approved and
// released only come from a real action in this session, by a named person.

import type { Draft } from "../types";
import { hash32 } from "./sha256";

const drafts = import.meta.glob<Draft>("./hero/*/draft.json", { eager: true, import: "default" });
const glbs = import.meta.glob<string>("./hero/*/model.glb", { eager: true, query: "?url", import: "default" });
const svgs = import.meta.glob<string>("./hero/*/drawing.svg", { query: "?raw", import: "default" });
const thumbs = import.meta.glob<string>("./hero/*/thumb*.png", { eager: true, query: "?url", import: "default" });

const clone = <T,>(x: T): T => JSON.parse(JSON.stringify(x)) as T;
const folderOf = (path: string): string => {
  const m = /^\.?\/hero\/([^/]+)\//.exec(path);
  if (!m) throw new Error(`Invalid hero asset path: ${path}`);
  return m[1];
};

export const HERO = "robot_elbow_bracket";

export interface HeroFiles {
  readonly glb: string;
  readonly svg: () => Promise<string>;
  readonly thumb: { readonly light: string; readonly dark: string };
}

const files: Record<string, HeroFiles> = {};
for (const p of Object.keys(drafts)) {
  const f = folderOf(p);
  const glb = glbs[`./hero/${f}/model.glb`];
  const svg = svgs[`./hero/${f}/drawing.svg`];
  const light = thumbs[`./hero/${f}/thumb.png`];
  const dark = thumbs[`./hero/${f}/thumb_dark.png`];
  if (!glb || !svg || !light || !dark) {
    throw new Error(`Incomplete hero asset bundle for '${f}': expected model.glb, drawing.svg, thumb.png, thumb_dark.png`);
  }
  files[f] = Object.freeze({
    glb,
    svg,
    thumb: Object.freeze({ light, dark }),
  });
}
export const heroFiles: Readonly<Record<string, HeroFiles>> = Object.freeze(files);

export function heroDraft(folder: string): Draft | null {
  const d = drafts[`./hero/${folder}/draft.json`];
  return d ? clone(d) : null;
}

export const heroFolders = Object.keys(drafts).map(folderOf);

type Redrafts = Record<string, { routing: Draft["routing"]; inspection: Draft["inspection"] }>;
const redrafts = import.meta.glob<Redrafts>("./hero/*/redraft.json", { import: "default" });

/** The pipeline's re-draft of a hero part at lot size `qty`, when one was generated. */
export async function heroRedraft(folder: string, qty: number): Promise<Redrafts[string] | null> {
  const n = Math.trunc(Number(qty));
  if (!Number.isFinite(n) || n < 1) return null;
  const load = redrafts[`./hero/${folder}/redraft.json`];
  if (!load) return null;
  const all = await load();
  const hit = all[String(n)];
  if (!hit) {
    console.warn(`[sample] redraft.json exists for '${folder}' but has no entry for qty=${n}`);
    return null;
  }
  return clone(hit);
}

/** When each sample was drafted (the list's order, newest first). */
export const DRAFTED_AT: Record<string, string> = {
  robot_elbow_bracket: "2026-12-03T10:12:00Z",
  uav_avionics_tray: "2026-12-03T09:45:00Z",
  sheet_enclosure: "2026-12-03T08:40:00Z",
  uav_wing_rib: "2026-12-02T17:30:00Z",
  heatsink_block: "2026-12-02T16:55:00Z",
  gearbox_housing: "2026-12-02T14:20:00Z",
  uav_motor_firewall: "2026-12-02T11:40:00Z",
  quad_motor_mount: "2026-12-01T15:05:00Z",
  welded_bracket: "2026-12-01T12:30:00Z",
  spindle_shaft: "2026-11-30T13:20:00Z",
  pump_hub: "2026-11-29T10:45:00Z",
};

const missingDates = heroFolders.filter((f) => !(f in DRAFTED_AT));
const extraDates = Object.keys(DRAFTED_AT).filter((f) => !heroFolders.includes(f));
if (missingDates.length || extraDates.length) {
  throw new Error(`DRAFTED_AT parity mismatch: missing=[${missingDates.join(",")}] extra=[${extraDates.join(",")}]`);
}

export function draftId(d: Draft, existingIds?: ReadonlySet<string>): string {
  const raw = String(d?.part?.part_number ?? "").trim();
  if (!raw) throw new Error("Cannot compute draftId: missing part_number");
  const slug = raw.toLowerCase().replace(/[^a-z0-9]/g, "");
  if (!slug) return `d-${hash32(raw).toString(16).padStart(8, "0")}`;
  const candidate = `d-${slug}`;
  if (existingIds?.has(candidate)) {
    return `${candidate}-${hash32(raw).toString(16).padStart(8, "0").slice(0, 4)}`;
  }
  return candidate;
}
