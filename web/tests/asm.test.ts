// Assembly page helpers on the sample cart (src/mock/asm/sample.json, written from the real
// API by web/scripts/asm_sample.py). Run: npm test.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DEFAULT_DIR, approveBlock, consumedBy, historyDetail, kitsByPartner, limitLabel, moveOp, opOwners, stepCamera, stepView } from "../src/asm/logic.ts";
import type { AssemblyView, Scene } from "../src/asm/types.ts";

const S = JSON.parse(readFileSync(new URL("../src/mock/asm/sample.json", import.meta.url), "utf-8")) as
  { view: AssemblyView; scene: Scene; sequenced: AssemblyView; sequenced_scene: Scene };

test("every op belongs to the sub-assembly it builds", () => {
  const own = opOwners(S.sequenced);
  const v = S.sequenced;
  const first = [...v.operations].sort((a, b) => a.seq - b.seq)[0];
  assert.equal(own.get(first.seq), "EX-CHS-200");
  const last = [...v.operations].sort((a, b) => b.seq - a.seq)[0];
  assert.equal(own.get(last.seq), v.root);
});

test("a step shows only its sub-assembly: earlier parts done, its own parts new", () => {
  const v = S.sequenced, sc = S.sequenced_scene;
  const ops = [...v.operations].sort((a, b) => a.seq - b.seq);
  const axleOp = ops.find((o) => o.title.toLowerCase().includes("axle") && o.title.toLowerCase().includes("wheel"))!;
  const sv = stepView(v, sc, axleOp.seq);
  assert.equal(sv.owner, "EX-AXL-300");
  const items = new Set([...sv.pieces.keys()].map((id) => sc.instances.find((i) => i.id === id)!.item));
  assert.ok(items.has("EX-WHL-302"));
  assert.ok(!items.has("EX-DECK-203"), "the chassis is not drawn on the axle's step");
  assert.ok([...sv.pieces.values()].includes("new"));
  // the last step shows the whole product with nothing hidden
  const end = stepView(v, sc, ops[ops.length - 1].seq);
  assert.equal(end.pieces.size, sc.instances.filter((i) => i.step != null).length);
});

test("approval is blocked by open questions, then by failing checks", () => {
  // the shipped sample is clean (nothing open, every check passing): it can be approved as it is
  assert.equal(approveBlock(S.view), null);
  const v = structuredClone(S.view);
  v.questions = [{ ...v.operations[0], id: "q1", code: "unsupported", text: "Nothing holds it", status: "open" } as never];
  assert.match(approveBlock(v) ?? "", /open question/);
  for (const q of v.questions) q.status = "answered";
  v.checks = v.checks.map((c) => ({ ...c, ok: true }));
  assert.equal(approveBlock(v), null);
  v.checks[0].ok = false;
  assert.match(approveBlock(v) ?? "", /ASM-01/);
  // a waived or warn rigor gate no longer blocks approval, while pending suggestions do
  v.checks[0].ok = true;
  v.checks.push({ id: "ASM-10", name: "Path", ok: false, severity: "major", findings: ["blocked"], refs: ["op:10"], mode: "block", waived: false, waivers: [] });
  assert.match(approveBlock(v) ?? "", /ASM-10/);
  v.checks[v.checks.length - 1].waived = true;
  assert.equal(approveBlock(v), null);
  v.suggestions = [{ id: "sug:path:10:L001", kind: "path", op: 10, line: "L001", summary: "path", value: {}, reason: "clear", confidence: "high", status: "suggested" }];
  assert.match(approveBlock(v) ?? "", /proposer suggestion/);
  v.suggestions[0].status = "confirmed";
  assert.equal(approveBlock(v), null);
  v.status = "released";
  assert.match(approveBlock(v) ?? "", /released/);
});

