import type { SamplingRule } from "./types";

export const fmt = (n: number | null | undefined, d = 2) => (n == null || !Number.isFinite(n) ? "—" : n.toFixed(d));
export const fmtMin = (n: number) => fmt(n, 1);

const UNIT_SUFFIX: Record<string, string> = {
  kg: " kg",
  deg: "°",
  ea: " ea",
  in: " in",
  min: " min",
  hr: " hr",
  mm: "",
};

export function fmtTol(plus: number, minus: number, dOrUnit: number | string = 2, unit?: string): string {
  if (!Number.isFinite(plus) || !Number.isFinite(minus)) return "—";
  const u = typeof dOrUnit === "string" ? dOrUnit : unit;
  const explicitD = typeof dOrUnit === "number" ? dOrUnit : undefined;
  const p = Math.abs(plus);
  const m = Math.abs(minus);
  const maxMag = Math.max(p, m);
  const autoDec = maxMag > 0 && maxMag < 0.01 ? 4 : 2;
  const dec = u === "kg"
    ? Math.max(explicitD ?? 4, 4)
    : explicitD != null
      ? (explicitD === 2 ? Math.max(explicitD, autoDec) : explicitD)
      : autoDec;
  const suffix = u == null ? "" : (Object.prototype.hasOwnProperty.call(UNIT_SUFFIX, u) ? UNIT_SUFFIX[u] : ` ${u}`);
  if (Math.abs(p - m) < 1e-9) return `±${p.toFixed(dec)}${suffix}`;
  return `+${p.toFixed(dec)} / −${m.toFixed(dec)}${suffix}`;
}

export function fmtCost(amount: number | null | undefined, currency?: string | null): string {
  if (amount == null || !Number.isFinite(amount)) return "—";
  const num = amount.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const cur = (currency ?? "").trim().toUpperCase();
  return cur ? `${cur} ${num}` : num;
}

export function fmtSampling(s: SamplingRule): string {
  switch (s.kind) {
    case "all": return "100%";
    case "first_last": return "First + last";
    case "every_n": return `1 in ${s.n ?? "?"}`;
    case "aql": return `AQL ${s.aql ?? "?"}`;
    default: return "Unknown sampling";
  }
}

export function fmtTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())} UTC`;
}

export function fmtAgo(iso: string | null | undefined): string {
  if (!iso) return "";
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return "";
  const s = Math.max(0, Math.round((Date.now() - t) / 1000));
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

export function parseNum(s: string): number | null {
  const t = s.trim().replace(/\s+/g, "");
  if (!t) return null;
  let norm = t;
  if (t.includes(".") && t.includes(",")) {
    norm = t.lastIndexOf(".") > t.lastIndexOf(",")
      ? t.replace(/,/g, "")
      : t.replace(/\./g, "").replace(",", ".");
  } else if (t.includes(",")) {
    norm = /^-?\d{1,3}(,\d{3})+$/.test(t) ? t.replace(/,/g, "") : t.replace(",", ".");
  }
  const v = Number(norm);
  return Number.isFinite(v) ? v : null;
}
