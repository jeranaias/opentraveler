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

export function axisName(a: Vec3): string {
  const comps: [string, number][] = [["X", a.x], ["Y", a.y], ["Z", a.z]];
  const [n, v] = comps.reduce((best, c) => (Math.abs(c[1]) > Math.abs(best[1]) ? c : best));
  return `${v < 0 ? "−" : "+"}${n}`;
}

/** Ops grouped by the principal direction their features are reached from. */
export function machiningSetups(d: Draft): SetupGroup[] {
  const byId = new Map(d.geometry.features.map((f) => [f.id, f]));
  const groups: SetupGroup[] = [];
  for (const op of d.routing.operations) {
    const axes = op.feature_ids.map((f) => byId.get(f)?.axis).filter((a): a is Vec3 => !!a);
    if (!axes.length) continue;
    // most common principal direction among the op's features
    const tally = new Map<string, { n: number; a: Vec3 }>();
    for (const a of axes) { const k = axisName(a); const t = tally.get(k); tally.set(k, { n: (t?.n ?? 0) + 1, a: t?.a ?? a }); }
    const [label, best] = [...tally.entries()].sort((a, b) => b[1].n - a[1].n)[0];
    let g = groups.find((x) => x.axisLabel === label);
    if (!g) { g = { idx: groups.length, axis: best.a, axisLabel: label, ops: [], faces: [] }; groups.push(g); }
    g.ops.push(op);
    for (const fid of op.feature_ids) for (const face of byId.get(fid)?.face_ids ?? []) if (!g.faces.includes(face)) g.faces.push(face);
  }
  return groups;
}

export function setupOf(groups: SetupGroup[], seq: number): SetupGroup | null {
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

/** Feature-kind families share a hue so a part reads at a glance. */
const KIND_COLOR: Record<FeatureKind, string> = {
  through_hole: "#2f7fd8", blind_hole: "#4f9be8", threaded_hole: "#1aa3b8", counterbore: "#5b6ee1",
  pocket: "#9b5de5", slot: "#c05ad1", step: "#2aa876",
  planar_face: "#8aa0b4", outer_profile: "#7d8b99", turned_diameter: "#d9822b",
  chamfer: "#e0a43a", fillet: "#d6a85c", bend: "#d6457a", gusset: "#b0567a", weld: "#c2410c", plate: "#9a6b4f",
};
export const kindColor = (k: FeatureKind) => KIND_COLOR[k] ?? "#8aa0b4";

/** Elapsed minutes for an op over a lot: setup + lot x the longer of labor run and machine time. */
export function opElapsed(o: Operation, lot: number): { setup: number; run: number } {
  return { setup: o.setup_min, run: lot * Math.max(o.run_min_per_part, o.machine_min_per_part) };
}

export function fmtDuration(min: number): string {
  if (min < 60) return `${min.toFixed(min < 10 ? 1 : 0)} min`;
  const h = Math.floor(min / 60), m = Math.round(min - h * 60);
  return m ? `${h} h ${m} min` : `${h} h`;
}
