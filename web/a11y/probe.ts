// In-page contrast probes for what axe-core does not check (WCAG 1.4.11 non-text contrast and
// text axe skips). Each function runs inside the page (page.evaluate), so it is self-contained.

export interface Finding { check: string; what: string; ratio: number; need: number; fg: string; bg: string }

/** Every helper the probes need, as one in-page function: returns the findings of `kind`. */
export function probe(arg: { kind: "fields" | "focus" | "sheet" | "tokens"; pairs?: [string, string, number, (number | string)?][] }): Finding[] {
  type RGBA = [number, number, number, number];
  const out: Finding[] = [];
  const parse = (s: string): RGBA | null => {
    s = s.trim();
    let m = /^rgba?\(([^)]+)\)$/.exec(s);
    if (m) {
      const p = m[1].split(/[\s,/]+/).filter(Boolean).map(Number);
      return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1];
    }
    m = /^color\(srgb\s+([^)]+)\)$/.exec(s);
    if (m) {
      const p = m[1].split(/[\s/]+/).filter(Boolean).map(Number);
      return [p[0] * 255, p[1] * 255, p[2] * 255, p.length > 3 ? p[3] : 1];
    }
    if (s === "transparent") return [0, 0, 0, 0];
    return null;
  };
  // any CSS colour (a var, a hex, color-mix) as rgba, through a probe element
  const probeEl = document.createElement("span");
  probeEl.style.display = "none";
  document.body.appendChild(probeEl);
  const resolve = (css: string): RGBA | null => {
    probeEl.style.color = "";
    probeEl.style.color = css;
    return parse(getComputedStyle(probeEl).color);
  };
  const blend = (top: RGBA, under: RGBA): RGBA => {
    const a = top[3];
    const u = under[3];
    const outA = a + u * (1 - a);
    if (outA <= 0) return [0, 0, 0, 0];
    return [
      (top[0] * a + under[0] * u * (1 - a)) / outA,
      (top[1] * a + under[1] * u * (1 - a)) / outA,
      (top[2] * a + under[2] * u * (1 - a)) / outA,
      outA,
    ];
  };
  const over = (top: RGBA, under: RGBA): RGBA => {
    const a = top[3];
    return [top[0] * a + under[0] * (1 - a), top[1] * a + under[1] * (1 - a), top[2] * a + under[2] * (1 - a), 1];
  };
  const lum = (c: RGBA) => {
    const f = (v: number) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2]);
  };
  const ratio = (a: RGBA, b: RGBA) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
  const hex = (c: RGBA) => "#" + c.slice(0, 3).map((v) => Math.round(v).toString(16).padStart(2, "0")).join("");
  const gradientBase = (img: string): RGBA | null => {
    if (!/gradient/.test(img)) return null;
    const cs = (img.match(/rgba?\([^)]+\)|color\(srgb[^)]+\)/g) ?? []).map(parse).filter((c): c is RGBA => !!c && c[3] > 0.5);
    if (!cs.length) return null;
    const n = cs.length;
    return [cs.reduce((s, c) => s + c[0], 0) / n, cs.reduce((s, c) => s + c[1], 0) / n, cs.reduce((s, c) => s + c[2], 0) / n, 1];
  };
  const layersBetween = (el: Element | null, stopAfter: Element | null): { layers: RGBA[]; hitOpaque: boolean } => {
    const layers: RGBA[] = [];
    let hitOpaque = false;
    for (let e = el; e; e = e.parentElement) {
      const st = getComputedStyle(e);
      const g = gradientBase(st.backgroundImage);
      if (g) { layers.push(g); hitOpaque = true; break; }
      const c = parse(st.backgroundColor);
      if (c && c[3] > 0) {
        layers.push(c);
        if (c[3] >= 1) { hitOpaque = true; break; }
      }
      if (e === stopAfter) break;
    }
    return { layers, hitOpaque };
  };
  /** The opaque colour painted behind `el`'s content (its own background included). */
  const bgOf = (el: Element | null): RGBA => {
    const { layers } = layersBetween(el, null);
    let acc: RGBA = resolve("Canvas") ?? [255, 255, 255, 1];
    for (let i = layers.length - 1; i >= 0; i--) acc = over(layers[i], acc);
    return acc;
  };
  const opacityOf = (el: Element): { a: number; outer: Element | null } => {
    let a = 1, outer: Element | null = null;
    for (let e: Element | null = el; e; e = e.parentElement) {
      const o = Number(getComputedStyle(e).opacity);
      if (o < 1) { a *= o; outer = e; }
    }
    return { a, outer };
  };
  const visible = (el: Element) => {
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 1 && r.height > 1 && st.visibility !== "hidden" && st.display !== "none" && r.bottom > 0 && r.top < innerHeight;
  };
  const name = (el: Element) => {
    const id = el.id ? `#${el.id}` : "";
    const cls = typeof el.className === "string" && el.className ? "." + el.className.trim().split(/\s+/).slice(0, 2).join(".") : "";
    const txt = (el.getAttribute("aria-label") || el.getAttribute("placeholder") || el.textContent || "").trim().slice(0, 30);
    return `${el.tagName.toLowerCase()}${id}${cls}${txt ? ` "${txt}"` : ""}`;
  };
  const add = (check: string, what: string, r: number, need: number, fg: RGBA, bg: RGBA) => {
    if (r + 1e-6 < need) out.push({ check, what, ratio: Math.round(r * 100) / 100, need, fg: hex(fg), bg: hex(bg) });
  };

  /** A control's boundary: its border (or fill) against what surrounds it. */
  const boundary = (el: Element) => {
    const st = getComputedStyle(el);
    const surround = bgOf(el.parentElement);
    const fill = bgOf(el);
    const bw = parseFloat(st.borderBottomWidth) || 0;
    const bc = parse(st.borderBottomColor);
    const border = bw > 0 && st.borderBottomStyle !== "none" && bc ? over(bc, surround) : surround;
    return { r: Math.max(ratio(border, surround), ratio(fill, surround)), border, surround };
  };

  try {
    if (arg.kind === "fields") {
      // text fields: the boundary (border or fill) at 3:1 against what surrounds the field
      const fields = [...document.querySelectorAll("input, select, textarea")].filter((el) => {
        const t = (el as HTMLInputElement).type;
        return !["checkbox", "radio", "hidden", "range", "file", "color"].includes(t) && visible(el);
      });
      for (const el of fields) {
        // a borderless input inside a bordered wrapper (a search box) is bounded by the wrapper
        const self = boundary(el);
        const box = self.r < 1.01 && el.parentElement && boundary(el.parentElement).r >= 1.01
          ? boundary(el.parentElement)
          : self;
        const { r, border, surround } = box;
        const fill = bgOf(el);
        const disabled = (el as HTMLInputElement).disabled;
        if (!disabled) add("field boundary", name(el), r, 3, border, surround);
        // placeholder text (axe does not read ::placeholder)
        if ((el as HTMLInputElement).placeholder && !(el as HTMLInputElement).value) {
          const pc = parse(getComputedStyle(el, "::placeholder").color);
          if (pc) add("placeholder text", name(el), ratio(over(pc, fill), fill), 4.5, over(pc, fill), fill);
        }
      }
      // disabled controls: WCAG exempts them, the app holds them to 3:1 so they still read
      const dis = [...document.querySelectorAll("button:disabled, input:disabled, select:disabled, textarea:disabled")].filter(visible);
      for (const el of dis) {
        if (!(el.textContent || (el as HTMLInputElement).value || "").trim()) continue;
        const fgc = parse(getComputedStyle(el).color);
        if (!fgc) continue;
        const { a, outer } = opacityOf(el);
        const back = outer ? bgOf(outer.parentElement) : bgOf(el);
        const { layers } = outer ? layersBetween(el, outer) : { layers: [] };
        let inner: RGBA = [0, 0, 0, 0];
        for (let i = layers.length - 1; i >= 0; i--) inner = blend(layers[i], inner);
        const innerFg = blend(fgc, inner);
        const f = over([innerFg[0], innerFg[1], innerFg[2], innerFg[3] * a], back);
        const b = over([inner[0], inner[1], inner[2], inner[3] * a], back);
        add("disabled text", name(el), ratio(f, b), 3, f, b);
      }
    }

    if (arg.kind === "focus") {
      const el = document.activeElement;
      if (el && el !== document.body && visible(el)) {
        const st = getComputedStyle(el);
        const surround = bgOf(el.parentElement);
        const own = bgOf(el);
        if (st.outlineStyle !== "none" && parseFloat(st.outlineWidth) > 0) {
          const oc = parse(st.outlineColor);
          if (oc) {
            // the ring sits on the surround (offset outside) and must also stand off the control
            const ring = over(oc, surround);
            add("focus ring", name(el), Math.min(ratio(ring, surround), Math.max(ratio(ring, own), ratio(own, surround))), 3, ring, surround);
          }
        } else {
          // no outline: the indicator is the focused border (its own, or its wrapper's on
          // :focus-within), which must stand off the surround at 3:1
          const pick = (e: Element) => {
            const s2 = getComputedStyle(e);
            const bc = parse(s2.borderBottomColor);
            if (!bc || !(parseFloat(s2.borderBottomWidth) > 0) || s2.borderBottomStyle === "none") return null;
            const sur = bgOf(e.parentElement);
            return { c: over(bc, sur), sur };
          };
          let ind = pick(el);
          if ((!ind || ratio(ind.c, ind.sur) < 1.01) && el.parentElement?.matches(":focus-within")) ind = pick(el.parentElement) ?? ind;
          if (!ind) add("focus ring", `${name(el)} (no visible indicator)`, 1, 3, own, surround);
          else add("focus ring", `${name(el)} (border)`, ratio(ind.c, ind.sur), 3, ind.c, ind.sur);
        }
      }
    }

    if (arg.kind === "sheet") {
      // the drawing preview: every line and text on the sheet stands off the paper
      const svg = document.querySelector(".drawing .sheet svg");
      if (svg) {
        const host = svg.closest(".sheet") as Element;
        const rect = svg.querySelector("rect");
        const rf = rect ? parse(getComputedStyle(rect).fill) : null;
        const paper = rf && rf[3] > 0 ? over(rf, bgOf(host)) : bgOf(host);
        const seen = new Set<string>();
        for (const el of svg.querySelectorAll("line, polyline, polygon, path, circle, ellipse, rect, text")) {
          if (el === rect) continue;
          const st = getComputedStyle(el);
          if (st.display === "none" || st.visibility === "hidden" || Number(st.opacity) === 0) continue;
          const isText = el.tagName.toLowerCase() === "text";
          let ground = paper;
          if (isText) {
            // balloon numbers sit on their circle
            const circ = el.parentElement?.querySelector(":scope > circle:last-of-type");
            const cf = circ ? parse(getComputedStyle(circ).fill) : null;
            if (cf && cf[3] > 0) ground = over(cf, paper);
          }
          const paint = parse(isText ? st.fill : st.stroke);
          if (!paint || paint[3] === 0 || (!isText && (parseFloat(st.strokeWidth) || 0) === 0)) continue;
          const rawOp = isText ? st.fillOpacity : st.strokeOpacity;
          const parsedOp = rawOp === "" || rawOp == null ? 1 : Number(rawOp);
          const so = Number.isFinite(parsedOp) ? parsedOp : 1;
          const c = over([...paint.slice(0, 3), paint[3] * so] as RGBA, ground);
          const key = `${isText}:${hex(c)}:${hex(ground)}`;
          if (seen.has(key)) continue;
          seen.add(key);
          add(isText ? "sheet text" : "sheet line", `${el.tagName.toLowerCase()}${el.closest(".balloon") ? " (balloon)" : ""}`,
            ratio(c, ground), isText ? 4.5 : 3, c, ground);
        }
      }
    }

    if (arg.kind === "tokens") {
      // theme tokens drawn where axe cannot see them (WebGL, chart marks): [fg, bg, need, fg opacity]
      for (const [fs, b, need, alpha] of arg.pairs ?? []) {
        // "a||b": either colour standing off the background is enough (fill or edge); the
        // opacity applies to the last option
        const opts = fs.split("||");
        let best: { r: number; fg: RGBA; bg: RGBA } | null = null;
        for (const [i, f] of opts.entries()) {
          const v = (x: string) => (x.startsWith("--") ? `var(${x})` : x);
          const bc = resolve(v(b)), fc = resolve(v(f));
          if (!bc || !fc) continue;
          // the opacity: a number or a token (--edge-opacity)
          let al = 1;
          if (typeof alpha === "string") {
            const raw = getComputedStyle(document.documentElement).getPropertyValue(alpha).trim();
            if (raw !== "") {
              const parsed = Number(raw);
              if (!Number.isFinite(parsed)) {
                out.push({ check: "token", what: `${alpha}: invalid opacity "${raw}"`, ratio: 0, need, fg: "", bg: "" });
                al = Number.NaN;
                break;
              }
              al = parsed;
            }
          } else if (alpha !== undefined) {
            al = alpha;
          }
          const a = i === opts.length - 1 ? al : 1;
          const fg = over([...fc.slice(0, 3), fc[3] * a] as RGBA, bc);
          const r = ratio(fg, bc);
          if (!best || r > best.r) best = { r, fg, bg: bc };
        }
        if (Number.isNaN(best?.r)) continue;
        if (!best) { out.push({ check: "token", what: `${fs} on ${b}: not defined`, ratio: 0, need, fg: "", bg: "" }); continue; }
        add("token", `${fs} on ${b}`, best.r, need, best.fg, best.bg);
      }
    }
  } finally {
    probeEl.remove();
  }
  return out;
}

