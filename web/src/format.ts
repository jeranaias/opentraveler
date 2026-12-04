import type { SamplingRule } from "./types";

export const fmt = (n: number | null | undefined, d = 2) => (n == null || Number.isNaN(n) ? "—" : n.toFixed(d));
export const fmtMin = (n: number) => fmt(n, 1);

export function fmtTol(plus: number, minus: number, dOrUnit: number | string = 2, unit?: string): string {
  const u = typeof dOrUnit === "string" ? dOrUnit : unit;
  const explicitD = typeof dOrUnit === "number" ? dOrUnit : undefined;
  const maxMag = Math.max(Math.abs(plus), Math.abs(minus));
  const dec = u === "kg"
    ? Math.max(explicitD ?? 4, 4)
    : explicitD != null
      ? (explicitD === 2 && u == null && maxMag > 0 && maxMag < 0.01 ? 4 : explicitD)
      : (maxMag > 0 && maxMag < 0.01 ? 4 : 2);
  const suffix = u === "kg" ? " kg" : u === "deg" ? "°" : u === "ea" ? " ea" : "";
  if (Math.abs(plus - minus) < 1e-9) return `±${plus.toFixed(dec)}${suffix}`;
  return `+${plus.toFixed(dec)} / −${minus.toFixed(dec)}${suffix}`;
}

export function fmtCost(amount: number | null | undefined, currency?: string | null): string {
  if (amount == null || Number.isNaN(amount)) return "—";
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
    default: return String((s as SamplingRule).kind);
  }
}

export function fmtTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function fmtAgo(iso: string | null | undefined): string {
  if (!iso) return "";
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return "";
  const s = Math.round((Date.now() - t) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

export function parseNum(s: string): number | null {
  const v = Number(s.trim().replace(",", "."));
  return s.trim() === "" || Number.isNaN(v) ? null : v;
}
