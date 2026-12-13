// Geometric tolerances (form, orientation, runout, location) are shown as a feature
// control frame, e.g. "⏥ 0.05" or "⌖ ⌀0.5 | A | B", never as a ± size tolerance.
// Ordered longest / most specific pattern first so "total runout" matches before "runout".
const SYMBOLS: [RegExp, string][] = [
  [/profile of a surface|surface profile/i, '⌓'],
  [/total runout/i, '⌰'],
  [/perpendicularity/i, '⟂'],
  [/true position|\bposition dia/i, '⌖'],
  [/concentricity/i, '◎'],
  [/cylindricity/i, '⌭'],
  [/straightness/i, '⏤'],
  [/parallelism/i, '∥'],
  [/circularity|roundness/i, '○'],
  [/angularity/i, '∠'],
  [/flatness/i, '⏥'],
  [/runout/i, '↗'],
];

export interface Frame { symbol: string; zone: string; datums: string[]; text: string }

function parseDatums(words: string): string[] {
  const tok = '[A-Za-z]{1,2}\\d*(?:\\s*-\\s*[A-Za-z]{1,2}\\d*)?';
  const pipe = words.match(new RegExp(`\\|\\s*(${tok}(?:\\s*\\|\\s*${tok})*)`));
  if (pipe) {
    return pipe[1]
      .split('|')
      .map((s) => s.replace(/\s+/g, '').toUpperCase())
      .filter(Boolean);
  }
  const to = words.match(/datums?\s+([A-Za-z]{1,2}\d*(?:\s*(?:-|–|,|\band\b)\s*[A-Za-z]{1,2}\d*)*)/i);
  if (to) {
    // Split comma / "and" separated datum lists; preserve uppercase common datums like "A-B"
    // unless explicitly joined as a range/list in prose without pipe context.
    return to[1]
      .split(/\s*(?:,|\band\b)\s*/i)
      .flatMap((part) => {
        const cleaned = part.replace(/\s+/g, '').replace(/–/g, '-').toUpperCase();
        return cleaned.includes('-') ? cleaned.split('-').filter(Boolean) : [cleaned];
      })
      .filter(Boolean);
  }
  const common = words.match(/\b([A-Z]{1,2}\d*-[A-Z]{1,2}\d*)\b/);
  return common ? [common[1].replace(/\s+/g, '')] : [];
}

/** A feature control frame for a tolerance row, or null when it is a size tolerance. */
export function frame(t: { feature?: string; description?: string; note?: string | null; nominal?: number; plus?: number; minus?: number }): Frame | null {
  const words = `${t.feature ?? ''} ${t.description ?? ''} ${t.note ?? ''}`;
  const hit = SYMBOLS.find(([re]) => re.test(words));
  if (!hit) return null;
  // A geometric tolerance has zero nominal (or omitted); nonzero nominal is a real size/location tolerance.
  if (t.nominal !== undefined && t.nominal !== null && t.nominal !== 0) return null;
  if (typeof t.plus !== 'number' || !Number.isFinite(t.plus) || t.plus < 0) return null;
  const dia = /\bdia\b|⌀|Ø/i.test(words) && hit[1] === '⌖';
  const zone = `${dia ? '⌀' : ''}${t.plus}`;
  const datums = parseDatums(words);
  return { symbol: hit[1], zone, datums, text: [`${hit[1]} ${zone}`, ...datums].join(' | ') };
}

/** Tolerance text for a size row. A thread (zero +/- on its nominal size) is checked
 *  with a go / no-go thread gauge to its class, so it never reads "±0". */
export function tolText(t: { feature?: string; description?: string; note?: string | null; plus?: number; minus?: number }): string {
  const words = `${t.feature ?? ''} ${t.description ?? ''} ${t.note ?? ''}`;
  const hasPlus = typeof t.plus === 'number' && Number.isFinite(t.plus);
  const hasMinus = typeof t.minus === 'number' && Number.isFinite(t.minus);
  const p = hasPlus ? Math.abs(t.plus!) : 0;
  const m = hasMinus ? Math.abs(t.minus!) : 0;

  if ((!hasPlus && !hasMinus) || (p === 0 && m === 0)) {
    const cls = words.match(/(?:M[\d.]+(?:x[\d.]+)?-(\d[GHgh](?:\d[GHgh])?)|\bUN(?:C|F|EF|S)?[-\s]+(\d[ABab])\b)/);
    const threadClass = cls?.[1] ?? cls?.[2];
    return /thread/i.test(words)
      ? `thread gauge ${threadClass ?? '(class unspecified)'}`
      : 'basic';
  }
  if (hasPlus && !hasMinus) return `+${p} / -0`;
  if (!hasPlus && hasMinus) return `+0 / -${m}`;
  return Math.abs(p - m) < 1e-9 ? `±${p}` : `+${p} / -${m}`;
}
