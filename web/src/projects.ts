// Multi-project state, URL persistence, sorting, filtering and dashboard types
// (pure module: no React or browser-only side effects, testable directly in Node).

export type ProjectSort = "name" | "parts" | "updated" | "readiness" | "decisions";
export type AsmSort = "updated" | "project" | "root" | "checks" | "ops";
export type ShopSort = "default" | "usage" | "projects" | "name";

export interface ProjectCheckBadge {
  id: string;
  name: string;
  ok: boolean;
  waived?: boolean;
  severity: string;
  findings: number;
}

export interface ProjectAssemblyItem {
  id: string;
  root: string;
  revision: string;
  description: string;
  project?: string | null;
  status: string;
  ops: number;
  parts: number;
  open_questions: number;
  checks_total: number;
  checks_passed: number;
  checks_waived: number;
  checks_failed: number;
  checks_unwaived_failed?: number;
  updated_at: string;
  checks: ProjectCheckBadge[];
}

export interface ProjectDashboard {
  name: string;
  readiness_pct: number;
  updated_at: string | null;
  parts: {
    total: number;
    drafted: number;
    in_review: number;
    review: number;
    approved: number;
    releasing: number;
    released: number;
    failed: number;
    pending: number;
    decisions: number;
    questions: number;
  };
  drawings: {
    total: number;
    accepted: number;
    attached: number;
    not_required: number;
    checking: number;
    pending: number;
    critical: number;
    major: number;
  };
  assemblies: {
    total: number;
    drafted: number;
    in_review: number;
    approved: number;
    released: number;
    ops: number;
    parts: number;
    checks_total: number;
    checks_passed: number;
    checks_waived: number;
    checks_failed: number;
    checks_blocking: number;
    open_questions: number;
    items: ProjectAssemblyItem[];
  };
  releases: {
    total: number;
    released: number;
    refused: number;
    failed: number;
    in_progress: number;
  };
  shop: {
    work_centers: string[];
    materials: string[];
    finishes: string[];
    families: string[];
    work_center_counts: Record<string, number>;
    material_counts: Record<string, number>;
    finish_counts: Record<string, number>;
  };
}

export interface ProjectsOverview {
  projects: ProjectDashboard[];
  totals: ProjectDashboard;
  unassigned: { parts: number; assemblies: number; releases: number };
  selected: ProjectDashboard | null;
  count: number;
}

export interface ShopUsageEntry {
  count: number;
  parts: number;
  assemblies: number;
  projects: string[];
  project_count?: number;
}

export interface ShopUsage {
  project: string | null;
  projects: string[];
  work_centers: Record<string, ShopUsageEntry>;
  materials: Record<string, ShopUsageEntry>;
  finishes: Record<string, ShopUsageEntry>;
  families: Record<string, ShopUsageEntry>;
}

/** Split a hash route like "#/shop/materials?project=A&row=X" into base path and query params. */
export function splitHash(hash: string): { path: string; params: URLSearchParams } {
  const clean = hash && hash.startsWith("#") ? hash : hash ? `#${hash}` : "#/";
  const qIdx = clean.indexOf("?");
  if (qIdx < 0) return { path: clean || "#/", params: new URLSearchParams() };
  return { path: clean.slice(0, qIdx) || "#/", params: new URLSearchParams(clean.slice(qIdx + 1)) };
}

/** Rebuild a hash string from base path and query params. */
export function buildHash(path: string, params: URLSearchParams): string {
  const base = path && path.startsWith("#") ? path : path ? `#${path}` : "#/";
  const qs = params.toString();
  return qs ? `${base}?${qs}` : base;
}

/** Read the persisted project filter from hash query (?project=...) or window search fallback. */
export function readProjectFromUrl(hash: string, search = ""): string {
  const { params } = splitHash(hash);
  const fromHash = params.get("project");
  if (fromHash != null) return fromHash.trim();
  if (search) {
    const sp = new URLSearchParams(search.startsWith("?") ? search.slice(1) : search);
    const fromSearch = sp.get("project");
    if (fromSearch != null) return fromSearch.trim();
  }
  return "";
}

/** Read any query parameter persisted in the hash (e.g. "q", "sort"). */
export function readHashParam(hash: string, key: string): string {
  return splitHash(hash).params.get(key) ?? "";
}

/** Return targetHash with ?project=... added (or removed when project is empty), preserving other params. */
export function withProjectHash(targetHash: string, project: string): string {
  const { path, params } = splitHash(targetHash);
  const trimmed = project.trim();
  if (trimmed) params.set("project", trimmed);
  else params.delete("project");
  return buildHash(path, params);
}

/** Update ?project=... in the current hash without losing the current section or other query parameters. */
export function setProjectInHash(currentHash: string, project: string): string {
  return withProjectHash(currentHash || "#/", project);
}

/** Update an arbitrary query param in the current hash. */
export function setHashParam(currentHash: string, key: string, value: string): string {
  const { path, params } = splitHash(currentHash || "#/");
  const v = value.trim();
  if (v) params.set(key, v);
  else params.delete(key);
  return buildHash(path, params);
}

