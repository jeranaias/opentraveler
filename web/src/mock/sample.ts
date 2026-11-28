// Sample drafts for VITE_MOCK=1: the hero parts in examples/hero, drafted by the
// real geometry, routing and inspection stages (web/scripts/hero_mock.py, run on
// the test machine). Each folder in ./hero holds draft.json, model.glb (one node per
// B-rep face), drawing.svg and thumbnails.
//
// The review state on top (who confirmed what, statuses) is scripted here so the
// list shows drafts at every stage; every scripted change is in the audit log.

import type { Draft } from "../types";

const drafts = import.meta.glob<Draft>("./hero/*/draft.json", { eager: true, import: "default" });
const glbs = import.meta.glob<string>("./hero/*/model.glb", { eager: true, query: "?url", import: "default" });
const svgs = import.meta.glob<string>("./hero/*/drawing.svg", { query: "?raw", import: "default" });
const thumbs = import.meta.glob<string>("./hero/*/thumb*.png", { eager: true, query: "?url", import: "default" });

const clone = <T,>(x: T): T => JSON.parse(JSON.stringify(x)) as T;
const folderOf = (path: string) => path.split("/")[2];

export const HERO = "robot_elbow_bracket";

export interface HeroFiles { glb: string; svg: () => Promise<string>; thumb: { light: string; dark: string } }

export const heroFiles: Record<string, HeroFiles> = {};
for (const p of Object.keys(drafts)) {
  const f = folderOf(p);
  heroFiles[f] = {
    glb: glbs[`./hero/${f}/model.glb`],
    svg: svgs[`./hero/${f}/drawing.svg`],
    thumb: { light: thumbs[`./hero/${f}/thumb.png`], dark: thumbs[`./hero/${f}/thumb_dark.png`] },
  };
}

export function heroDraft(folder: string): Draft {
  const d = drafts[`./hero/${folder}/draft.json`];
  if (!d) throw new Error(`no hero draft ${folder}`);
  return clone(d);
}

export const heroFolders = Object.keys(drafts).map(folderOf);

type Redrafts = Record<string, { routing: Draft["routing"]; inspection: Draft["inspection"] }>;
const redrafts = import.meta.glob<Redrafts>("./hero/*/redraft.json", { import: "default" });

/** The pipeline's re-draft of a hero part at lot size `qty`, when one was generated. */
export async function heroRedraft(folder: string, qty: number): Promise<Redrafts[string] | null> {
  const load = redrafts[`./hero/${folder}/redraft.json`];
  if (!load) return null;
  const all = await load();
  return all[String(qty)] ? clone(all[String(qty)]) : null;
}

export type Stage = "drafted" | "in_review" | "approved" | "released";

/** Status and update time per hero part, newest first in the list. */
export const SCRIPT: Record<string, { stage: Stage; at: string; lot?: number; keepFlags?: number }> = {
  robot_elbow_bracket: { stage: "in_review", at: "2026-11-27T09:12:00Z", keepFlags: 4 },
  sheet_enclosure: { stage: "drafted", at: "2026-11-27T08:40:00Z" },
  heatsink_block: { stage: "in_review", at: "2026-11-27T07:55:00Z", keepFlags: 6 },
  gearbox_housing: { stage: "drafted", at: "2026-11-26T16:20:00Z" },
  quad_motor_mount: { stage: "approved", at: "2026-11-26T11:05:00Z" },
  welded_bracket: { stage: "approved", at: "2026-11-25T15:30:00Z" },
  spindle_shaft: { stage: "released", at: "2026-11-24T13:20:00Z" },
  pump_hub: { stage: "released", at: "2026-11-21T10:45:00Z" },
};

export const draftId = (d: Draft) => `d-${d.part.part_number.toLowerCase().replace(/[^a-z0-9]/g, "")}`;
