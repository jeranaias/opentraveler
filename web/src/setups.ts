// Machining setups and feature colours, derived from the draft only.

import type { Draft, FeatureKind, Operation, Vec3 } from "./types";

export interface SetupGroup {
  idx: number;
  /** outward access direction of the features machined in this setup (Feature.axis) */
  axis: Vec3;
  axisLabel: string;
  ops: Operation[];
  faces: number[];
}

export function axisName(a: Vec3): string | null {
  const comps: [string, number][] = [["X", a.x], ["Y", a.y], ["Z", a.z]];
  const [n, v] = comps.reduce((best, c) => (Math.abs(c[1]) > Math.abs(best[1]) ? c : best));
  if (!Number.isFinite(v) || Math.abs(v) < 1e-9) return null;
  return `${v < 0 ? "-" : "+"}${n}`;
}

const setupBySeqCache = new WeakMap<SetupGroup[], Map<number, SetupGroup>>();

/** Ops grouped by the principal direction their features are reached from. */
export function machiningSetups(d: Draft): SetupGroup[] {
  const byId = new Map((d.geometry?.features ?? []).map((f) => [f.id, f]));
  const groups: SetupGroup[] = [];
  const faceSets = new Map<SetupGroup, Set<number>>();
  const bySeq = new Map<number, SetupGroup>();
  for (const op of d.routing?.operations ?? []) {
    const fids = op.feature_ids ?? [];
    const axes = fids.map((f) => byId.get(f)?.axis).filter((a): a is Vec3 => !!a);
    if (!axes.length) continue;
    // most common principal direction among the op's features
    const tally = new Map<string, { n: number; a: Vec3 }>();
    for (const a of axes) {
      const k = axisName(a);
      if (!k) continue;
      const t = tally.get(k);
      tally.set(k, { n: (t?.n ?? 0) + 1, a: t?.a ?? a });
    }
    if (!tally.size) continue;
    const [label, best] = [...tally.entries()].sort((a, b) => b[1].n - a[1].n)[0];
    let g = groups.find((x) => x.axisLabel === label);
    if (!g) {
      g = { idx: groups.length, axis: best.a, axisLabel: label, ops: [], faces: [] };
      groups.push(g);
      faceSets.set(g, new Set());
    }
    g.ops.push(op);
    if (!bySeq.has(op.seq)) bySeq.set(op.seq, g);
    const seen = faceSets.get(g)!;
    for (const fid of fids) for (const face of byId.get(fid)?.face_ids ?? []) seen.add(face);
  }
  for (const g of groups) g.faces = [...(faceSets.get(g) ?? [])];
  setupBySeqCache.set(groups, bySeq);
  return groups;
}

export function setupOf(groups: SetupGroup[], seq: number): SetupGroup | null {
  const cached = setupBySeqCache.get(groups);
  if (cached) return cached.get(seq) ?? null;
  return groups.find((g) => g.ops.some((o) => o.seq === seq)) ?? null;
}

/** Categorical colours for setups (validated against both themes' viewport backgrounds). */
export const SETUP_COLORS = ["#2f7fd8", "#d9822b", "#2aa876", "#9b5de5", "#d6457a", "#1aa3b8"];
export const setupColor = (i: number) => SETUP_COLORS[i % SETUP_COLORS.length];

export const KIND_LABEL: Record<FeatureKind, string> = {
  through_hole: "Through hole", blind_hole: "Blind hole", threaded_hole: "Threaded hole", counterbore: "Counterbore",
  pocket: "Pocket", slot: "Slot", step: "Step", planar_face: "Planar face", outer_profile: "Outer profile",
  turned_diameter: "Turned diameter", chamfer: "Chamfer", fillet: "Fillet", bend: "Bend", gusset: "Gusset", weld: "Weld", plate: "Plate",
};

export const kindLabel = (k: FeatureKind | string) =>
  Object.prototype.hasOwnProperty.call(KIND_LABEL, k) ? KIND_LABEL[k as FeatureKind] : String(k).replace(/_/g, " ");

/** Feature-kind families share a hue so a part reads at a glance. */
const KIND_COLOR: Record<FeatureKind, string> = {
  through_hole: "#2f7fd8", blind_hole: "#4f9be8", threaded_hole: "#1aa3b8", counterbore: "#5b6ee1",
  pocket: "#9b5de5", slot: "#c05ad1", step: "#2aa876",
  planar_face: "#8aa0b4", outer_profile: "#7d8b99", turned_diameter: "#d9822b",
  chamfer: "#e0a43a", fillet: "#d6a85c", bend: "#d6457a", gusset: "#b0567a", weld: "#c2410c", plate: "#9a6b4f",
};
export const kindColor = (k: FeatureKind) => (Object.prototype.hasOwnProperty.call(KIND_COLOR, k) ? KIND_COLOR[k] : "#8aa0b4");

/** Elapsed minutes for an op over a lot: setup + lot x the longer of labor run and machine time. */
export function opElapsed(o: Operation, lot: number): { setup: number; run: number } {
  const n = (v: unknown) => (typeof v === "number" && Number.isFinite(v) && v >= 0 ? v : 0);
  const qty = Number.isFinite(lot) ? Math.max(1, lot) : 1;
  return { setup: n(o.setup_min), run: qty * Math.max(n(o.run_min_per_part), n(o.machine_min_per_part)) };
}

export function fmtDuration(min: number): string {
  if (!Number.isFinite(min) || min < 0) return "—";
  if (min < 10) return `${min.toFixed(1)} min`;
  const t = Math.round(min);
  if (t < 60) return `${t} min`;
  const h = Math.floor(t / 60), m = t - h * 60;
  return m ? `${h} h ${m} min` : `${h} h`;
}
