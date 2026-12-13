import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { MOCK, api, fileName } from "../api";
import type { CharacteristicPatch, Draft } from "../types";
import { ConfidenceChip } from "../components/Chips";
import { fmtTol } from "../format";
import { reducedMotion } from "../components/theme";
import { charName, drawingProblems } from "../resolve";
import { drawingChecksPassed, drawingGate, drawingNotReady } from "../decide";
import { CharValue } from "./DecideTab";

const ALLOWED_SVG_TAGS = new Set([
  "svg", "g", "path", "circle", "ellipse", "rect", "line", "polyline", "polygon",
  "text", "tspan", "title", "desc", "defs", "marker", "clippath", "mask",
  "symbol", "use", "lineargradient", "radialgradient", "stop", "pattern",
]);
const SVG_NS = "http://www.w3.org/2000/svg";
const SAFE_FRAG_HREF = /^#[A-Za-z_][A-Za-z0-9_.:-]*$/;
const UNSAFE_STYLE_VAL = /url\s*\(|expression\s*\(|@import|javascript:|vbscript:|behavior\s*:/i;

function sanitizeSvgTree(doc: Document, svg: SVGSVGElement): void {
  const walk = (node: Element) => {
    for (const child of [...node.children]) {
      const tag = (child.localName || child.tagName).toLowerCase();
      if (!ALLOWED_SVG_TAGS.has(tag) || (child.namespaceURI && child.namespaceURI !== SVG_NS)) {
        child.remove();
        continue;
      }
      for (const attr of [...child.attributes]) {
        const local = (attr.localName || attr.name).toLowerCase();
        if (/^on/i.test(local) || local === "formaction" || local === "src" || local === "srcdoc") {
          child.removeAttribute(attr.name);
        } else if (local === "href" || attr.name.toLowerCase() === "xlink:href") {
          if (tag !== "use" || !SAFE_FRAG_HREF.test(attr.value.trim())) {
            child.removeAttribute(attr.name);
          }
        } else if (/^xlink/i.test(attr.name)) {
          child.removeAttribute(attr.name);
        } else if (local === "style" && UNSAFE_STYLE_VAL.test(attr.value)) {
          child.removeAttribute(attr.name);
        }
      }
      walk(child);
    }
  };
  for (const attr of [...svg.attributes]) {
    const local = (attr.localName || attr.name).toLowerCase();
    if (/^on|href|src|formaction|xlink/i.test(local) || /^on/i.test(attr.name)) {
      svg.removeAttribute(attr.name);
    } else if (local === "style" && UNSAFE_STYLE_VAL.test(attr.value)) {
      svg.removeAttribute(attr.name);
    }
  }
  walk(svg);
  // Also strip attributes on doc root in case anything bypassed walk
  void doc;
}

/** Parse the drawing SVG with a strict structural allowlist and tag balloons. */
export function prepareSvg(text: string): { svg: SVGSVGElement; aspect: number } | null {
  const doc = new DOMParser().parseFromString(text, "image/svg+xml");
  const svg = doc.documentElement as unknown as SVGSVGElement;
  if (!svg || (svg.localName || svg.nodeName).toLowerCase() !== "svg") return null;
  if (doc.querySelector("parsererror")) return null;
  sanitizeSvgTree(doc, svg);
  // Balloons without data attributes: a <text> holding an integer next to a <circle>.
  svg.querySelectorAll("text").forEach((t) => {
    const p = t.parentElement;
    if (!p || p.closest("[data-balloon]")) return;
    const n = (t.textContent ?? "").trim();
    if (/^\d{1,3}$/.test(n) && p.querySelector(":scope > circle")) {
      p.setAttribute("data-balloon", n);
      p.classList.add("balloon");
    }
  });
  const vb = svg.getAttribute("viewBox")?.trim().split(/[\s,]+/).map(Number);
  const rawW = parseFloat(svg.getAttribute("width") ?? "");
  const rawH = parseFloat(svg.getAttribute("height") ?? "");
  let aspect: number;
  if (vb && vb.length === 4 && Number.isFinite(vb[2]) && Number.isFinite(vb[3]) && vb[2] > 0 && vb[3] > 0) {
    aspect = vb[2] / vb[3];
  } else if (Number.isFinite(rawW) && Number.isFinite(rawH) && rawW > 0 && rawH > 0) {
    aspect = rawW / rawH;
    svg.setAttribute("viewBox", `0 0 ${rawW} ${rawH}`);
  } else {
    return null;
  }
  svg.removeAttribute("width");
  svg.removeAttribute("height");
  svg.setAttribute("preserveAspectRatio", "xMidYMid meet");
  return { svg, aspect };
}

const SHEET_W = 1200; // css px at zoom 1

/** The plan rows next to the sheet: hover links to the balloon, click selects. A flagged
 * row shows why it is flagged and edits its value and tolerance in place. */
function BalloonList(props: {
  draft: Draft;
  charToBalloon: Map<string, string>;
  selectedCharId: string | null;
  hoverCharIds: string[];
  onHoverChar?: (id: string | null) => void;
  onSelectChar: (id: string) => void;
  onPatchChar?: (id: string, patch: CharacteristicPatch) => Promise<boolean>;
  locked?: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const patch = async (id: string, p: CharacteristicPatch) => {
    if (!props.onPatchChar || busy) return;
    setBusy(true);
    try { await props.onPatchChar(id, p); } finally { setBusy(false); }
  };
  const [onlyFlagged, setOnlyFlagged] = useState(false);
  const list = useRef<HTMLDivElement>(null);
  const chars = props.draft.inspection.characteristics;
  const flagged = chars.filter((c) => !c.confidence.ready).length;
  const rows = (onlyFlagged ? chars.filter((c) => !c.confidence.ready) : chars)
    .map((c) => {
      const raw = props.charToBalloon.get(c.id) ?? null;
      const num = raw != null && /^\d+$/.test(raw) ? Number(raw) : null;
      return { c, raw, num };
    })
    .sort((a, b) => (a.num ?? Infinity) - (b.num ?? Infinity));
  const hov = new Set(props.hoverCharIds);
  const focus = props.selectedCharId ?? props.hoverCharIds[0] ?? null;
  useEffect(() => {
    if (!focus) return;
    list.current?.querySelector<HTMLElement>(`[data-cid="${CSS.escape(focus)}"]`)?.scrollIntoView({ block: "nearest" });
  }, [focus]);
  return (
    <aside className="balloon-list">
      <div className="bl-head">
        <span><b className="num">{chars.length}</b> balloons</span>
        <span className="spacer" />
        <button className={`btn small${onlyFlagged ? " on" : ""}`} onClick={() => setOnlyFlagged((v) => !v)} disabled={!flagged}>
          Flagged <span className="num">{flagged}</span>
        </button>
      </div>
      <div className="bl-rows" ref={list} onMouseLeave={() => props.onHoverChar?.(null)}>
        {rows.map(({ c, raw }) => (
          <div key={c.id} className={`bl-item${!c.confidence.ready ? " flag" : ""}`}>
            <button data-cid={c.id}
              className={["bl-row", c.id === props.selectedCharId && "sel", hov.has(c.id) && "hov", !c.confidence.ready && "flag"].filter(Boolean).join(" ")}
              onMouseEnter={() => props.onHoverChar?.(c.id)} onClick={() => props.onSelectChar(c.id)} title={c.description}>
              <span className={`balloon-badge${c.critical ? " cc" : ""}`}>{raw ?? "—"}</span>
              <span className="bl-d">{charName(c)}</span>
              <span className="bl-t num">{fmtTol(c.plus, c.minus, c.unit)}</span>
              <span className={`bl-s ${c.confidence.ready ? "ok" : "warn"}`} title={c.confidence.ready ? "Ready" : "Flagged"} />
            </button>
            {!c.confidence.ready && (
              <div className="bl-fix">
                <div className="bl-why">{c.confidence.reasons[0] ?? "not marked ready"}</div>
                {c.id === props.selectedCharId && props.onPatchChar && !props.locked && (
                  <CharValue c={c} busy={busy} onSave={(p) => void patch(c.id, p)}
                    keepLabel="Confirm as drafted" onKeep={() => void patch(c.id, { reason: "Confirmed as drafted" })} />
                )}
              </div>
            )}
          </div>
        ))}
      </div>
    </aside>
  );
}

/** Sheets already drawn in this tab; bounded so long sessions don't leak memory. */
const drawn = new Set<string>();
function markDrawn(key: string) {
  if (drawn.has(key)) drawn.delete(key);
  else if (drawn.size >= 50) {
    const first = drawn.values().next().value;
    if (first !== undefined) drawn.delete(first);
  }
  drawn.add(key);
}

/** Blueprint draw-in: view outlines trace in, hidden lines and balloons follow. */
function drawIn(svg: SVGSVGElement): number {
  const views = [...svg.querySelectorAll<SVGGElement>("g.view")];
  const styled: (SVGElement)[] = [];
  views.forEach((g, vi) => {
    const lines = [...g.querySelectorAll<SVGPolylineElement>("polyline.vis, path.vis, line.vis")];
    lines.forEach((pl, i) => {
      pl.setAttribute("pathLength", "1");
      pl.style.strokeDasharray = "1";
      pl.style.strokeDashoffset = "1";
      pl.style.animation = `draw 760ms cubic-bezier(.4,.1,.2,1) ${vi * 160 + Math.min(i, 120) * 4}ms forwards`;
      styled.push(pl);
    });
    g.querySelectorAll<SVGElement>(".hid, text").forEach((el) => {
      el.style.animation = `fadein 500ms ease ${vi * 160 + 600}ms both`;
      styled.push(el);
    });
  });
  svg.querySelectorAll<SVGElement>(".dim").forEach((el) => { el.style.animation = "fadein 500ms ease 1100ms both"; styled.push(el); });
  [...svg.querySelectorAll<SVGGElement>("[data-balloon]")].forEach((b, i) => {
    b.style.animation = `fadein 260ms ease ${1200 + Math.min(i, 160) * 6}ms both`;
    styled.push(b);
  });
  // drop the animation styles once played, so pathLength never affects dashes
  return window.setTimeout(() => {
    for (const el of styled) { el.style.animation = ""; el.style.strokeDasharray = ""; el.style.strokeDashoffset = ""; el.removeAttribute("pathLength"); }
  }, 3400);
}

export function DrawingTab(props: {
  draft: Draft;
  selectedCharId: string | null;
  hoverCharIds?: string[];
  onHoverChar?: (id: string | null) => void;
  onSelectChar: (id: string) => void;
  onPatchChar?: (id: string, patch: CharacteristicPatch) => Promise<boolean>;
  locked?: boolean;
  /** opens the To decide list (the drawing's release choice is there) */
  onDecide?: () => void;
}) {
  const { draft } = props;
  const name = fileName(draft.drawing.svg_path);
  const svgUrl = draft.assets?.svg ?? null;
  const wrap = useRef<HTMLDivElement>(null);
  const sheet = useRef<HTMLDivElement>(null);
  const [aspect, setAspect] = useState(420 / 297);
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const [err, setErr] = useState("");
  // pan and zoom live in a ref and reach the DOM in one requestAnimationFrame write: no React
  // render per wheel or pointer event
  const view = useRef({ s: 0.5, x: 0, y: 0 });
  const pct = useRef<HTMLSpanElement>(null);
  const raf = useRef(0);
  const idle = useRef(0);
  const fitted = useRef(false);
  const paint = useCallback(() => {
    raf.current = 0;
    const v = view.current;
    if (sheet.current) sheet.current.style.transform = `translate(${v.x}px, ${v.y}px) scale(${v.s})`;
    if (pct.current) pct.current.textContent = `${Math.round(v.s * 100)}%`;
  }, []);
  /** Set the view; `moving` keeps the sheet on its own layer until the gesture settles. */
  const setView = useCallback((next: (v: { s: number; x: number; y: number }) => { s: number; x: number; y: number }, moving = true) => {
    view.current = next(view.current);
    if (!moving) { cancelAnimationFrame(raf.current); paint(); }
    else if (!raf.current) raf.current = requestAnimationFrame(paint);
    const w = wrap.current;
    if (moving && w) {
      w.classList.add("moving");
      window.clearTimeout(idle.current);
      idle.current = window.setTimeout(() => w.classList.remove("moving"), 160);
    }
  }, [paint]);
  useEffect(() => () => { cancelAnimationFrame(raf.current); window.clearTimeout(idle.current); }, []);

  const balloonToChar = useMemo(() => {
    const m = new Map<string, string>();
    for (const d of draft.drawing.dimensions) if (d.balloon != null && d.characteristic_id) m.set(String(d.balloon), d.characteristic_id);
    return m;
  }, [draft.drawing.dimensions]);
  const charToBalloon = useMemo(() => new Map([...balloonToChar].map(([b, c]) => [c, b])), [balloonToChar]);
  const charOf = (g: Element) => g.getAttribute("data-characteristic-id") ?? balloonToChar.get(g.getAttribute("data-balloon") ?? "") ?? null;
  const hovKey = (props.hoverCharIds ?? []).join(",");

  const drawKey = `${draft.id}:${svgUrl ?? name}:${draft.drawing.svg_path ?? ""}`;
  useEffect(() => {
    let cancelled = false;
    let drawTimer = 0;
    const ac = new AbortController();
    setState("loading");
    fitted.current = false;
    (async () => {
      try {
        const a = await api();
        const text = svgUrl ? await a.getAsset(svgUrl, "text") : await a.getFile(draft.id, name, "text", ac.signal);
        const p = prepareSvg(text);
        if (cancelled || ac.signal.aborted) return;
        if (!p) throw new Error("not an SVG");
        const node = document.importNode(p.svg, true);
        sheet.current?.replaceChildren(node);
        if (!drawn.has(drawKey) && !reducedMotion()) drawTimer = drawIn(node);
        markDrawn(drawKey);
        setAspect(p.aspect);
        setState("ready");
      } catch (e) {
        if (!cancelled && !ac.signal.aborted && (e as Error)?.name !== "AbortError") {
          setErr(e instanceof Error ? e.message : String(e));
          setState("error");
        }
      }
    })();
    return () => {
      cancelled = true;
      ac.abort();
      if (drawTimer) window.clearTimeout(drawTimer);
    };
  }, [draft.id, name, svgUrl, drawKey]);

  const fit = useCallback(() => {
    const el = wrap.current;
    if (!el || el.clientWidth <= 24 || el.clientHeight <= 24) return false;
    const w = el.clientWidth - 24, h = el.clientHeight - 24;
    const s = Math.max(0.05, Math.min(w / SHEET_W, h / (SHEET_W / aspect)));
    setView(() => ({ s, x: (el.clientWidth - SHEET_W * s) / 2, y: (el.clientHeight - (SHEET_W / aspect) * s) / 2 }), false);
    return true;
  }, [aspect, setView]);

  useLayoutEffect(() => {
    if (state === "ready" && !fitted.current) {
      if (fit()) fitted.current = true;
    }
  }, [state, fit]);

  useEffect(() => {
    const el = wrap.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => {
      if (state === "ready" && !fitted.current && fit()) fitted.current = true;
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [state, fit]);

  // balloon classes follow selection and flags
  useEffect(() => {
    if (state !== "ready" || !sheet.current) return;
    const flagged = new Set(draft.inspection.characteristics.filter((c) => !c.confidence.ready).map((c) => c.id));
    const hov = new Set(props.hoverCharIds ?? []);
    sheet.current.querySelectorAll<SVGGElement>("[data-balloon]").forEach((g) => {
      const cid = g.getAttribute("data-characteristic-id") ?? balloonToChar.get(g.getAttribute("data-balloon") ?? "");
      g.classList.toggle("sel", !!cid && cid === props.selectedCharId);
      g.classList.toggle("flag", !!cid && flagged.has(cid));
      g.classList.toggle("hov", !!cid && hov.has(cid));
    });
  }, [state, props.selectedCharId, draft.inspection.characteristics, balloonToChar, hovKey]); // eslint-disable-line react-hooks/exhaustive-deps

  // wheel zoom around the cursor (non-passive so the page does not scroll)
  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const r = el.getBoundingClientRect();
      const mx = e.clientX - r.left, my = e.clientY - r.top;
      setView((v) => {
        const s = Math.min(8, Math.max(0.1, v.s * Math.exp(-e.deltaY * 0.0015)));
        const k = s / v.s;
        return { s, x: mx - (mx - v.x) * k, y: my - (my - v.y) * k };
      });
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [setView]);

  const drag = useRef<{ x: number; y: number; vx: number; vy: number; moved: boolean } | null>(null);
  const onPointerDown = (e: React.PointerEvent) => {
    if ((e.target as HTMLElement).closest("button")) return;
    drag.current = { x: e.clientX, y: e.clientY, vx: view.current.x, vy: view.current.y, moved: false };
  };
  const onPointerMove = (e: React.PointerEvent) => {
    const d = drag.current;
    if (!d) return;
    const dx = e.clientX - d.x, dy = e.clientY - d.y;
    if (!d.moved && Math.hypot(dx, dy) > 3) { d.moved = true; wrap.current?.classList.add("dragging"); (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId); }
    if (d.moved) setView((v) => ({ ...v, x: d.vx + dx, y: d.vy + dy }));
  };
  const onPointerUp = (e: React.PointerEvent) => {
    const d = drag.current;
    drag.current = null;
    wrap.current?.classList.remove("dragging");
    if (d && !d.moved) {
      const g = (e.target as Element).closest?.("[data-balloon]");
      if (g) {
        const cid = g.getAttribute("data-characteristic-id") ?? balloonToChar.get(g.getAttribute("data-balloon") ?? "");
        if (cid) props.onSelectChar(cid);
      }
    }
  };

  const zoom = (k: number) => {
    const el = wrap.current!;
    const mx = el.clientWidth / 2, my = el.clientHeight / 2;
    setView((v) => { const s = Math.min(8, Math.max(0.1, v.s * k)); const f = s / v.s; return { s, x: mx - (mx - v.x) * f, y: my - (my - v.y) * f }; });
  };

  const sel = draft.inspection.characteristics.find((c) => c.id === props.selectedCharId) ?? null;
  const d = draft.drawing;
  const notReady = drawingNotReady(draft);
  const gate = useMemo(() => drawingGate(draft), [draft]);
  const own = draft.part.drawing_pdf;

  return (
    <>
      <div className="tabbody drawing-split">
        <div
          ref={wrap}
          className="drawing"
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerOver={(e) => { const g = (e.target as Element).closest?.("[data-balloon]"); if (g) props.onHoverChar?.(charOf(g)); }}
          onPointerOut={(e) => { if ((e.target as Element).closest?.("[data-balloon]")) props.onHoverChar?.(null); }}
          onDoubleClick={(e) => { if (!(e.target as Element).closest("[data-balloon]")) fit(); }}
        >
          <div
            ref={sheet}
            className="sheet"
            style={{
              width: SHEET_W, height: SHEET_W / aspect,
              visibility: state === "ready" ? "visible" : "hidden",
            }}
          />
          {state === "loading" && <div className="sheet-skeleton" aria-label="Loading drawing"><div /></div>}
          {state === "error" && <div className="viewer-msg">Drawing failed to load: {err}</div>}
          <div className="drawing-tools">
            <button className="btn small icon" title="Zoom in" onClick={() => zoom(1.25)}>+</button>
            <button className="btn small icon" title="Zoom out" onClick={() => zoom(0.8)}>−</button>
            <button className="btn small" title="Fit sheet (double-click)" onClick={fit}>Fit</button>
            <span ref={pct} className="chip neutral num" style={{ alignSelf: "center" }}>50%</span>
          </div>
          {sel && (
            <div className="drawing-sel">
              <span className="balloon-badge sel">{charToBalloon.get(sel.id) ?? "—"}</span>
              <span className="num faint">{sel.id}</span>
              {charName(sel)} <span className="num">{fmtTol(sel.plus, sel.minus, sel.unit)}</span> · {sel.gauge}
              <ConfidenceChip c={sel.confidence} />
            </div>
          )}
        </div>
        <BalloonList draft={draft} charToBalloon={charToBalloon} selectedCharId={props.selectedCharId}
          hoverCharIds={props.hoverCharIds ?? []} onHoverChar={props.onHoverChar} onSelectChar={props.onSelectChar}
          onPatchChar={props.onPatchChar} locked={props.locked} />
      </div>
      <div className="tabfoot">
        <span>Sheet {d.svg_path || draft.assets?.svg ? d.sheet : "—"}</span>
        <span>Views: {d.views.length ? d.views.join(", ") : "none"}</span>
        <span>{d.dimensions.filter((x) => x.balloon != null).length} balloons</span>
        {own ? <span>Released drawing: the shop's own PDF {own.split(/[\\/]/).pop()}</span>
          : !d.svg_path && !draft.assets?.svg ? (
            <span className="tf-warn">No drawing generated</span>
          ) : notReady && gate.checker.pending && !gate.checks_failed.length ? (
            <span className="faint" title={gate.checker.note ?? "The sheet checker has not answered yet"}>Checking the sheet…</span>
          ) : notReady || !drawingChecksPassed(draft) ? (
            <span className="tf-warn" title={drawingProblems(draft).problems.join("; ")}>
              {((gate.checker.critical ?? 0) + (gate.checker.major ?? 0)) > 0
                ? `Drawing checking (${gate.checker.critical ?? 0} critical, ${gate.checker.major ?? 0} major)`
                : gate.checker.ok == null
                  ? "Drawing checking (not yet run)"
                  : "Drawing checking (needs review)"}
              {props.onDecide && <> · <button className="linkbtn" onClick={props.onDecide}>choose how to release</button></>}
            </span>
          ) : <span>All drawing checks passed</span>}
        <span style={{ marginLeft: "auto" }}>
          {!MOCK && !own && [d.pdf_path, d.dxf_path, d.svg_path].filter(Boolean).map((p) => (
            <a key={p} style={{ marginLeft: 10 }} href={`${(import.meta.env.VITE_API_BASE as string | undefined) ?? "/api"}/files/${encodeURIComponent(draft.id)}/${encodeURIComponent(fileName(p))}`} target="_blank" rel="noreferrer">
              {fileName(p).split(".").pop()?.toUpperCase()}
            </a>
          ))}
        </span>
      </div>
    </>
  );
}
