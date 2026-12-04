// Release register helpers (pure: no DOM, no fetch), shared by the page and the tests.

import type { ReleaseOutcome, ReleaseRecord } from "./types";

export type ReleaseSort = "requested" | "project" | "part" | "result";

export interface ReleaseFilter {
  part: string;
  approver: string;
  result: "" | ReleaseOutcome;
  project?: string;
  q?: string;
  sort?: ReleaseSort;
}

export const OUTCOME_LABEL: Record<ReleaseOutcome, string> = {
  released: "Released", refused: "Refused", failed: "Failed", in_progress: "In progress",
};

export function filterReleases(rows: ReleaseRecord[], f: ReleaseFilter): ReleaseRecord[] {
  const p = f.part.trim().toLowerCase();
  const a = f.approver.trim().toLowerCase();
  const proj = (f.project ?? "").trim();
  const words = (f.q ?? "").trim().toLowerCase().split(/\s+/).filter(Boolean);
  const out = rows.filter((r) =>
    (!p || (r.part_number ?? "").toLowerCase().includes(p))
    && (!a || (r.approved_by ?? "").toLowerCase() === a)
    && (!f.result || r.result === f.result)
    && (!proj || (r.project ?? "").trim() === proj)
    && (!words.length || words.every((w) => [
      r.part_number ?? "", r.description ?? "", r.project ?? "",
      r.approved_by ?? "", r.requested_by ?? "", r.reason ?? "",
    ].some((x) => x.toLowerCase().includes(w)))));
  const sort = f.sort ?? "requested";
  if (sort === "project") {
    return [...out].sort((x, y) => (x.project ?? "").localeCompare(y.project ?? "")
      || (x.part_number ?? "").localeCompare(y.part_number ?? "")
      || x.id.localeCompare(y.id));
  }
  if (sort === "part") {
    return [...out].sort((x, y) => (x.part_number ?? "").localeCompare(y.part_number ?? "") || x.id.localeCompare(y.id));
  }
  if (sort === "result") {
    return [...out].sort((x, y) => x.result.localeCompare(y.result) || (y.requested_at ?? "").localeCompare(x.requested_at ?? ""));
  }
  return out;
}

/** Distinct approver names, for the filter. */
export function approvers(rows: ReleaseRecord[]): string[] {
  return [...new Set(rows.map((r) => r.approved_by).filter((x): x is string => !!x))].sort((x, y) => x.localeCompare(y));
}

/** Query string for GET /releases.csv with the same filters as the page. */
export function csvQuery(f: ReleaseFilter): string {
  const q = new URLSearchParams();
  if (f.part.trim()) q.set("part", f.part.trim());
  if (f.approver.trim()) q.set("approver", f.approver.trim());
  if (f.result) q.set("result", f.result);
  if (f.project?.trim()) q.set("project", f.project.trim());
  if (f.q?.trim()) q.set("q", f.q.trim());
  if (f.sort && f.sort !== "requested") q.set("sort", f.sort);
  const s = q.toString();
  return s ? `?${s}` : "";
}

/** Short form of a content hash for the table; the full hash is in the title and the CSV. */
export function shortHash(h: string | null): string {
  return h ? `${h.slice(0, 10)}…` : "—";
}

export function targetLabel(t: ReleaseRecord["target"], erpLabel: string = "ERP"): string {
  const kind = t.backend === "http" ? `${erpLabel} API` : t.backend === "db" ? `${erpLabel} DB (test)` : t.backend === "mock" ? "Mock" : t.backend ?? "—";
  return t.instance ? `${kind} · ${t.instance}` : kind;
}

export function counts(rows: ReleaseRecord[]): Record<ReleaseOutcome, number> {
  const c: Record<ReleaseOutcome, number> = { released: 0, refused: 0, failed: 0, in_progress: 0 };
  for (const r of rows) c[r.result] += 1;
  return c;
}
