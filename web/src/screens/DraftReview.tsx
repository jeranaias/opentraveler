import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, DraftPending, api, fileName } from "../api";
import type { CharacteristicPatch, Draft, Me, OperationPatch, Vec3 } from "../types";
import { countFlags, facesFor, flaggedLines, lineKey, mergesFor, pendingMerges, independenceBlock, type AnswerField, type LineRef } from "../flags";
import { ConfirmLineDialog } from "../components/Review";
import { Viewer, type ColorGroup, type ColorMode } from "../components/Viewer";
import { KIND_LABEL, kindColor, machiningSetups, setupColor } from "../setups";
import { StatusChip } from "../components/Chips";
import { dialogOpen } from "../components/Dialog";
import { RoutingTab } from "./RoutingTab";
import { InspectionTab, type CharFilter } from "./InspectionTab";
import { DrawingTab } from "./DrawingTab";
import { QuestionsTab } from "./QuestionsTab";
import { HistoryTab } from "./HistoryTab";
import { ApproveDialog, ReleaseDialog, ShortcutsDialog } from "./ReviewDialogs";
import { fmtTime } from "../format";
import { decisionSteps, drawingBlock, drawingGate, missingOperations, openDecisions, reviewSummary, type DecisionStep } from "../decide";
import { DraftDecisions } from "../components/DraftDecisions";

type Tab = "routing" | "inspection" | "drawing" | "questions" | "history";
const TABS: { id: Tab; label: string }[] = [
  { id: "routing", label: "Routing" },
  { id: "inspection", label: "Inspection" },
  { id: "drawing", label: "Drawing" },
  { id: "questions", label: "Questions" },
  { id: "history", label: "History" },
];

const COLOR_KEY = "mfgr.colorMode";
function loadColorMode(): ColorMode {
  try { const v = localStorage.getItem(COLOR_KEY); return v === "setups" || v === "features" ? v : "plain"; } catch { return "plain"; }
}
/** Drafts whose feature replay already ran in this tab. */
const revealed = new Set<string>();

