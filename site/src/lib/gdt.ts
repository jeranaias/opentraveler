// Geometric tolerances (form, orientation, runout, location) are shown as a feature
// control frame, e.g. "⏥ 0.05" or "⌖ ⌀0.5 | A | B", never as a ± size tolerance.
const SYMBOLS: [RegExp, string][] = [
  [/total runout/i, '⌰'],
  [/runout/i, '↗'],
  [/true position|\bposition dia/i, '⌖'],
  [/flatness/i, '⏥'],
  [/perpendicularity/i, '⟂'],
  [/parallelism/i, '∥'],
  [/angularity/i, '∠'],
  [/cylindricity/i, '⌭'],
  [/circularity|roundness/i, '○'],
  [/straightness/i, '⏤'],
  [/concentricity/i, '◎'],
  [/profile of a surface|surface profile/i, '⌓'],
];

export interface Frame { symbol: string; zone: string; datums: string[]; text: string }

/** A feature control frame for a tolerance row, or null when it is a size tolerance. */
export function frame(t: { feature?: string; description?: string; note?: string | null; nominal?: number; plus?: number; minus?: number }): Frame | null {
  const words = `${t.feature ?? ''} ${t.description ?? ''} ${t.note ?? ''}`;
  const hit = SYMBOLS.find(([re]) => re.test(words));
  if (!hit) return null;
  // a geometric tolerance has a zero nominal and the zone as its plus value
  if (t.nominal !== 0 && !/true position/i.test(words)) return null;
  const dia = /\bdia\b|⌀|Ø/i.test(words) && hit[1] === '⌖';
  const zone = `${dia ? '⌀' : ''}${Number(t.plus ?? 0)}`;
  const datums: string[] = [];
  const pipe = words.match(/\|\s*([A-Z](?:\s*\|\s*[A-Z])*)/);
  if (pipe) datums.push(...pipe[1].split('|').map((s) => s.trim()));
  else {
    const to = words.match(/datum\s+([A-Z](?:\s*-\s*[A-Z])?)/) ?? words.match(/\b([A-Z]-[A-Z])\b/);
    if (to) datums.push(to[1].replace(/\s/g, ''));
  }
  return { symbol: hit[1], zone, datums, text: [`${hit[1]} ${zone}`, ...datums].join(' | ') };
}

/** Tolerance text for a size row. A thread (zero +/- on its nominal size) is checked
 *  with a go / no-go thread gauge to its class, so it never reads "±0". */
export function tolText(t: { feature?: string; description?: string; note?: string | null; plus?: number; minus?: number }): string {
  const words = `${t.feature ?? ''} ${t.description ?? ''} ${t.note ?? ''}`;
  if (!t.plus && !t.minus) {
    const cls = words.match(/M[\d.]+x[\d.]+-(\d[GHgh]|\d[gh]\d[gh])/)?.[1];
    return /thread/i.test(words) ? `thread gauge${cls ? ` ${cls}` : ''}` : 'basic';
  }
  return t.plus === t.minus ? `±${t.plus}` : `+${t.plus} / -${t.minus}`;
}
