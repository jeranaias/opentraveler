// Hidden-line outline (examples/hero/site_assets.py) -> drafting SVG.
// Used at build time for the first part and in the browser for the others, so the
// markup is identical. Coordinates stay in millimetres; dimensions are the view's
// true overall size (orthographic projection), never typed in by hand.

export interface Outline {
  view: string;
  bbox: [number, number, number, number];
  width_mm: number;
  height_mm: number;
  visible: number[][];
  hidden: number[][];
}

export interface Prepared {
  W: number;
  H: number;
  rotated: boolean;
  width_mm: number;
  height_mm: number;
  visible: number[][]; // flat [x, y, ...] in sheet coords (y down), origin at the part's lower-left
  hidden: number[][];
}

/** Normalize to sheet coordinates; tall views are turned 90 degrees to fit a wide band. */
export function prepare(o: Outline): Prepared {
  const [rx0, ry0, rx1, ry1] = o.bbox;
  const x0 = Math.min(rx0, rx1), x1 = Math.max(rx0, rx1);
  const y0 = Math.min(ry0, ry1), y1 = Math.max(ry0, ry1);
  const dx = Math.max(x1 - x0, 1e-3);
  const dy = Math.max(y1 - y0, 1e-3);
  const rotated = dy > dx * 1.3;
  const W = rotated ? dy : dx;
  const H = rotated ? dx : dy;
  const validPoly = (p: number[]) =>
    Array.isArray(p) && p.length >= 4 && p.length % 2 === 0 && p.every(Number.isFinite);
  const map = (p: number[]) => {
    const out: number[] = new Array(p.length);
    for (let i = 0; i < p.length; i += 2) {
      const x = p[i] - x0, y = p[i + 1] - y0;
      // Non-rotated maps (x, y) -> (x, H - y) [det = -1 for SVG Y-down].
      // Rotated maps (x, y) -> (y, x) [det = -1], giving relative screen-space transform
      // [[0, 1], [1, 0]] * [[1, 0], [0, -1]]^-1 = [[0, -1], [1, 0]] (det = +1: pure 90 deg CW rotation, no mirror).
      if (rotated) { out[i] = y; out[i + 1] = x; }
      else { out[i] = x; out[i + 1] = H - y; }
    }
    return out;
  };
  return {
    W, H, rotated,
    width_mm: rotated ? o.height_mm : o.width_mm,
    height_mm: rotated ? o.width_mm : o.height_mm,
    visible: (o.visible ?? []).filter(validPoly).map(map),
    hidden: (o.hidden ?? []).filter(validPoly).map(map),
  };
}

const r1 = (v: number) => Math.round(v * 10) / 10;
const esc = (s: string) =>
  String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
const d = (p: number[]) => {
  if (!Array.isArray(p) || p.length < 4 || p.length % 2 !== 0 || !p.every(Number.isFinite)) return '';
  let s = `M${r1(p[0])} ${r1(p[1])}`;
  for (let i = 2; i < p.length; i += 2) s += `L${r1(p[i])} ${r1(p[i + 1])}`;
  return s;
};
const fmtMm = (v: number) => {
  const r = r1(v);
  return Math.abs(r - Math.round(r)) < 1e-9 ? String(Math.round(r)) : r.toFixed(1);
};

export function captionFrom(p: Pick<Prepared, 'rotated'>, view: string): string {
  return `View ${view}${p.rotated ? ', turned 90°' : ''} · hidden lines dashed · mm`;
}

/** One-line caption for the view, shown above the drawing. */
export function caption(o: Outline): string {
  const [rx0, ry0, rx1, ry1] = o.bbox;
  const dx = Math.abs(rx1 - rx0), dy = Math.abs(ry1 - ry0);
  return captionFrom({ rotated: dy > dx * 1.3 }, o.view);
}

