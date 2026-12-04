// Pure helpers behind the Releases and Settings pages, and the sample-data guarantee.
// Run on the test machine: npm test (Node 22 with type stripping).
import { test } from "node:test";
import assert from "node:assert/strict";
import { mockOps } from "../src/ops/mockOps.ts";
import { approvers, counts, csvQuery, filterReleases, shortHash, targetLabel } from "../src/ops/releases.ts";
import type { ReleaseRecord } from "../src/ops/types.ts";
import { guardApproverName, nameProblem, setActing } from "../src/names.ts";

function rec(over: Partial<ReleaseRecord>): ReleaseRecord {
  return {
    id: "job_1", job_id: "job_1", draft_id: "d1", part_number: "BRK-100", part_revision: "A", description: "",
    draft_revision: 1, requested_by: "a.smith", requested_at: "2026-11-01T10:00:00Z", approved_by: "a.smith",
    approved_at: "2026-11-01T09:00:00Z", approval_auth: "proxy", content_sha256: "ab".repeat(32),
    released_at: "2026-11-01T10:00:05Z", finished_at: "2026-11-01T10:00:05Z",
    target: { backend: "http", instance: "https://carbon.example.com", app_url: null, recorded: true },
    carbon: { item_id: "i1", make_method_id: "m1", inspection_plan_id: "p1", operations: 3 },
    links: { part: null, make_method: null, inspection_plan: null }, result: "released", reason: null, state: "done",
    readback_diff: [], warnings: [], attachments: { files: [], drawing: "attached", drawing_withheld: null, notes: [] },
    ...over,
  };
}

test("sample data seeds only mock-ERP releases with zero readback diff and project filtering", async () => {
  const r = await mockOps.listReleases();
  assert.ok(r.releases.length >= 3);
  assert.equal(r.total, r.releases.length);
  for (const row of r.releases) {
    assert.equal(row.target.backend, "mock");
    assert.deepEqual(row.readback_diff, []);
    assert.equal(row.result, "released");
  }
  const bk = await mockOps.listReleases({ project: "Bracket Kit" });
  assert.ok(bk.releases.length >= 1);
  assert.ok(bk.releases.every((row) => row.project === "Bracket Kit"));
});

test("sample connection reads as a mock with no secrets", async () => {
  const c = await mockOps.connection();
  assert.equal(c.carbon.is_mock, true);
  assert.equal(c.carbon.api_key_set, false);
  assert.equal(c.shop.configured, false);
  assert.equal((await mockOps.testConnection()).ok, false);
});

test("filters by part, approver and result", () => {
  const rows = [rec({ id: "1" }), rec({ id: "2", part_number: "PLT-9", approved_by: "b.jones", result: "failed", reason: "x" }),
    rec({ id: "3", result: "refused", approved_by: null })];
  assert.deepEqual(filterReleases(rows, { part: "plt", approver: "", result: "" }).map((r) => r.id), ["2"]);
  assert.deepEqual(filterReleases(rows, { part: "", approver: "A.Smith", result: "" }).map((r) => r.id), ["1"]);
  assert.deepEqual(filterReleases(rows, { part: "", approver: "", result: "refused" }).map((r) => r.id), ["3"]);
  assert.deepEqual(approvers(rows), ["a.smith", "b.jones"]);
  assert.deepEqual(counts(rows), { released: 1, refused: 1, failed: 1, in_progress: 0 });
  assert.equal(csvQuery({ part: " BRK ", approver: "", result: "failed" }), "?part=BRK&result=failed");
  assert.equal(csvQuery({ part: "", approver: "", result: "" }), "");
  assert.equal(shortHash(null), "—");
  assert.equal(targetLabel(rec({}).target), "ERP API · https://carbon.example.com");
  assert.equal(targetLabel(rec({}).target, "MES"), "MES API · https://carbon.example.com");
});

test("typed names: empty or script-like names are refused", () => {
  for (const ok of ["j.engineer", "Jane O'Neil", "Zoë Müller", "R2 (QA)"]) assert.equal(nameProblem(ok), null, ok);
  for (const bad of ["", "  ", "<script>alert(1)</script>", "javascript:alert(1)", "=HYPERLINK(1)", "@x", "-1", "1234", "a\nb", "x".repeat(81)]) {
    assert.ok(nameProblem(bad), bad);
  }
  setActing(true, "<img src=x>");
  assert.throws(() => guardApproverName(), /person's name/);
  setActing(true, "j.engineer");
  assert.doesNotThrow(() => guardApproverName());
  setActing(false, "");  // signed in through the proxy: the field is not used
  assert.doesNotThrow(() => guardApproverName());
});
