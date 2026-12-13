// Shared helpers for hero-part data (src/data/hero.json, written by scripts/sync-data.mjs).

export type MaterialFamily = 'stainless' | 'aluminium' | 'steel' | 'unknown';

export interface HeroRenderPart {
  img?: string | null;
  imgSm?: string | null;
  imgMd?: string | null;
  imgDark?: string | null;
  imgDarkSm?: string | null;
  imgDarkMd?: string | null;
  [key: string]: unknown;
}

/** Display tint by material family; matches examples/hero/make_all.py render colors. */
export const MATERIAL_TINTS: Record<MaterialFamily, string> = {
  stainless: '#c7c2b8',
  aluminium: '#ccd4de',
  steel: '#8f9cad',
  unknown: '#9aa3ad',
};

export function family(material: string | null | undefined): MaterialFamily {
  const m = (material ?? '').toLowerCase();
  if (m.includes('stainless')) return 'stainless';
  if (m.includes('alumin')) return 'aluminium';
  if (/(steel|iron|4140|42crmo4|s355|a36|1018|1045|\bc45\b)/.test(m)) return 'steel';
  return 'unknown';
}

export function tint(material: string | null | undefined): string {
  return MATERIAL_TINTS[family(material)];
}

/** Smallest available raster for a render key ('img' or 'imgDark'). */
export function src(part: HeroRenderPart | null | undefined, key: 'img' | 'imgDark', size: 'Sm' | 'Md' | '' = 'Sm'): string | null {
  if (!part) return null;
  const sized = size ? part[`${key}${size}`] : undefined;
  if (typeof sized === 'string' && sized.length > 0) return sized;
  const fallback = part[key];
  return typeof fallback === 'string' && fallback.length > 0 ? fallback : null;
}
