// Shared helpers for hero-part data (src/data/hero.json, written by scripts/sync-data.mjs).

/** Display tint by material family; same values as examples/hero/make_all.py uses for the renders. */
export function tint(material: string): string {
  const m = (material || '').toLowerCase();
  if (m.includes('stainless')) return '#c7c2b8';
  if (m.includes('alumin')) return '#ccd4de';
  return '#8f9cad';
}

export function family(material: string): string {
  const m = (material || '').toLowerCase();
  if (m.includes('stainless')) return 'stainless';
  if (m.includes('alumin')) return 'aluminium';
  return 'steel';
}

/** Smallest available raster for a render key ('img' or 'imgDark'). */
export function src(part: any, key: 'img' | 'imgDark', size: 'Sm' | 'Md' | '' = 'Sm'): string | null {
  return (size && part[`${key}${size}`]) || part[key] || null;
}
