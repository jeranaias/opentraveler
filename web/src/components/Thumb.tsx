import { memo, useEffect, useRef, useState } from "react";
import { useDark } from "./theme";

/** Shared observer: one IntersectionObserver for every card's fallback render. */
const watchers = new Map<Element, (on: boolean) => void>();
let io: IntersectionObserver | null = null;
function watch(el: Element, cb: (on: boolean) => void): () => void {
  if (typeof IntersectionObserver === "undefined") { cb(true); return () => {}; }
  io ??= new IntersectionObserver((es) => { for (const e of es) watchers.get(e.target)?.(e.isIntersecting); }, { rootMargin: "120px 0px" });
  watchers.set(el, cb);
  io.observe(el);
  return () => { watchers.delete(el); io?.unobserve(el); };
}

/** Part thumbnail: the server's image (lazy, decoded off the main thread), or a render of the
 * draft's model.glb made only while the card is in view. */
export const Thumb = memo(function Thumb(props: { draftId: string; thumb?: { light: string; dark: string } | null; alt: string }) {
  const dark = useDark();
  const given = props.thumb ? (dark ? props.thumb.dark : props.thumb.light) : null;
  // which image has loaded (a cached image can finish before any effect runs)
  const [loadedSrc, setLoadedSrc] = useState<string | null>(null);
  const loaded = !!given && loadedSrc === given;
  if (given) {
    return (
      <>
        {!loaded && <div className="thumb sk" aria-hidden="true" />}
        <img className={`thumb${loaded ? "" : " loading"}`} src={given} alt={props.alt} draggable={false} loading="lazy" decoding="async"
          ref={(el) => { if (el?.complete && el.naturalWidth && loadedSrc !== given) setLoadedSrc(given); }}
          onLoad={() => setLoadedSrc(given)} onError={() => setLoadedSrc(given)} />
      </>
    );
  }
  return <GlbThumb draftId={props.draftId} dark={dark} alt={props.alt} />;
});

function GlbThumb(props: { draftId: string; dark: boolean; alt: string }) {
  const el = useRef<HTMLDivElement>(null);
  const [src, setSrc] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [inView, setInView] = useState(false);
  const inViewRef = useRef(false);
  useEffect(() => (el.current ? watch(el.current, (on) => { inViewRef.current = on; setInView(on); }) : undefined), [src, failed]);
  useEffect(() => {
    setSrc(null);
    setFailed(false);
  }, [props.draftId, props.dark]);
  useEffect(() => {
    if (!inView || src || failed) return;
    let off = false;
    import("../three/thumbRender")
      .then((m) => m.glbThumb(props.draftId, props.dark, () => !off && inViewRef.current))
      .then((u) => { if (!off) setSrc(u); }, (e) => { if (!off && (e as Error)?.name !== "AbortError") setFailed(true); });
    return () => { off = true; };
  }, [inView, src, failed, props.draftId, props.dark]);
  if (failed) return <div className="thumb empty" aria-label="No model" />;
  if (!src) return <div ref={el} className="thumb sk" aria-label="Rendering thumbnail" />;
  return <img className="thumb" src={src} alt={props.alt} draggable={false} decoding="async" />;
}