/** The rendered part against the viewport, from two screenshots of the 3D canvas (base64 PNG):
 * the stage with the model hidden, and with the model shown (the floor hidden in both). A pixel
 * is the part's where the two differ; anti-aliased rims are dropped (a part pixel needs all 8
 * neighbours to be part too). Returns the contrast of the part's pixels against the background
 * behind each one, at low percentiles: the darkest-lit faces. */
export async function stageContrast(arg: { bg: string; part: string }): Promise<{ n: number; p1: number; p2: number; p5: number; p50: number }> {
  const read = async (b64: string) => {
    const img = await createImageBitmap(await (await fetch(`data:image/png;base64,${b64}`)).blob());
    try {
      const cv = new OffscreenCanvas(img.width, img.height);
      const g = cv.getContext("2d")!;
      g.drawImage(img, 0, 0);
      return g.getImageData(0, 0, img.width, img.height);
    } finally {
      img.close();
    }
  };
  const [a, b] = [await read(arg.bg), await read(arg.part)];
  if (a.width !== b.width || a.height !== b.height) {
    throw new Error(`stageContrast dimension mismatch: ${a.width}x${a.height} vs ${b.width}x${b.height}`);
  }
  const W = a.width, H = a.height;
  const lin = (v: number) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
  const L = (d: Uint8ClampedArray, i: number) => 0.2126 * lin(d[i]) + 0.7152 * lin(d[i + 1]) + 0.0722 * lin(d[i + 2]);
  const part = new Uint8Array(W * H);
  for (let p = 0; p < W * H; p++) {
    const i = p * 4;
    part[p] = Math.abs(a.data[i] - b.data[i]) + Math.abs(a.data[i + 1] - b.data[i + 1]) + Math.abs(a.data[i + 2] - b.data[i + 2]) > 6 ? 1 : 0;
  }
  const rs: number[] = [];
  for (let y = 1; y < H - 1; y++) {
    for (let x = 1; x < W - 1; x++) {
      const p = y * W + x;
      if (!part[p]) continue;
      let all = true;
      for (let dy = -1; dy <= 1 && all; dy++) for (let dx = -1; dx <= 1; dx++) if (!part[p + dy * W + dx]) { all = false; break; }
      if (!all) continue;
      const la = L(a.data, p * 4), lb = L(b.data, p * 4);
      rs.push((Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05));
    }
  }
  rs.sort((x, y) => x - y);
  const q = (f: number) => (rs.length ? Math.round(rs[Math.min(rs.length - 1, Math.floor(f * rs.length))] * 100) / 100 : 0);
  return { n: rs.length, p1: q(0.01), p2: q(0.02), p5: q(0.05), p50: q(0.5) };
}