export function outlineSvg(o: Outline, label: string): string {
  const p = prepare(o);
  const { W, H } = p;
  const M = Math.max(W, H, 1);
  const fs = M * 0.034;
  const gap = M * 0.03, off = M * 0.09, over = M * 0.025, a = fs * 0.75;
  const padL = M * 0.06, padT = M * 0.04;
  const vbW = Math.max(1, W + padL + off + fs * 2.2);
  const vbH = Math.max(1, H + padT + off + fs * 1.6);
  const vb = [-padL, -padT, vbW, vbH].map(r1).join(' ');
  // Draw order sweeps left to right by edge centre, so the view builds up like a pen pass
  // instead of scattering short edges across the sheet.
  const n = p.visible.length;
  const cx = p.visible.map((pts) => {
    if (pts.length < 2) return 0;
    let s = 0;
    for (let i = 0; i < pts.length; i += 2) s += pts[i];
    return s / (pts.length / 2);
  });
  const rank = new Array(n);
  cx.map((x, i) => [x, i]).sort((a, b) => a[0] - b[0]).forEach(([, i], k) => { rank[i] = k; });
  const vis = p.visible
    .map((pts, i) => {
      const pathD = d(pts);
      return pathD ? `<path class="v" pathLength="1" style="--i:${(rank[i] / Math.max(1, n - 1)).toFixed(3)}" d="${pathD}"/>` : '';
    })
    .join('');
  // faint full outline under the drawing strokes: the first frame is a ghost of the part, never stray fragments
  const ghostD = p.visible.map(d).filter(Boolean).join('');
  const ghost = ghostD ? `<path class="g" d="${ghostD}"/>` : '';
  const hidD = p.hidden.map(d).filter(Boolean).join('');
  const hid = hidD ? `<path class="h" d="${hidD}"/>` : '';
  const yd = H + off, xd = W + off;
  const arrowR = (x: number, y: number) => `M${r1(x)} ${r1(y)}l${r1(-a)} ${r1(-a / 3)}v${r1((2 * a) / 3)}z`;
  const arrowL = (x: number, y: number) => `M${r1(x)} ${r1(y)}l${r1(a)} ${r1(-a / 3)}v${r1((2 * a) / 3)}z`;
  const arrowD = (x: number, y: number) => `M${r1(x)} ${r1(y)}l${r1(-a / 3)} ${r1(-a)}h${r1((2 * a) / 3)}z`;
  const arrowU = (x: number, y: number) => `M${r1(x)} ${r1(y)}l${r1(-a / 3)} ${r1(a)}h${r1((2 * a) / 3)}z`;
  const aria = esc(`${label}: hidden-line view ${String(o.view ?? '').toLowerCase()}, ${fmtMm(p.width_mm)} by ${fmtMm(p.height_mm)} mm`);
  return `<svg class="outline" viewBox="${vb}" role="img" aria-label="${aria}" xmlns="http://www.w3.org/2000/svg">
<g class="lines">${ghost}${hid}${vis}</g>
<g class="dims">
<g class="ext"><path d="M0 ${r1(H + gap)}V${r1(yd + over)}M${r1(W)} ${r1(H + gap)}V${r1(yd + over)}M${r1(W + gap)} 0H${r1(xd + over)}M${r1(W + gap)} ${r1(H)}H${r1(xd + over)}"/></g>
<g class="dh"><path class="dl" d="M0 ${r1(yd)}H${r1(W)}"/><path class="ah" d="${arrowL(0, yd)}${arrowR(W, yd)}"/></g>
<g class="dv"><path class="dl" d="M${r1(xd)} 0V${r1(H)}"/><path class="ah" d="${arrowU(xd, 0)}${arrowD(xd, H)}"/></g>
</g>
<g class="t" font-size="${r1(fs)}" style="--fs:${r1(fs)}px">
<text x="${r1(W / 2)}" y="${r1(yd - fs * 0.45)}" text-anchor="middle">${fmtMm(p.width_mm)}</text>
<text transform="translate(${r1(xd - fs * 0.45)} ${r1(H / 2)}) rotate(-90)" text-anchor="middle">${fmtMm(p.height_mm)}</text>
</g>
</svg>`;
}

/** Segments for cursor snapping, in sheet coordinates. */
export function segments(p: Prepared): Float32Array {
  let n = 0;
  for (const pts of p.visible) {
    if (!Array.isArray(pts) || pts.length < 4 || pts.length % 2 !== 0) continue;
    n += pts.length / 2 - 1;
  }
  const out = new Float32Array(n * 4);
  let k = 0;
  for (const pts of p.visible) {
    if (!Array.isArray(pts) || pts.length < 4 || pts.length % 2 !== 0) continue;
    for (let i = 0; i + 3 < pts.length; i += 2) {
      out[k++] = pts[i]; out[k++] = pts[i + 1]; out[k++] = pts[i + 2]; out[k++] = pts[i + 3];
    }
  }
  return out;
}
