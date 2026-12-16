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

let thumbModPromise: Promise<typeof import("../three/thumbRender")> | null = null;
function loadThumbRender() {
  thumbModPromise ??= import("../three/thumbRender");
  return thumbModPromise;
}

/** Part thumbnail: the server's image (lazy, decoded off the main thread), or a render of the
 * draft's model.glb made only while the card is in view. */
export const Thumb = memo(function Thumb(props: { draftId: string; thumb?: { light?: string | null; dark?: string | null } | null; alt: string }) {
  const dark = useDark();
  const given = props.thumb ? (dark ? (props.thumb.dark ?? props.thumb.light ?? null) : (props.thumb.light ?? props.thumb.dark ?? null)) : null;
  // which image has loaded (a cached image can finish before any effect runs)
  const [loadedSrc, setLoadedSrc] = useState<string | null>(null);
  const [imgFailed, setImgFailed] = useState<string | null>(null);
  const imgRef = useRef<HTMLImageElement>(null);
  useEffect(() => {
    setImgFailed(null);
  }, [given]);
  useEffect(() => {
    const el = imgRef.current;
    if (given && el?.complete && el.naturalWidth > 0 && loadedSrc !== given) setLoadedSrc(given);
  }, [given, loadedSrc]);
  const loaded = !!given && loadedSrc === given && imgFailed !== given;
  if (given && imgFailed !== given) {
    return (
      <>
        {!loaded && <div className="thumb sk" aria-hidden="true" />}
        <img ref={imgRef} className={`thumb${loaded ? "" : " loading"}`} src={given} alt={props.alt} draggable={false} loading="lazy" decoding="async"
          onLoad={() => setLoadedSrc(given)}
          onError={() => { setLoadedSrc(null); setImgFailed(given); }} />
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
    const ac = new AbortController();
    loadThumbRender()
      .then((m) => m.glbThumb(props.draftId, props.dark, () => !off && !ac.signal.aborted && inViewRef.current))
      .then((u) => { if (!off && !ac.signal.aborted) setSrc(u); }, (e) => { if (!off && !ac.signal.aborted && (e as Error)?.name !== "AbortError") setFailed(true); });
    return () => { off = true; ac.abort(); };
  }, [inView, src, failed, props.draftId, props.dark]);
  if (failed) return <div className="thumb empty" aria-label="No model" />;
  if (!src) return <div ref={el} className="thumb sk" aria-label="Rendering thumbnail" />;
  return <img className="thumb" src={src} alt={props.alt} draggable={false} decoding="async" />;
}