/** Flag count that counts down (or up) to its new value and pulses on change. */
function FlagCounter(props: { n: number; accepted?: boolean }) {
  const [shown, setShown] = useState(props.n);
  const [pulse, setPulse] = useState(false);
  const from = useRef(props.n);
  useEffect(() => {
    if (props.n === from.current) return;
    const a = from.current, b = props.n, t0 = performance.now(), ms = 320;
    from.current = b;
    setPulse(false);
    requestAnimationFrame(() => setPulse(true));
    let raf = 0;
    const tick = (t: number) => {
      const k = Math.min(1, (t - t0) / ms);
      setShown(Math.round(a + (b - a) * k));
      if (k < 1) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [props.n]);
  if (props.accepted && props.n) {
    return <span className="flagcount none" title="Flagged lines accepted as drafted at approval"><span className="n">{props.n}</span> accepted</span>;
  }
  return (
    <span className={`flagcount ${props.n ? "has" : "none"}${pulse ? " pulse" : ""}`} title="Flagged lines (routing + inspection + drawing)"
      onAnimationEnd={() => setPulse(false)}>
      {props.n || shown ? <><span className="n">{shown}</span> flagged</> : "No flags"}
    </span>
  );
}

/** Ready lines out of all review lines, then what is left: decisions (flagged lines, the
 * drawing, open questions) and draft-level confirmations. */
function ReviewProgress(props: { draft: Draft }) {
  const s = reviewSummary(props.draft);
  const pct = (s.ready / s.lines) * 100;
  const conf = s.general + s.other;
  return (
    <span className="progress" title={`${s.ready} of ${s.lines} lines ready or confirmed`} aria-label={s.text}>
      <span className="pg-bar"><span style={{ width: `${pct}%` }} /></span>
      <span className="pg-t">
        <b className="num">{s.ready}</b> ready
        {s.decisions > 0 && <> · <span className="pg-dec"><b className="num">{s.decisions}</b> need{s.decisions === 1 ? "s" : ""} a decision</span></>}
        {s.general > 0 && <> · <span className="pg-conf"><b className="num">{s.general}</b> general-tolerance confirmation{s.general > 1 ? "s" : ""}</span></>}
        {s.other > 0 && <> · <span className="pg-conf"><b className="num">{s.other}</b> draft confirmation{s.other > 1 ? "s" : ""}</span></>}
        {s.checksFailed > 0 && <> · <span className="pg-dec"><b className="num">{s.checksFailed}</b> drawing check{s.checksFailed === 1 ? "" : "s"} failed</span></>}
        {s.checkerUnmet && <> · <span className="pg-conf">drawing not passed by the checker</span></>}
        {!s.decisions && !conf && !s.checksFailed && !s.checkerUnmet && <span className="faint"> · nothing to decide</span>}
      </span>
    </span>
  );
}

function ReviewSkeleton() {
  return (
    <div className="review" aria-label="Loading draft">
      <div className="topbar"><div className="sk-line" style={{ width: 220, height: 16 }} /><div className="spacer" /><div className="sk-line" style={{ width: 160, height: 24 }} /></div>
      <div className="split">
        <div className="left"><div className="viewer-skeleton"><div className="sk-cube"><i /><i /><i /></div></div></div>
        <div className="right">
          <div className="tabs">{[70, 80, 64, 76, 60].map((w, i) => <div key={i} className="sk-line" style={{ width: w, margin: "12px 8px" }} />)}</div>
          <div style={{ padding: 14 }}>{Array.from({ length: 9 }, (_, i) => <div key={i} className="sk-row"><i /><i /><i /><i /></div>)}</div>
        </div>
      </div>
    </div>
  );
}

function parseKey(k: string | null): LineRef | null {
  if (!k) return null;
  if (k.startsWith("op:")) return { kind: "op", seq: Number(k.slice(3)) };
  if (k.startsWith("char:")) return { kind: "char", id: k.slice(5) };
  return null;
}

export function DraftReview(props: { id: string; reviewer: string; me: Me | null; toast: (msg: string, err?: boolean) => void }) {
  const { id, toast } = props;
  const [draft, setDraft] = useState<Draft | null>(null);
  const [loadErr, setLoadErr] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("routing");
  const [selected, setSelected] = useState<string | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [dialog, setDialog] = useState<null | "approve" | "release" | "keys">(null);
  /** the flagged line being confirmed as drafted (asks for a reason) */
  const [confirmKey, setConfirmKey] = useState<string | null>(null);

  const [pending, setPending] = useState<{ state: string; error: string | null } | null>(null);
  const load = useCallback(async () => {
    try { setDraft(await (await api()).getDraft(id)); setLoadErr(null); setPending(null); }
    catch (e) {
      if (e instanceof DraftPending) setPending({ state: e.state, error: e.error });
      else setLoadErr(String((e as Error).message ?? e));
    }
  }, [id]);
  useEffect(() => { void load(); }, [load]);
  // an upload is drafted in the background; poll until the draft exists
  useEffect(() => {
    if (!pending || pending.state === "failed") return;
    const t = setTimeout(() => void load(), 1500);
    return () => clearTimeout(t);
  }, [pending, load]);

  const run = useCallback(async (fn: () => Promise<Draft>) => {
    try { setDraft(await fn()); return true; }
    catch (e) { toast(String((e as Error).message ?? e), true); return false; }
  }, [toast]);

  const flags = useMemo(() => (draft ? countFlags(draft) : null), [draft]);
  const merges = useMemo(() => (draft ? pendingMerges(draft) : []), [draft]);
  const mergeRefs = merges.map((m) => m.ref).join(",");
  useEffect(() => {
    if (!mergeRefs) return;
    setExpanded((s) => { const n = new Set(s); for (const r of mergeRefs.split(",")) n.add(r); return n; });
  }, [mergeRefs]);
  const flagged = useMemo(() => (draft ? flaggedLines(draft) : []), [draft]);
  const sel = parseKey(selected);
  const faces = useMemo(() => (draft ? facesFor(draft, sel) : []), [draft, selected]); // eslint-disable-line react-hooks/exhaustive-deps
  const [hovered, setHovered] = useState<string | null>(null);
  const [charFilter, setCharFilter] = useState<CharFilter>("all");
  const [qFocus, setQFocus] = useState<{ index: number; n: number } | null>(null);
  const [focusTarget, setFocusTarget] = useState<{ ref: string; n: number } | null>(null);
  const approveBtn = useRef<HTMLButtonElement>(null);
  /** where "Next decision" is: the step's key, and its index for when that step got resolved */
  const cursor = useRef<{ key: string | null; idx: number }>({ key: null, idx: -1 });
  const hoverFaces = useMemo(() => (draft ? facesFor(draft, parseKey(hovered)) : []), [draft, hovered]);
  const [hoverFeature, setHoverFeature] = useState<string | null>(null);
  const [setupMode, setSetupMode] = useState(false);
  const [setupIdx, setSetupIdx] = useState(0);
  const [colorMode, setColorModeState] = useState<ColorMode>(loadColorMode);
  const setColorMode = useCallback((m: ColorMode) => {
    setColorModeState(m);
    try { localStorage.setItem(COLOR_KEY, m); } catch { /* storage unavailable */ }
  }, []);
  /** Machining setups: ops grouped by the direction their features are reached from. */
  const setups = useMemo(() => (draft ? machiningSetups(draft) : []), [draft]);
  const stepSetup = useCallback((d: -1 | 0 | 1) => {
    if (!setups.length) return;
    setSetupIdx((i) => {
      const n = d === 0 ? Math.min(i, setups.length - 1) : (i + d + setups.length) % setups.length;
      setSelected(`op:${setups[n].ops[0].seq}`);
      setTab("routing");
      return n;
    });
  }, [setups]);

  // The API lets an approved draft be edited (the approval is revoked); a draft
  // being released, or already released, is frozen here.
  const locked = !draft || ["releasing", "released"].includes(draft.status);

  const select = useCallback((key: string | null) => {
    setSelected(key);
    setEditing((e) => (e && e !== key ? null : e));
    const l = parseKey(key);
    if (l && draft) {
      const isFlagged = l.kind === "op"
        ? !draft.routing.operations.find((o) => o.seq === l.seq)?.confidence.ready
        : !draft.inspection.characteristics.find((c) => c.id === l.id)?.confidence.ready;
      if (isFlagged) setExpanded((s) => (s.has(key!) ? s : new Set(s).add(key!)));
    }
  }, [draft]);

  const goto = useCallback((l: LineRef) => {
    setTab((t) => (l.kind === "op" ? "routing" : t === "drawing" ? "drawing" : "inspection"));
    select(lineKey(l));
  }, [select]);

  const toggleExpand = useCallback((key: string) => {
    setExpanded((s) => { const n = new Set(s); if (n.has(key)) n.delete(key); else n.add(key); return n; });
  }, []);

  const patchOp = useCallback(async (seq: number, patch: OperationPatch) => {
    await run(async () => (await api()).patchOperation(id, seq, patch));
  }, [id, run]);
  const patchChar = useCallback(async (cid: string, patch: CharacteristicPatch) => {
    await run(async () => (await api()).patchCharacteristic(id, cid, patch));
  }, [id, run]);

  /** Confirm a line (PATCH with a reason) and move on to the next flagged line. */
  const confirmLine = useCallback(async (key: string, patch: Record<string, unknown>, advance = true) => {
    const l = parseKey(key);
    if (!l || !draft || locked) return false;
    const idx = flagged.findIndex((f) => lineKey(f) === key);
    const next = idx < 0 ? null : flagged[idx + 1] ?? flagged[idx - 1] ?? null;
    const ok = await run(async () => l.kind === "op"
      ? (await api()).patchOperation(id, l.seq, patch as OperationPatch)
      : (await api()).patchCharacteristic(id, l.id, patch as CharacteristicPatch));
    if (ok && advance) {
      setExpanded((s) => { const n = new Set(s); n.delete(key); return n; });
      if (next) goto(next);
    }
    return ok;
  }, [draft, flagged, goto, id, locked, run]);

  /** `a` / Accept line: a line with an open merge keeps the engineer's values;
   * any other flagged line asks for a reason first. */
  const accept = useCallback(async (key: string) => {
    if (!draft || locked || !flagged.some((f) => lineKey(f) === key)) return;
    if (mergesFor(draft, key).length) { await confirmLine(key, {}); return; }
    setConfirmKey(key);
  }, [draft, flagged, locked, confirmLine]);

  /** Keep one value of a merge; stay on the line while it has other merges open. */
  const resolveMerge = useCallback(async (key: string, patch: Record<string, unknown>) => {
    const last = !draft || Object.keys(patch).length === 0 || mergesFor(draft, key).length <= 1;
    await confirmLine(key, patch, last);
  }, [draft, confirmLine]);

  const answer = useCallback(async (field: AnswerField, value: string | number) => {
    const before = draft ? pendingMerges(draft).length : 0;
    let after = 0;
    const ok = await run(async () => {
      const d = await (await api()).answer(id, { [field]: value });
      after = pendingMerges(d).length;
      return d;
    });
    if (ok && after > before) {
      toast(`Re-draft changed ${after} value${after > 1 ? "s" : ""} you edited: keep yours or take the re-draft`);
    }
    return ok;
  }, [draft, id, run, toast]);

  // "Next decision": questions first (an answer re-drafts), then lines in review order, then Approve
  const steps = useMemo(() => (draft ? decisionSteps(openDecisions(draft)) : []), [draft]);
  const goStep = useCallback((st: DecisionStep) => {
    const n = Date.now();
    if (st.kind === "question") { setTab("questions"); setQFocus({ index: st.index, n }); return; }
    if (st.ref === "drawing") setTab("drawing");
    else { const l = parseKey(st.ref); if (l) goto(l); }
    setFocusTarget({ ref: st.ref, n });
  }, [goto]);
  const nextDecision = useCallback((dir: 1 | -1) => {
    if (!steps.length) {
      const block = draft ? drawingBlock(drawingGate(draft)) : null;
      if (block) {
        setTab("drawing");
        toast(`${block}: fix or regenerate before Approve`);
        return;
      }
      setFocusTarget({ ref: "approve", n: Date.now() });
      toast("No decisions left: Approve when ready");
      return;
    }
    const cur = cursor.current;
    // start from the line the engineer is on, if it is one of the decisions
    const from = selected && steps.some((x) => x.key === selected) && selected !== cur.key ? selected : cur.key;
    let i = from ? steps.findIndex((x) => x.key === from) : -1;
    if (i >= 0) i = (i + dir + steps.length) % steps.length;
    // the step we were on is resolved: the next one moved into its place
    else if (cur.idx >= 0) i = dir === 1 ? Math.min(cur.idx, steps.length - 1) : (cur.idx - 1 + steps.length) % steps.length;
    else i = dir === 1 ? 0 : steps.length - 1;
    cursor.current = { key: steps[i].key, idx: i };
    goStep(steps[i]);
  }, [steps, selected, goStep, toast, draft]);
  // put the keyboard on the step's action once the tab and row have rendered
  useEffect(() => {
    if (!focusTarget) return;
    const t = window.setTimeout(() => {
      if (focusTarget.ref === "approve") { approveBtn.current?.focus(); return; }
      if (focusTarget.ref === "drawing") {
        const det = document.querySelector<HTMLDetailsElement>("details.drawing-flag");
        if (det) { det.open = true; det.querySelector<HTMLElement>("summary")?.focus(); }
        return;
      }
      const tr = document.querySelector<HTMLElement>(`tr[data-key="${CSS.escape(focusTarget.ref)}"]`);
      const detail = tr?.nextElementSibling?.classList.contains("detail") ? tr.nextElementSibling : null;
      const btn = detail?.querySelector<HTMLElement>("button.btn:not(:disabled)");
      // the row and its "Flagged because / Decide" stay in view; the keyboard goes to its action
      tr?.scrollIntoView({ block: "start" });
      (btn ?? tr)?.focus({ preventScroll: true });
    }, 80);
    return () => window.clearTimeout(t);
  }, [focusTarget]);

  // keyboard shortcuts
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const t = e.target as HTMLElement;
      if (t && (t.isContentEditable || ["INPUT", "SELECT", "TEXTAREA"].includes(t.tagName))) return;
      if (dialogOpen() || !draft) return;
      const all: LineRef[] = tab === "inspection" || tab === "drawing"
        ? draft.inspection.characteristics.map((c): LineRef => ({ kind: "char", id: c.id }))
        : draft.routing.operations.map((o): LineRef => ({ kind: "op", seq: o.seq }));
      const step = (list: LineRef[], dir: 1 | -1) => {
        if (!list.length) return;
        const order = [...draft.routing.operations.map((o) => `op:${o.seq}`), ...draft.inspection.characteristics.map((c) => `char:${c.id}`)];
        const pos = selected ? order.indexOf(selected) : -1;
        const keys = list.map(lineKey);
        let target: string | undefined;
        if (dir === 1) target = keys.find((k) => order.indexOf(k) > pos) ?? keys[0];
        else target = [...keys].reverse().find((k) => pos < 0 || order.indexOf(k) < pos) ?? keys[keys.length - 1];
        goto(parseKey(target)!);
      };
      switch (e.key) {
        case "j": step(flagged.length ? flagged : all, 1); break;
        case "k": step(flagged.length ? flagged : all, -1); break;
        case "ArrowDown": step(all, 1); break;
        case "ArrowUp": step(all, -1); break;
        case "Enter":
          if (selected && !locked) {
            const l = parseKey(selected)!;
            setTab(l.kind === "op" ? "routing" : "inspection");
            setEditing(selected);
          } else return;
          break;
        case "a": if (selected) void accept(selected); else return; break;
        case "n": nextDecision(1); break;
        case "N": nextDecision(-1); break;
        case "s": if (setups.length) { setSetupMode((m) => !m); stepSetup(0); } else return; break;
        case "c": setColorMode(colorMode === "plain" ? "setups" : colorMode === "setups" ? "features" : "plain"); break;
        case "ArrowLeft": if (setupMode) stepSetup(-1); else return; break;
        case "ArrowRight": if (setupMode) stepSetup(1); else return; break;
        case "Escape": if (setupMode) setSetupMode(false); else if (selected) setSelected(null); else return; break;
        case "?": setDialog("keys"); break;
        case "1": case "2": case "3": case "4": case "5": setTab(TABS[Number(e.key) - 1].id); break;
        default: return;
      }
      e.preventDefault();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [draft, flagged, selected, tab, locked, goto, accept, setups, setupMode, stepSetup, colorMode, setColorMode, nextDecision]);

  // viewer colour groups for the chosen mode, and the one-off feature replay
  const groups = useMemo<ColorGroup[]>(() => {
    if (!draft) return [];
    if (colorMode === "setups") {
      return setups.map((g) => ({
        key: `setup:${g.idx}`, label: `Setup ${g.idx + 1}`, color: setupColor(g.idx), faces: g.faces,
        detail: `${g.axisLabel} · op ${g.ops.map((o) => o.seq).join(", ")}`,
      }));
    }
    if (colorMode === "features") {
      const byKind = new Map<string, ColorGroup>();
      for (const f of draft.geometry.features) {
        const g = byKind.get(f.kind) ?? { key: `kind:${f.kind}`, label: KIND_LABEL[f.kind], color: kindColor(f.kind), faces: [], detail: "" };
        g.faces.push(...f.face_ids);
        g.detail = String(Number(g.detail || 0) + 1);
        byKind.set(f.kind, g);
      }
      return [...byKind.values()].sort((a, b) => Number(b.detail) - Number(a.detail)).map((g) => ({ ...g, detail: `×${g.detail}` }));
    }
    return [];
  }, [draft, colorMode, setups]);
  const reveal = useMemo<ColorGroup[] | null>(() => {
    if (!draft || revealed.has(draft.id)) return null;
    return draft.geometry.features.filter((f) => f.face_ids.length && f.kind !== "planar_face" && f.kind !== "outer_profile")
      .map((f) => ({ key: f.id, label: `${f.id} ${KIND_LABEL[f.kind]}`, color: kindColor(f.kind), faces: f.face_ids }));
  }, [draft?.id]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (draft) revealed.add(draft.id); }, [draft?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  if (loadErr) return <div className="page"><div className="err-box">Could not load draft {id}: {loadErr}</div><a href="#/">Back to parts</a></div>;
  if (pending) {
    return (
      <div className="page">
        {pending.state === "failed"
          ? <div className="err-box">Drafting failed: {pending.error ?? "no detail"}</div>
          : <p className="muted">Drafting {id}: {pending.state}. Geometry, routing, inspection plan and drawing are being generated; this page opens the draft when it is ready.</p>}
        <a href="#/">Back to parts</a>
      </div>
    );
  }
  if (!draft || !flags) return <ReviewSkeleton />;

  const p = draft.part;
  // real flags block Approve; draft confirmations are confirmed in the approve dialog itself
  const flaggedReal = flags.ops + flags.chars + flags.drawing;
  const blockers = flaggedReal + flags.questions;
  const approver = !props.me || props.me.roles.includes("approver");
  const independent = independenceBlock(draft, props.me && props.me.mode !== "local" ? props.me.user : props.reviewer);
  const firstMerge = merges[0] ? parseKey(merges[0].ref) : null;
  const gate = drawingGate(draft);
  const gateBlock = drawingBlock(gate);
  const missingOps = missingOperations(draft);
  const void_ = draft.approval_void;
  const rel = draft.release;
  const approveTip = blockers
    ? [flags.ops + flags.chars ? `${flags.ops + flags.chars} flagged line${flags.ops + flags.chars > 1 ? "s" : ""}` : "",
      flags.drawing ? "drawing flagged" : "",
      flags.questions ? `${flags.questions} open question${flags.questions > 1 ? "s" : ""}` : "",
      merges.length ? `${merges.length} re-draft merge${merges.length > 1 ? "s" : ""}` : ""].filter(Boolean).join(", ")
    : "";

  const selLabel = (() => {
    if (!sel) return null;
    const fmap = new Map(draft.geometry.features.map((f) => [f.id, f]));
    if (sel.kind === "op") {
      const o = draft.routing.operations.find((x) => x.seq === sel.seq);
      if (!o) return null;
      const kinds = new Map<keyof typeof KIND_LABEL, number>();
      for (const f of o.feature_ids) { const k = fmap.get(f)?.kind; if (k) kinds.set(k, (kinds.get(k) ?? 0) + 1); }
      const top = [...kinds].sort((a, b) => b[1] - a[1]);
      const fs = top.slice(0, 3).map(([k, n]) => `${n} ${KIND_LABEL[k].toLowerCase()}`).join(", ")
        + (top.length > 3 ? `, ${top.slice(3).reduce((s, [, n]) => s + n, 0)} other` : "");
      return `Op ${o.seq} ${o.work_center_id} · ${fs || "no features"}${faces.length ? ` · ${faces.length} faces` : ""}`;
    }
    const c = draft.inspection.characteristics.find((x) => x.id === sel.id);
    if (!c) return null;
    const f = c.feature_id ? fmap.get(c.feature_id) : null;
    return `${c.id} ${c.description} · ${f ? `${f.id} ${KIND_LABEL[f.kind].toLowerCase()}` : "whole part"}${faces.length ? ` · ${faces.length} faces` : ""}`;
  })();

  /** The line a face belongs to, preferring the table that is showing. */
  const lineForFace = (face: number): LineRef | null => {
    const feat = draft.geometry.features.find((f) => f.face_ids.includes(face));
    if (!feat) return null;
    if (tab === "inspection" || tab === "drawing") {
      const c = draft.inspection.characteristics.find((x) => x.feature_id === feat.id);
      if (c) return { kind: "char", id: c.id };
    }
    const o = draft.routing.operations.find((x) => x.feature_ids.includes(feat.id));
    return o ? { kind: "op", seq: o.seq } : null;
  };
  const onPickFace = (face: number) => { const l = lineForFace(face); if (l) goto(l); };
  const onHoverFace = (face: number | null) => { const l = face == null ? null : lineForFace(face); setHovered(l ? lineKey(l) : null); };

  const setup = setupMode && setups[setupIdx] ? setups[setupIdx] : null;
  const setupView = setup ? {
    axis: setup.axis,
    color: setupColor(setup.idx),
    label: `Setup ${setupIdx + 1} of ${setups.length} · features reached from ${setup.axisLabel} · op ${setup.ops.map((o) => `${o.seq} ${o.work_center_id}`).join(", ")}`,
  } : null;

  // access direction of the selected line's first feature, for the camera
  const frameAxis: Vec3 | null = (() => {
    if (!sel) return null;
    const fmap = new Map(draft.geometry.features.map((f) => [f.id, f]));
    const fids = sel.kind === "op"
      ? draft.routing.operations.find((o) => o.seq === sel.seq)?.feature_ids ?? []
      : [draft.inspection.characteristics.find((c) => c.id === sel.id)?.feature_id ?? ""];
    return fids.map((f) => fmap.get(f)?.axis).find((a) => a) ?? null;
  })();
  const featureFaces = hoverFeature ? draft.geometry.features.find((f) => f.id === hoverFeature)?.face_ids ?? [] : [];

  const g = draft.geometry;
  const facts = [
    { v: String(g.face_count), l: "faces" },
    { v: String(g.features.length), l: "features" },
    { v: String(setups.length), l: setups.length === 1 ? "setup" : "setups" },
    { v: g.stock_size_mm.map((n) => n.toFixed(0)).join("×"), l: `${g.stock.replace("_", " ")} stock` },
    { v: `${Math.round((g.removed_volume_mm3 / (g.removed_volume_mm3 + g.volume_mm3)) * 100)}%`, l: "removed" },
  ];

  const tabCount = (t: Tab): { n: number; warn: boolean } | null => {
    if (t === "routing") return { n: flags.ops || draft.routing.operations.length, warn: flags.ops > 0 };
    if (t === "inspection") return { n: flags.chars || draft.inspection.characteristics.length, warn: flags.chars > 0 };
    if (t === "questions") return flags.questions ? { n: flags.questions, warn: true } : null;
    if (t === "drawing") return flags.drawing ? { n: 1, warn: true } : null;
    if (t === "history") return draft.edits.length ? { n: draft.edits.length, warn: false } : null;
    return null;
  };

  const tabProps = {
    draft, selectedKey: selected, onSelect: select, editingKey: editing, onEditingChange: setEditing,
    expanded, onToggleExpand: toggleExpand, onAccept: (k: string) => void accept(k), locked,
    onResolve: (k: string, patch: Record<string, unknown>) => void resolveMerge(k, patch),
    hoveredKey: hovered, onHover: setHovered,
  };

  // drawing: balloons linked to the hovered line (a characteristic, or an op's checks)
  const hov = parseKey(hovered);
  const hoverChars = !hov ? [] : hov.kind === "char" ? [hov.id]
    : draft.routing.operations.find((o) => o.seq === hov.seq)?.inspection_characteristic_ids ?? [];

  return (
    <div className="review">
      <div className="topbar">
        <a href="#/" className="btn icon ghost" title="Back to parts" aria-label="Back to parts">
          <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><path d="M9 2L4 7l5 5" stroke="currentColor" strokeWidth="1.6" fill="none" strokeLinecap="round" /></svg>
        </a>
        <div className="title">
          <span className="pn"><span className="num">{p.part_number}</span><span className="rev-chip">rev {p.revision}</span><StatusChip s={draft.status} /></span>
          <span className="sub" title={p.description}>{p.description}{p.material ? ` · ${p.material}` : ""}{p.quantity ? ` · lot ${p.quantity}` : ""}</span>
        </div>
        {draft.approved_by && <span className="muted approved-by">Approved by {draft.approved_by} · {fmtTime(draft.approved_at)}{draft.release_without_drawing ? " · without drawing" : ""}</span>}
        <div className="spacer" />
        <ReviewProgress draft={draft} />
        {(draft.status === "drafted" || draft.status === "in_review") && (
          <button className={`btn small next-dec${steps.length ? "" : " done"}`} onClick={() => nextDecision(1)}
            title={steps.length ? "Go to the next open decision (n) · previous (Shift+n)" : "Nothing left to decide: go to Approve (n)"}>
            {steps.length ? "Next decision" : "Go to Approve"} <kbd>n</kbd>
          </button>
        )}
        {draft.approved_by && flaggedReal > 0 && <FlagCounter n={flaggedReal} accepted />}
        {firstMerge && (
          <button className="flagcount has merge" title="A re-draft changed values you edited: keep yours or take the re-draft"
            onClick={() => goto(firstMerge)}>
            <span className="n">{merges.length}</span> to merge
          </button>
        )}
        <button className="btn ghost kbd-help" title="Keyboard shortcuts (?)" onClick={() => setDialog("keys")}><kbd>?</kbd></button>
        {(draft.status === "drafted" || draft.status === "in_review") && (
          <>
            {flaggedReal > 0 && (
              <span className="tip" data-tip={!approver ? "Approval needs the approver role" : gateBlock ? `${gateBlock}: fix or regenerate` : undefined}>
                <button className="btn warn" disabled={!approver || !!gateBlock} onClick={() => setDialog("approve")}>Accept flagged…</button>
              </span>
            )}
            <span className="tip" data-tip={!approver ? "Approval needs the approver role" : independent ? "Independent approval: you edited this revision"
              : gateBlock ? `${gateBlock}: fix or regenerate` : missingOps.length ? `No operation for ${missingOps.map((m) => `'${m}'`).join(", ")}`
              : blockers ? `Resolve first: ${approveTip}` : undefined}>
              <button ref={approveBtn} className="btn primary" disabled={blockers > 0 || !approver || !!independent || !!gateBlock || missingOps.length > 0}
                onClick={() => setDialog("approve")}>Approve</button>
            </span>
          </>
        )}
        {(draft.status === "approved" || draft.status === "releasing" || (draft.status === "failed" && !!draft.approved_by)) && (
          <span className="tip" data-tip={!approver ? "Release needs the approver role" : undefined}>
            <button className="btn primary" disabled={!approver} onClick={() => setDialog("release")}>Release…</button>
          </span>
        )}
      </div>

      {(void_ || gateBlock || missingOps.length > 0 || rel || draft.status === "released") && (
        <div className="review-state">
          {void_ && (
            <div className="rs-row warn" role="status">
              <b>Approval void:</b> draft changed since {void_.approved_by ?? "the approver"} approved on {fmtTime(void_.approved_at)}.
              <span className="faint"> {void_.reason}. Review and approve again.</span>
            </div>
          )}
          {gateBlock && (
            <div className="rs-row bad" role="status">
              <b>{gateBlock}</b> — fix or regenerate. Approve is blocked until the drawing's own checks pass.
              <button className="btn small ghost" onClick={() => setTab("drawing")}>Show drawing</button>
            </div>
          )}
          {missingOps.length > 0 && (
            <div className="rs-row bad" role="status">
              <b>No operation in the routing for {missingOps.map((m) => `'${m}'`).join(", ")}.</b> Add the operation or correct the finish before approval.
            </div>
          )}
          {draft.status === "released" && (rel ? (
            <div className="rs-row ok">
              <b>Released</b> to {rel.backend === "mock" ? "the preview's mock Carbon (nothing left this page)" : "Carbon"} by {rel.requested_by} · {fmtTime(rel.at)}
              <span className="rs-ids num">
                part {rel.part_url ? <a href={rel.part_url} target="_blank" rel="noreferrer">{rel.carbon_item_id}</a> : rel.carbon_item_id}
                {rel.carbon_make_method_id && <> · make method {rel.carbon_make_method_id}</>}
                {rel.carbon_inspection_plan_id && <> · inspection plan {rel.carbon_inspection_plan_id}</>}
                {rel.carbon_operation_ids.length > 0 && <> · {rel.carbon_operation_ids.length} operations</>}
              </span>
              {rel.warnings.map((w) => <span key={w} className="rs-warn">{w}</span>)}
            </div>
          ) : (
            <div className="rs-row warn">Marked released, but no release record with Carbon ids exists for this draft.</div>
          ))}
        </div>
      )}

      <div className="split">
        <div className="left">
          <Viewer
            draftId={draft.id}
            glbName={draft.geometry.glb_path ? fileName(draft.geometry.glb_path) : null}
            highlight={featureFaces.length ? featureFaces : hovered ? hoverFaces : faces}
            frame={faces}
            frameAxis={frameAxis}
            label={selLabel}
            setup={setupView}
            colorMode={colorMode}
            onColorMode={setColorMode}
            groups={groups}
            reveal={reveal}
            facts={facts}
            onPickFace={onPickFace}
            onHoverFace={onHoverFace}
          />
          {setups.length > 0 && (
            <div className={`setup-bar${setupMode ? " on" : ""}`}>
              {setupMode ? (
                <>
                  <button className="btn small icon ghost" title="Previous setup (←)" onClick={() => stepSetup(-1)}>
                    <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M6.5 1.5L3 5l3.5 3.5" stroke="currentColor" strokeWidth="1.6" fill="none" strokeLinecap="round" /></svg>
                  </button>
                  <span className="steps-dots">
                    {setups.map((s, i) => (
                      <button key={s.idx} className={i === setupIdx ? "on" : ""} style={{ ["--c" as string]: setupColor(s.idx) }}
                        title={`Setup ${i + 1} · ${s.axisLabel}`} onClick={() => { setSetupIdx(i); setSelected(`op:${s.ops[0].seq}`); }}>
                        {i + 1}<span className="ax">{s.axisLabel}</span>
                      </button>
                    ))}
                  </span>
                  <button className="btn small icon ghost" title="Next setup (→)" onClick={() => stepSetup(1)}>
                    <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M3.5 1.5L7 5 3.5 8.5" stroke="currentColor" strokeWidth="1.6" fill="none" strokeLinecap="round" /></svg>
                  </button>
                  <button className="btn small" onClick={() => setSetupMode(false)} title="Back to the free view (Esc)">Done</button>
                </>
              ) : (
                <button className="btn small" onClick={() => { setSetupMode(true); stepSetup(0); }} title="Show each setup as the part sits on the machine (s)">
                  <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M6 1v6M3.5 4.5L6 7l2.5-2.5M1.5 10.5h9" stroke="currentColor" strokeWidth="1.3" fill="none" strokeLinecap="round" /></svg>
                  Step through setups <kbd>s</kbd>
                </button>
              )}
            </div>
          )}
        </div>
        <div className="right">
          <div className="tabs" role="tablist">
            {TABS.map((t, i) => {
              const c = tabCount(t.id);
              return (
                <button key={t.id} role="tab" aria-selected={tab === t.id} className={`tab${tab === t.id ? " active" : ""}`}
                  title={`${t.label} (${i + 1})`} onClick={() => setTab(t.id)}>
                  {t.label}{c && <span className={`count${c.warn ? " warn" : ""}`}>{c.n}</span>}
                </button>
              );
            })}
          </div>
          <DraftDecisions draft={draft} onShowGeneral={() => { setTab("inspection"); setCharFilter("general"); }} />
          {tab === "routing" && <RoutingTab {...tabProps} onPatch={patchOp} onHoverFeature={setHoverFeature} />}
          {tab === "inspection" && <InspectionTab {...tabProps} onPatch={patchChar} filter={charFilter} onFilter={setCharFilter} />}
          {tab === "drawing" && (
            <DrawingTab draft={draft} selectedCharId={sel?.kind === "char" ? sel.id : null}
              hoverCharIds={hoverChars}
              onHoverChar={(cid) => setHovered(cid ? `char:${cid}` : null)}
              onSelectChar={(cid) => select(`char:${cid}`)} />
          )}
          {tab === "questions" && (
            <QuestionsTab draft={draft} locked={locked}
              onAnswer={answer} focus={qFocus} />
          )}
          {tab === "history" && <HistoryTab draft={draft} />}
        </div>
      </div>

      {dialog === "keys" && <ShortcutsDialog onClose={() => setDialog(null)} />}
      {dialog === "approve" && (
        <ApproveDialog
          draft={draft}
          me={props.me}
          reviewer={props.reviewer}
          onClose={() => setDialog(null)}
          onApprove={async (items, reason, withoutDrawing) => {
            try {
              setDraft(await (await api()).approve(id, items, reason || undefined, withoutDrawing));
            } catch (e) {
              return e instanceof ApiError ? e.message : String((e as Error).message ?? e);
            }
            setDialog(null); setSelected(null); toast("Draft approved");
            return null;
          }}
        />
      )}
      {confirmKey && (
        <ConfirmLineDialog draft={draft} refKey={confirmKey} onClose={() => setConfirmKey(null)}
          onConfirm={async (reason) => { const key = confirmKey; setConfirmKey(null); await confirmLine(key, { reason }); }} />
      )}
      {dialog === "release" && (
        <ReleaseDialog draft={draft} onClose={() => { setDialog(null); void load(); }} onDone={() => void load()} />
      )}
    </div>
  );
}