/** Sort project dashboards deterministically. */
export function sortProjects(list: ProjectDashboard[], sort: ProjectSort): ProjectDashboard[] {
  const out = [...list];
  const byName = (a: ProjectDashboard, b: ProjectDashboard) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" });
  if (sort === "parts") return out.sort((a, b) => (b.parts.total - a.parts.total) || byName(a, b));
  if (sort === "updated") return out.sort((a, b) => (b.updated_at ?? "").localeCompare(a.updated_at ?? "") || byName(a, b));
  if (sort === "readiness") return out.sort((a, b) => (b.readiness_pct - a.readiness_pct) || byName(a, b));
  if (sort === "decisions") return out.sort((a, b) => (b.parts.decisions - a.parts.decisions) || byName(a, b));
  return out.sort(byName);
}

/** Filter projects by search words (matches name or assembly roots/descriptions). */
export function filterProjects(list: ProjectDashboard[], q: string): ProjectDashboard[] {
  const words = q.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return list;
  return list.filter((p) => {
    const hay = [
      p.name,
      ...p.assemblies.items.map((a) => `${a.root} ${a.description}`),
      ...p.shop.families,
    ].join(" ").toLowerCase();
    return words.every((w) => hay.includes(w));
  });
}

/** Look up usage entry for a shop row by id/code/name/aliases (case-insensitive fallback). */
export function lookupUsage(
  table: Record<string, ShopUsageEntry> | undefined,
  keys: (string | null | undefined)[],
): ShopUsageEntry | null {
  if (!table) return null;
  const cleanKeys = keys.map((k) => (k ?? "").trim()).filter(Boolean);
  for (const k of cleanKeys) {
    if (table[k]) return table[k];
  }
  const lowerKeys = cleanKeys.map((k) => k.toLowerCase());
  const norm = (s: string) => s.toLowerCase().replace(/[^a-z0-9]/g, "");
  const normKeys = cleanKeys.map(norm).filter(Boolean);
  let merged: ShopUsageEntry | null = null;
  for (const [tk, entry] of Object.entries(table)) {
    const tl = tk.toLowerCase();
    const tn = norm(tk);
    const match = lowerKeys.some((lk) => tl === lk)
      || (normKeys.length > 0 && normKeys.some((nk) => nk.length >= 3 && (tn === nk || tn.includes(nk) || nk.includes(tn))));
    if (!match) continue;
    if (!merged) {
      merged = { ...entry, projects: [...entry.projects] };
    } else {
      merged.count += entry.count;
      merged.parts += entry.parts;
      merged.assemblies += entry.assemblies;
      merged.project_count = (merged.project_count ?? 0) + (entry.project_count ?? 0);
      merged.projects = [...new Set([...merged.projects, ...entry.projects])].sort();
    }
  }
  return merged;
}

export interface FilteredShopRow<T> {
  row: T;
  origIdx: number;
  used: ShopUsageEntry | null;
}

/** Filter and sort shop rows while preserving each row's original index so edits never drop hidden rows. */
export function filterShopRows<T>(
  rows: T[],
  opts: {
    project: string;
    onlyUsed: boolean;
    q: string;
    sort: ShopSort;
    usage: Record<string, ShopUsageEntry> | undefined;
    getKeys: (r: T) => (string | null | undefined)[];
    getName: (r: T) => string;
    getSearchText: (r: T) => string;
  },
): FilteredShopRow<T>[] {
  const words = opts.q.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const mapped: FilteredShopRow<T>[] = [];
  rows.forEach((row, origIdx) => {
    const used = lookupUsage(opts.usage, opts.getKeys(row));
    if (opts.project && opts.onlyUsed && !used) return;
    if (words.length) {
      const hay = `${opts.getSearchText(row)} ${(used?.projects ?? []).join(" ")}`.toLowerCase();
      if (!words.every((w) => hay.includes(w))) return;
    }
    mapped.push({ row, origIdx, used });
  });

  if (opts.sort === "usage") {
    mapped.sort((a, b) => {
      const ca = opts.project ? (a.used?.project_count ?? a.used?.count ?? 0) : (a.used?.count ?? 0);
      const cb = opts.project ? (b.used?.project_count ?? b.used?.count ?? 0) : (b.used?.count ?? 0);
      return (cb - ca) || opts.getName(a.row).localeCompare(opts.getName(b.row));
    });
  } else if (opts.sort === "projects") {
    mapped.sort((a, b) => ((b.used?.projects.length ?? 0) - (a.used?.projects.length ?? 0))
      || ((b.used?.count ?? 0) - (a.used?.count ?? 0))
      || opts.getName(a.row).localeCompare(opts.getName(b.row)));
  } else if (opts.sort === "name") {
    mapped.sort((a, b) => opts.getName(a.row).localeCompare(opts.getName(b.row)));
  }
  return mapped;
}

/** Format a project count option label consistently across every screen. */
export function projectOptionLabel(p: ProjectDashboard, metric: "parts" | "assemblies" | "decisions" | "releases" | "shop"): string {
  if (metric === "assemblies") return `${p.name} (${p.assemblies.total})`;
  if (metric === "decisions") return `${p.name} (${p.parts.decisions})`;
  if (metric === "releases") return `${p.name} (${p.releases.total})`;
  if (metric === "shop") return `${p.name} (${p.shop.work_centers.length} WC · ${p.shop.materials.length} mat)`;
  return `${p.name} (${p.parts.total})`;
}