test("moving an op keeps every seq once", () => {
  const ops = S.view.operations;
  const order = moveOp(ops, 0, 2);
  assert.equal(order.length, ops.length);
  assert.deepEqual([...order].sort((a, b) => a - b), ops.map((o) => o.seq).sort((a, b) => a - b));
  assert.equal(order[2], [...ops].sort((a, b) => a.seq - b.seq)[0].seq);
  assert.deepEqual(moveOp(ops, 0, 99), [...ops].sort((a, b) => a.seq - b.seq).map((o) => o.seq));
});

test("kits group by partner with the unassigned last", () => {
  const groups = kitsByPartner(S.sequenced.kits);
  assert.deepEqual(groups.map(([p]) => p), ["Frame cell", "Kit-out cell"]);
  const mixed = kitsByPartner([...S.view.kits.slice(0, 1).map((k) => ({ ...k, partner: null })), ...S.sequenced.kits]);
  assert.equal(mixed[mixed.length - 1][0], "Unassigned");
});

test("consumed lines map to their op and limits read like the shop writes them", () => {
  const m = consumedBy(S.sequenced.operations);
  assert.ok(m.size >= S.sequenced.mbom.lines.length - 2);
  assert.equal(limitLabel({ nominal: 40, plus: 4, minus: 4, unit: "N.m" }), "40 ± 4 N.m");
  assert.equal(limitLabel({ nominal: 0, plus: 0.5, minus: 0, unit: "mm" }), "0 +0.5 / -0 mm");
  assert.equal(limitLabel({ limit_text: "pass" }), "pass");
});

test("the sample is synthetic: only EX- part numbers", () => {
  for (const pn of Object.keys(S.view.mbom.items)) assert.match(pn, /^EX-/);
});

test("history detail drops empty fields and the repeated who and when", () => {
  const row = { at: "2026-01-01T00:00:00Z", by: "a.reviewer", ncr: null, note: null, out_of_limit: [], status: "done", values: { "IP10-1": "pass" } };
  assert.equal(historyDetail(row), "status: done · values: IP10-1 pass");
  assert.equal(historyDetail(null), "");
  assert.equal(historyDetail("x"), "x");
});

test("the step view carries what holds each part, the active fixtures and the orientation", () => {
  const v = S.sequenced, sc = S.sequenced_scene;
  const ops = [...v.operations].sort((a, b) => a.seq - b.seq);
  const lay = stepView(v, sc, ops[0].seq);
  assert.deepEqual(lay.fixtures, ["EX-JIG-800"]);
  assert.equal(lay.orientation, "upright");
  assert.equal(lay.rotation.length, 9);
  assert.ok(Object.values(lay.supportedBy).some((by) => by.includes("Chassis bonding jig")));
  assert.deepEqual(lay.unsupported, {});
  // an op that lists no fixture keeps the one before it (the work did not move)
  const screw = ops.find((o) => o.title.startsWith("Screw the deck"))!;
  assert.deepEqual(screw.fixtures, []);
  assert.deepEqual(stepView(v, sc, screw.seq).fixtures, ["EX-JIG-800"]);
  // the finished cart rests on the floor
  assert.deepEqual(stepView(v, sc, ops[ops.length - 1].seq).restsOn, ["Shop floor"]);
});

test("the player looks from the side the parts come in from, or the side the step gives", () => {
  const step = (given: string[], paths: Record<string, number[][]>, camera: number[] | null = null) =>
    ({ paths, given, locate: {}, method: [], camera, clashes: [] });
  assert.deepEqual(stepCamera(undefined), DEFAULT_DIR);
  assert.deepEqual(stepCamera(step([], {}, [0, -1, 0.5])), [0, -1, 0.5]);
  // lowered straight down: no side, the default view
  assert.deepEqual(stepCamera(step(["L1"], { L1: [[0, 0, 120], [0, 0, 0]] })), DEFAULT_DIR);
  // slid in from the left tip (staged at -x): the camera stands on the -x side
  const [x, , z] = stepCamera(step(["L1"], { L1: [[-700, 0, 0], [0, 0, 0]] }));
  assert.ok(x < -0.9 && z > 0.5);
});
