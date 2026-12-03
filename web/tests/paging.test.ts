// The virtual grid's math and the cursor-page merge behind the parts list.
// Run: npm test (Node 22+ with type stripping).
import { test } from "node:test";
import assert from "node:assert/strict";
import { appendPage, gridMetrics, moveIndex, nextLimit, pool, refreshHead, scrollToRow, shallowSame, visibleRows } from "../src/paging.ts";

type R = { id: string; v?: number; o?: { a: number } };
const ids = (rs: R[]) => rs.map((r) => r.id).join(",");

test("columns follow repeat(auto-fill, minmax(296px, 1fr)) with 16px gaps", () => {
  assert.equal(gridMetrics(296, 296, 16, 166).cols, 1);
  assert.equal(gridMetrics(607, 296, 16, 166).cols, 1);
  assert.equal(gridMetrics(608, 296, 16, 166).cols, 2);
  assert.equal(gridMetrics(1392, 296, 16, 166).cols, 4);
  assert.equal(gridMetrics(100, 296, 16, 166).cols, 1, "never fewer than one column");
  const m = gridMetrics(1392, 296, 16, 166);
  assert.equal(m.colW, (1392 - 3 * 16) / 4);
  assert.equal(m.cardH, Math.round((m.colW - 2) * 10 / 16 + 3 + 166));
  assert.equal(m.rowH, m.cardH + 16);
});

test("visible rows: the viewport window plus overscan, clamped to the grid", () => {
  assert.deepEqual(visibleRows(0, 900, 200, 300, 100, 2), { start: 0, end: 5 });
  // scrolled so row 10 is at the top of the viewport
  assert.deepEqual(visibleRows(200 + 3000, 900, 200, 300, 100, 2), { start: 8, end: 16 });
  assert.deepEqual(visibleRows(1e9, 900, 0, 300, 100, 2), { start: 100, end: 100 });
  assert.deepEqual(visibleRows(0, 900, 0, 300, 0, 2), { start: 0, end: 0 });
  assert.deepEqual(visibleRows(0, 900, 0, 0, 10, 2), { start: 0, end: 0 });
});

test("arrow keys move by one card or one row, clamped", () => {
  assert.equal(moveIndex(-1, "ArrowRight", 4, 10), 0, "no focus yet: the first card");
  assert.equal(moveIndex(1, "ArrowDown", 4, 10), 5);
  assert.equal(moveIndex(8, "ArrowDown", 4, 10), 9);
  assert.equal(moveIndex(2, "ArrowUp", 4, 10), 0);
  assert.equal(moveIndex(3, "j", 4, 10), 4);
  assert.equal(moveIndex(3, "k", 4, 10), 2);
  assert.equal(moveIndex(3, "x", 4, 10), null);
  assert.equal(moveIndex(3, "ArrowDown", 4, 0), null);
});

test("scrollToRow brings a row fully into view, or leaves the scroll alone", () => {
  // rows 316 px (300 card + 16 gap), grid starts at 100, viewport 900 tall
  assert.equal(scrollToRow(0, 0, 900, 100, 316, 16), null);
  assert.equal(scrollToRow(5, 0, 900, 100, 316, 16), 100 + 5 * 316 + 300 - 900 + 16);
  assert.equal(scrollToRow(1, 2000, 900, 100, 316, 16), 100 + 316 - 16);
});

test("appendPage keeps loaded rows in place, takes fresh copies and skips repeats", () => {
  const loaded: R[] = [{ id: "a", v: 1 }, { id: "b", v: 1 }];
  const out = appendPage(loaded, [{ id: "b", v: 2 }, { id: "c" }, { id: "c" }]);
  assert.equal(ids(out), "a,b,c");
  assert.equal(out[1].v, 2);
  assert.equal(appendPage(loaded, []), loaded);
});

test("refreshHead: new first page, then the loaded tail without repeats; unchanged rows keep identity", () => {
  const a = { id: "a", v: 1 }, b = { id: "b", v: 1, o: { a: 1 } }, c = { id: "c", v: 1 }, d = { id: "d", v: 1 };
  const loaded: R[] = [a, b, c, d];
  // "d" was updated and moved to the top; "b" is unchanged (equal values, new object)
  const fresh: R[] = [{ id: "d", v: 2 }, { id: "a", v: 1 }, { id: "b", v: 1, o: { a: 1 } }];
  const out = refreshHead(loaded, fresh);
  assert.equal(ids(out), "d,a,b,c");
  assert.equal(out[1], a, "unchanged row keeps its object");
  assert.equal(out[2], b, "nested equal values count as unchanged");
  assert.equal(out[0].v, 2);
  assert.equal(ids(refreshHead([], fresh)), "d,a,b");
});

test("shallowSame compares one level, nested objects by value", () => {
  assert.ok(shallowSame({ a: 1, t: { x: "1" } }, { a: 1, t: { x: "1" } }));
  assert.ok(!shallowSame<Record<string, unknown>>({ a: 1 }, { a: 1, b: 2 }));
  assert.ok(!shallowSame({ a: 1, t: { x: "1" } }, { a: 1, t: { x: "2" } }));
});

test("nextLimit asks for enough rows to reach the window, within bounds", () => {
  assert.equal(nextLimit(60, 70, 60, 240), 70);
  assert.equal(nextLimit(60, 40, 60, 240), 60);
  assert.equal(nextLimit(60, 900, 60, 240), 240);
});

test("pool keeps at most n in flight and reports each result", async () => {
  let live = 0, peak = 0;
  const seen: number[] = [];
  const out = await pool([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 3, async (x) => {
    live++; peak = Math.max(peak, live);
    await new Promise((r) => setTimeout(r, 5 + (x % 3) * 3));
    live--;
    return x * 2;
  }, (r) => seen.push(r));
  assert.equal(peak, 3);
  assert.deepEqual(out, [2, 4, 6, 8, 10, 12, 14, 16, 18, 20]);
  assert.equal(seen.length, 10);
  const stop = { aborted: false };
  const few = await pool([1, 2, 3, 4, 5], 1, async (x) => { if (x === 2) stop.aborted = true; return x; }, undefined, stop);
  assert.equal(few.filter((x) => x != null).length, 2);
});
