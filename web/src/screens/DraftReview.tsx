import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, BASE, DraftPending, MOCK, api, fileName, type Answers } from "../api";
import type { CharacteristicPatch, Draft, Me, OperationPatch, Vec3 } from "../types";
import { countFlags, facesFor, flaggedLines, lineKey, mergesFor, pendingMerges, independenceBlock, type AnswerField, type LineRef } from "../flags";
import { ConfirmLineDialog } from "../components/Review";
import { Viewer, type ColorGroup, type ColorMode } from "../components/Viewer";
import { kindColor, kindLabel, machiningSetups, setupColor } from "../setups";
import { StatusChip } from "../components/Chips";
import { dialogOpen } from "../components/Dialog";
import { RoutingTab } from "./RoutingTab";
import { InspectionTab, type CharFilter } from "./InspectionTab";
import { DrawingTab } from "./DrawingTab";
import { QuestionsTab } from "./QuestionsTab";
import { HistoryTab } from "./HistoryTab";
import { ApproveDialog, ReleaseDialog, ShortcutsDialog } from "./ReviewDialogs";
import { fmtTime } from "../format";
import { missingOperations, reviewSummary } from "../decide";
import { decisionCards } from "../resolve";
import { DecideTab, type DecideActions, type DrawingChoice } from "./DecideTab";

const FAMILY_LABEL: Record<string, string> = {
  routed_panel: "Routed panel", printed: "Printed", moulded_shell: "Moulded shell", wound_tube: "Wound tube",
  cored_control_surface: "Cored control surface",
};
/** The chip for a non-machined process family (null for machined parts). */
export function familyLabel(f?: string | null): string | null {
  if (!f || f === "machined" || f === "buy") return null;
  return FAMILY_LABEL[f] ?? f.replace(/_/g, " ");
}

type Tab = "decide" | "routing" | "inspection" | "drawing" | "questions" | "history";
const TABS: { id: Tab; label: string }[] = [
  { id: "decide", label: "To decide" },
  { id: "routing", label: "Routing" },
  { id: "inspection", label: "Inspection" },
  { id: "drawing", label: "Drawing" },
  { id: "questions", label: "Part" },
  { id: "history", label: "History" },
];

const CHOICE_KEY = "mfgr.drawingChoice";
function loadChoice(id: string): DrawingChoice {
  try { const v = (JSON.parse(sessionStorage.getItem(CHOICE_KEY) ?? "{}") as Record<string, DrawingChoice>)[id]; return v === "without" || v === "wait" ? v : null; }
  catch { return null; }
}
function saveChoice(id: string, c: DrawingChoice) {
  try {
    const m = JSON.parse(sessionStorage.getItem(CHOICE_KEY) ?? "{}") as Record<string, DrawingChoice>;
    if (c) m[id] = c; else delete m[id];
    sessionStorage.setItem(CHOICE_KEY, JSON.stringify(m));
  } catch { /* storage unavailable */ }
}

const COLOR_KEY = "mfgr.colorMode";
function loadColorMode(): ColorMode {
  try { const v = localStorage.getItem(COLOR_KEY); return v === "setups" || v === "features" ? v : "plain"; } catch { return "plain"; }
}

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
function ReviewProgress(props: { draft: Draft; open: number; onOpen: () => void }) {
  const s = reviewSummary(props.draft);
  const pct = s.lines > 0 ? Math.max(0, Math.min(100, (s.ready / s.lines) * 100)) : 100;
  return (
    <span className="progress" title={`${s.ready} of ${s.lines} lines ready or confirmed`}>
      <span className="pg-bar"><span style={{ width: `${pct}%` }} /></span>
      <span className="pg-t"><b className="num">{s.ready}</b> of {s.lines} ready</span>
      <button className={`decide-chip${props.open ? " has" : " none"}`} onClick={props.onOpen} title="Open the To decide list">
        {props.open ? <><b className="num">{props.open}</b> to decide</> : "Nothing to decide"}
      </button>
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

export function DraftReview(props: {
  id: string;
  reviewer: string;
  me: Me | null;
  erpLabel?: string;
  initialDraft?: Draft;
  toast: (msg: string, err?: boolean) => void;
}) {
  const { id, toast } = props;
  const erpLabel = props.erpLabel || "ERP";
  const [draft, setDraft] = useState<Draft | null>(props.initialDraft ?? null);
  const [loadErr, setLoadErr] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("decide");
  const [drawingChoice, setDrawingChoiceState] = useState<DrawingChoice>(() => loadChoice(id));
  const [drawingWaiverReason, setDrawingWaiverReason] = useState<string>("");
  const setDrawingChoice = useCallback((c: DrawingChoice, rationale?: string) => {
    setDrawingChoiceState(c);
    saveChoice(id, c);
    if (c === "without" && rationale) setDrawingWaiverReason(rationale);
    else if (c !== "without") setDrawingWaiverReason("");
  }, [id]);
  /** "Pick in 3D" for a datum: the next face clicked names it */
  const [datumPick, setDatumPick] = useState<{ letter: string; done: (fid: string) => void } | null>(null);
  const datumPickRef = useRef(datumPick);
  datumPickRef.current = datumPick;
  const revealedRef = useRef<Set<string>>(new Set());
  const reqSeqRef = useRef(0);
  const [cardFocus, setCardFocus] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [dialog, setDialog] = useState<null | "approve" | "release" | "keys">(null);
  /** the flagged line being confirmed as drafted (asks for a reason) */
  const [confirmKey, setConfirmKey] = useState<string | null>(null);

  const [pending, setPending] = useState<{ state: string; error: string | null } | null>(null);
  const load = useCallback(async () => {
    const seq = ++reqSeqRef.current;
    try {
      const next = await (await api()).getDraft(id);
      if (seq !== reqSeqRef.current) return;
      setDraft(next); setLoadErr(null); setPending(null);
    } catch (e) {
      if (seq !== reqSeqRef.current) return;
      if (e instanceof DraftPending) setPending({ state: e.state, error: e.error });
      else setLoadErr(e instanceof Error ? e.message : String(e));
    }
  }, [id]);
  useEffect(() => { if (!props.initialDraft) void load(); }, [load, props.initialDraft]);
  // an upload is drafted in the background; poll until the draft exists
  useEffect(() => {
    if (!pending || pending.state === "failed") return;
    const t = setTimeout(() => void load(), 1500);
    return () => clearTimeout(t);
  }, [pending, load]);

  const run = useCallback(async (fn: () => Promise<Draft>): Promise<boolean> => {
    const seq = ++reqSeqRef.current;
    try {
      const next = await fn();
      if (seq === reqSeqRef.current) setDraft(next);
      return true;
    } catch (e) {
      if (seq === reqSeqRef.current) toast(e instanceof Error ? e.message : String(e), true);
      return false;
    }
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
  const qFocus: { index: number; n: number } | null = null;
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
    return run(async () => (await api()).patchOperation(id, seq, patch));
  }, [id, run]);
  const patchChar = useCallback(async (cid: string, patch: CharacteristicPatch) => {
    return run(async () => (await api()).patchCharacteristic(id, cid, patch));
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

  const answerBatch = useCallback(async (answers: Answers) => {
    const before = draft ? pendingMerges(draft).length : 0;
    let after = 0;
    const ok = await run(async () => {
      const d = await (await api()).answer(id, answers);
      after = pendingMerges(d).length;
      return d;
    });
    if (ok && after > before) {
      toast(`Re-draft changed ${after} value${after > 1 ? "s" : ""} you edited: keep yours or take the re-draft`);
    }
    return ok;
  }, [draft, id, run, toast]);

  // the To decide list: one card per open decision; "n" walks it
  const cards = useMemo(() => (draft ? decisionCards(draft) : []), [draft]);
  const openCards = cards.filter((c) => !(c.kind === "drawing" && drawingChoice === "without"));
  const nextDecision = useCallback((dir: 1 | -1) => {
    setTab("decide");
    const steps = cards.filter((c) => !(c.kind === "drawing" && drawingChoice === "without"));
    if (!steps.length) { setFocusTarget({ ref: "approve", n: Date.now() }); return; }
    const cur = cursor.current;
    let i = cur.key ? steps.findIndex((x) => x.key === cur.key) : -1;
    if (i >= 0) i = (i + dir + steps.length) % steps.length;
    else if (cur.idx >= 0) i = dir === 1 ? Math.min(cur.idx, steps.length - 1) : (cur.idx - 1 + steps.length) % steps.length;
    else i = dir === 1 ? 0 : steps.length - 1;
    cursor.current = { key: steps[i].key, idx: i };
    setCardFocus(`${steps[i].key}`);
    window.setTimeout(() => setCardFocus(null), 400);
  }, [cards, drawingChoice]);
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
        case "Escape": if (datumPickRef.current) setDatumPick(null); else if (setupMode) setSetupMode(false); else if (selected) setSelected(null); else return; break;
        case "?": setDialog("keys"); break;
        case "1": case "2": case "3": case "4": case "5": case "6": setTab(TABS[Number(e.key) - 1].id); break;
        default: return;
      }
      e.preventDefault();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [draft, flagged, selected, tab, locked, goto, accept, setups, setupMode, stepSetup, colorMode, setColorMode, nextDecision, datumPick]);

  const actions: DecideActions = {
    patchOp, patchChar,
    confirmConfirmation: (index, reason) => run(async () => { const a = await api(); return a.confirmConfirmation(id, index, reason); }),
    answer: (field, value) => answer(field as AnswerField, value),
    nameDatums: async (datums) => {
      const ok = await run(async () => (await api()).answer(id, { datums }));
      if (ok) toast(`Datums ${Object.keys(datums).sort().join(", ")} named; the part was re-drafted`);
      return ok;
    },
    attachDrawing: async (file) => {
      const ok = await run(async () => (await api()).attachDrawing(id, file));
      if (ok) toast(file ? `${file.name} attached: it is released in place of the generated drawing` : "The generated drawing is used again");
      return ok;
    },
    resolveMerge: (ref, patch) => void resolveMerge(ref, patch),
    showLine: (ref) => { if (ref === "routing" || ref === "section:routing") setTab("routing"); else select(ref); },
    pickFace: (letter, done) => { setDatumPick({ letter, done }); toast(`Click a face in the 3D view for datum ${letter}`); },
  };
  const [attachedUrl, setAttachedUrl] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    if (!draft?.part.drawing_pdf) { setAttachedUrl(null); return; }
    void api().then((a) => { if (live) setAttachedUrl(a.attachedDrawingUrl(draft.id)); });
    return () => { live = false; };
  }, [draft?.id, draft?.part.drawing_pdf]);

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
        const g = byKind.get(f.kind) ?? { key: `kind:${f.kind}`, label: kindLabel(f.kind), color: kindColor(f.kind), faces: [], detail: "" };
        g.faces.push(...f.face_ids);
        g.detail = String(Number(g.detail || 0) + 1);
        byKind.set(f.kind, g);
      }
      return [...byKind.values()].sort((a, b) => Number(b.detail) - Number(a.detail)).map((g) => ({ ...g, detail: `×${g.detail}` }));
    }
    return [];
  }, [draft, colorMode, setups]);
  const revealKey = draft ? `${draft.id}:${draft.geometry.features.length}:${draft.geometry.face_count}` : "";
  const reveal = useMemo<ColorGroup[] | null>(() => {
    if (!draft || revealedRef.current.has(revealKey)) return null;
    return draft.geometry.features.filter((f) => f.face_ids.length && f.kind !== "planar_face" && f.kind !== "outer_profile")
      .map((f) => ({ key: f.id, label: `${f.id} ${kindLabel(f.kind)}`, color: kindColor(f.kind), faces: f.face_ids }));
  }, [draft, revealKey]);
  useEffect(() => {
    if (!revealKey) return;
    if (revealedRef.current.size >= 50) {
      const first = revealedRef.current.values().next().value;
      if (first !== undefined) revealedRef.current.delete(first);
    }
    revealedRef.current.add(revealKey);
  }, [revealKey]);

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
  const bought = p.make_buy === "buy" || draft.routing.family === "buy";
  const flaggedReal = flags.ops + flags.chars + flags.drawing;
  const approver = !!props.me && (props.me.mode === "local" || (props.me.roles ?? []).includes("approver"));
  const actorUser = props.me?.user ?? (props.me?.mode === "local" ? props.reviewer : "");
  const independent = independenceBlock(draft, actorUser);
  const firstMerge = merges[0] ? parseKey(merges[0].ref) : null;
  const missingOps = missingOperations(draft);
  const void_ = draft.approval_void;
  const rel = draft.release;
  const approveBlock = !props.me ? "Sign in required (identity unresolved)"
    : !approver ? "Approval needs the approver role"
      : independent ? "Independent approval: you edited this revision"
        : openCards.length ? `${openCards.length} to decide first`
          : missingOps.length ? `No operation for ${missingOps.map((m) => `'${m}'`).join(", ")}` : null;

  const selLabel = (() => {
    if (!sel) return null;
    const fmap = new Map(draft.geometry.features.map((f) => [f.id, f]));
    if (sel.kind === "op") {
      const o = draft.routing.operations.find((x) => x.seq === sel.seq);
      if (!o) return null;
      const kinds = new Map<string, number>();
      for (const f of o.feature_ids) { const k = fmap.get(f)?.kind; if (k) kinds.set(k, (kinds.get(k) ?? 0) + 1); }
      const top = [...kinds].sort((a, b) => b[1] - a[1]);
      const fs = top.slice(0, 3).map(([k, n]) => `${n} ${kindLabel(k).toLowerCase()}`).join(", ")
        + (top.length > 3 ? `, ${top.slice(3).reduce((s, [, n]) => s + n, 0)} other` : "");
      return `Op ${o.seq} ${o.work_center_id} · ${fs || "no features"}${faces.length ? ` · ${faces.length} faces` : ""}`;
    }
    const c = draft.inspection.characteristics.find((x) => x.id === sel.id);
    if (!c) return null;
    const f = c.feature_id ? fmap.get(c.feature_id) : null;
    return `${c.id} ${c.description} · ${f ? `${f.id} ${kindLabel(f.kind).toLowerCase()}` : "whole part"}${faces.length ? ` · ${faces.length} faces` : ""}`;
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
  const onPickFace = (face: number) => {
    if (datumPick) {
      const feat = draft.geometry.features.find((f) => f.face_ids.includes(face));
      if (!feat) { toast("That face is not a feature of the part; pick another"); return; }
      datumPick.done(feat.id);
      setDatumPick(null);
      toast(`Datum ${datumPick.letter}: ${kindLabel(feat.kind)} ${feat.id}`);
      return;
    }
    const l = lineForFace(face);
    if (l) goto(l);
  };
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
  const stockVol = g.removed_volume_mm3 + g.volume_mm3;
  const hasStockSize = g.stock_size_mm.some((n) => n > 0);
  const facts = [
    { v: String(g.face_count), l: "faces" },
    { v: String(g.features.length), l: "features" },
    ...(setups.length > 0 ? [{ v: String(setups.length), l: setups.length === 1 ? "setup" : "setups" }] : []),
    ...(!bought && hasStockSize ? [{ v: g.stock_size_mm.map((n) => n.toFixed(0)).join("×"), l: `${g.stock.replace("_", " ")} stock` }] : []),
    ...(!bought && stockVol > 0 && Number.isFinite(g.removed_volume_mm3)
      ? [{ v: `${Math.round((g.removed_volume_mm3 / stockVol) * 100)}%`, l: "removed" }]
      : []),
  ];

  const encId = encodeURIComponent(draft.id);
  const expHref = (kind: "traveler" | "quote" | "fai" | "qif" | "print") => `${BASE}/drafts/${encId}/exports/${kind}`;
  const fileHref = (kind: string) => `${BASE}/drafts/${encId}/files/${kind}`;
  const isPrinted = draft.routing.family === "printed" || !!draft.routing.print_spec || !!p.print_spec;
  const hasCutDxf = !!(p.cut_dxf_path || p.dxf_file || p.dxf_controlled);
  const hasSourceStep = !!(p.step_path || g.source_file);
  const tdpHref = p.project ? `${BASE}/projects/${encodeURIComponent(p.project)}/package.zip` : null;

  // a tab badge means one thing everywhere: what is still open on that tab; none when nothing is
  const tabCount = (t: Tab): { n: number; warn: boolean } | null => {
    const n = t === "decide" ? openCards.length : t === "routing" ? flags.ops : t === "inspection" ? flags.chars
      : t === "drawing" ? flags.drawing : t === "questions" ? flags.questions : 0;
    return n ? { n, warn: true } : null;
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
          <span className="pn"><span className="num">{p.part_number}</span><span className="rev-chip">rev {p.revision}</span><StatusChip s={draft.status} />
            {bought && <span className="rev-chip bought-chip" title="Bought item: receiving inspection only, no routing or drawing is drafted">Bought</span>}
            {!bought && familyLabel(draft.routing.family) && <span className="rev-chip" title="Process family the part was routed as">{familyLabel(draft.routing.family)}</span>}</span>
          <span className="sub" title={p.description}>{p.description}{p.material ? ` · ${p.material}` : ""}{p.quantity ? ` · lot ${p.quantity}` : ""}</span>
        </div>
        {draft.approved_by && <span className="muted approved-by">Approved by {draft.approved_by} · {fmtTime(draft.approved_at)}{draft.release_without_drawing ? " · without drawing" : ""}</span>}
        <div className="spacer" />
        {(draft.status === "drafted" || draft.status === "in_review") && (
          <ReviewProgress draft={draft} open={openCards.length} onOpen={() => setTab("decide")} />
        )}
        {draft.approved_by && flaggedReal > 0 && <FlagCounter n={flaggedReal} accepted />}
        {firstMerge && (
          <button className="flagcount has merge" title="A re-draft changed values you edited: keep yours or take the re-draft"
            onClick={() => goto(firstMerge)}>
            <span className="n">{merges.length}</span> to merge
          </button>
        )}
        <button className="btn ghost kbd-help" title="Keyboard shortcuts (?)" onClick={() => setDialog("keys")}><kbd>?</kbd></button>
        {(draft.status === "drafted" || draft.status === "in_review" || draft.status === "approved") && (
          <button className="btn ghost" title="Take this unreleased draft out of review (a duplicate, a part no longer wanted); audited with your reason"
            disabled={locked} onClick={() => {
              const why = window.prompt("Withdraw this draft? It leaves the review list and takes no more edits. Reason (at least 10 characters):");
              if (why && why.trim().length >= 10) void run(async () => (await api()).withdraw(id, why.trim()));
            }}>Withdraw…</button>
        )}
        {(draft.status === "drafted" || draft.status === "in_review") && (
          <span className="tip" data-tip={approveBlock ?? undefined}>
            <button ref={approveBtn} className="btn primary" disabled={!!approveBlock}
              onClick={() => setDialog("approve")}>Approve…</button>
          </span>
        )}
        {(draft.status === "approved" || draft.status === "releasing" || (draft.status === "failed" && !!draft.approved_by)) && (
          <span className="tip" data-tip={!props.me ? "Sign in required (identity unresolved)" : !approver ? "Release needs the approver role" : draft.status === "releasing" ? "Release already in progress" : undefined}>
            <button className="btn primary" disabled={!approver || draft.status === "releasing"} onClick={() => setDialog("release")}>
              {draft.status === "releasing" ? "Releasing…" : "Release…"}
            </button>
          </span>
        )}
      </div>

      <div className="exports-bar" role="toolbar" aria-label="Part exports and source downloads">
        <span className="eb-label">Exports</span>
        {MOCK ? (
          <>
            <button className="btn small" disabled title="Run the server to export">Traveler PDF</button>
            <button className="btn small" disabled title="Run the server to export">Quote CSV</button>
            <button className="btn small" disabled title="Run the server to export">{erpLabel} / QIF XML</button>
            <button className="btn small" disabled title="Run the server to export">Inspection FAI</button>
            <button className="btn small" disabled title={isPrinted ? "Run the server to export" : "Available for printed parts"}>Shop Packet</button>
            {hasSourceStep && <button className="btn small" disabled title="Run the server to download">Download Source STEP</button>}
            {hasCutDxf && <button className="btn small" disabled title="Run the server to download">Download 1:1 Cut DXF</button>}
            {tdpHref && <button className="btn small" disabled title="Run the server to export">Download TDP ZIP</button>}
          </>
        ) : (
          <>
            <a className="btn small" href={expHref("traveler")} target="_blank" rel="noreferrer" title="Part traveler PDF">Traveler PDF</a>
            <a className="btn small" href={expHref("quote")} download title="RFQ quote CSV">Quote CSV</a>
            <a className="btn small" href={expHref("qif")} download title={`${erpLabel} / QIF 3.0 metrology XML`}>{erpLabel} / QIF XML</a>
            <a className="btn small" href={expHref("fai")} download title="AS9102 First Article Inspection workbook">Inspection FAI</a>
            {isPrinted
              ? <a className="btn small" href={expHref("print")} download title="3D print shop packet (STL, 3MF plates, plates.json)">Shop Packet</a>
              : <span className="tip" data-tip="Shop Packet ZIP is generated for 3D-printed parts"><button className="btn small" disabled>Shop Packet</button></span>}
            <span className="eb-sep" aria-hidden="true" />
            {hasSourceStep && <a className="btn small" href={fileHref("step")} download title="Download uploaded source CAD file">Download Source STEP</a>}
            {hasCutDxf && <a className="btn small" href={fileHref("cut_dxf")} download title="Download unscaled 1:1 cut profile DXF">Download 1:1 Cut DXF</a>}
            {tdpHref && <a className="btn small" href={tdpHref} download title={`Download full Technical Data Package ZIP for ${p.project}`}>Download TDP ZIP</a>}
          </>
        )}
      </div>

      {(void_ || rel || draft.status === "released") && (
        <div className="review-state">
          {void_ && (
            <div className="rs-row warn" role="status">
              <b>Approval void:</b> draft changed since {void_.approved_by ?? "the approver"} approved on {fmtTime(void_.approved_at)}.
              <span className="faint"> {void_.reason}. Review and approve again.</span>
            </div>
          )}
          {draft.status === "released" && (rel ? (
            <div className="rs-row ok">
              <b>Released</b> to {rel.backend === "mock" ? `the preview's mock ${erpLabel} (nothing left this page)` : erpLabel} by {rel.requested_by} · {fmtTime(rel.at)}
              <span className="rs-ids num">
                part {rel.part_url ? <a href={rel.part_url} target="_blank" rel="noreferrer">{rel.carbon_item_id}</a> : rel.carbon_item_id}
                {rel.carbon_make_method_id && <> · make method {rel.carbon_make_method_id}</>}
                {rel.carbon_inspection_plan_id && <> · inspection plan {rel.carbon_inspection_plan_id}</>}
                {rel.carbon_operation_ids.length > 0 && <> · {rel.carbon_operation_ids.length} operations</>}
              </span>
              {rel.warnings.map((w) => <span key={w} className="rs-warn">{w}</span>)}
            </div>
          ) : (
            <div className="rs-row warn">Marked released, but no release record with {erpLabel} ids exists for this draft.</div>
          ))}
        </div>
      )}

      <div className={`split${tab === "drawing" ? " wide-right" : ""}`}>
        <div className="left">
          <Viewer
            draftId={draft.id}
            glbName={draft.geometry.glb_path ? fileName(draft.geometry.glb_path) : null}
            glbUrl={draft.assets?.glb ?? null}
            lodUrl={draft.assets?.glb_lod ?? null}
            highlight={featureFaces.length ? featureFaces : hovered ? hoverFaces : faces}
            frame={faces}
            frameAxis={frameAxis}
            label={datumPick ? `Click a face for datum ${datumPick.letter} (Esc cancels)` : selLabel}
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
            {TABS.filter((t) => !(bought && !draft.drawing.svg_path && !draft.drawing.required && t.id === "drawing"))
              .map((t) => (bought && t.id === "inspection" ? { ...t, label: "Receiving inspection" }
                : draft.part.make_buy === "consumable" && t.id === "drawing" ? { ...t, label: "Spec sheet" } : t)).map((t, i) => {
              const c = tabCount(t.id);
              return (
                <button key={t.id} role="tab" aria-selected={tab === t.id} className={`tab${tab === t.id ? " active" : ""}`}
                  title={`${t.label} (${i + 1})`} onClick={() => setTab(t.id)}>
                  {t.label}{c && <span className={`count${c.warn ? " warn" : ""}`}>{c.n}</span>}
                </button>
              );
            })}
          </div>
          {tab === "decide" && (
            <DecideTab draft={draft} cards={cards} actions={actions} locked={locked}
              drawingChoice={drawingChoice} drawingWaiverReason={drawingWaiverReason} onDrawingChoice={setDrawingChoice} focusKey={cardFocus}
              canApprove={!approveBlock} approveBlock={approveBlock} onApprove={() => setDialog("approve")}
              attachedUrl={attachedUrl} erpLabel={erpLabel} />
          )}
          {tab === "routing" && <RoutingTab {...tabProps} onPatch={patchOp} onHoverFeature={setHoverFeature} />}
          {tab === "inspection" && <InspectionTab {...tabProps} onPatch={patchChar} filter={charFilter} onFilter={setCharFilter} />}
          {tab === "drawing" && (draft.drawing.svg_path || draft.drawing.required || !bought) && (
            <DrawingTab draft={draft} selectedCharId={sel?.kind === "char" ? sel.id : null}
              hoverCharIds={hoverChars}
              onHoverChar={(cid) => setHovered(cid ? `char:${cid}` : null)}
              onSelectChar={(cid) => select(`char:${cid}`)}
              onPatchChar={patchChar} locked={locked} onDecide={() => setTab("decide")} />
          )}
          {tab === "drawing" && bought && !draft.drawing.svg_path && !draft.drawing.required && (
            <div className="tabbody"><div className="muted">No drawing file drafted yet. Redraw or attach a supplier datasheet PDF.</div></div>
          )}
          {tab === "questions" && (
            <QuestionsTab draft={draft} locked={locked}
              onAnswer={answer} onAnswerBatch={answerBatch} focus={qFocus}
              onReason={(index, reason) => run(async () => (await api()).answerQuestion(id, index, reason))} />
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
          drawingChoice={drawingChoice}
          drawingWaiverReason={drawingWaiverReason}
          erpLabel={erpLabel}
          onClose={() => setDialog(null)}
          onApprove={async (items, reason, withoutDrawing, waiverReason) => {
            try {
              setDraft(await (await api()).approve(id, items, reason || undefined, withoutDrawing, waiverReason));
            } catch (e) {
              return e instanceof ApiError ? e.message : String((e as Error).message ?? e);
            }
            setDialog(null); setSelected(null); setDrawingChoice(null); toast("Draft approved");
            return null;
          }}
        />
      )}
      {confirmKey && (
        <ConfirmLineDialog draft={draft} refKey={confirmKey} onClose={() => setConfirmKey(null)}
          onConfirm={async (reason) => { const key = confirmKey; setConfirmKey(null); await confirmLine(key, { reason }); }} />
      )}
      {dialog === "release" && (
        <ReleaseDialog draft={draft} erpLabel={erpLabel} onClose={() => { setDialog(null); void load(); }} onDone={() => void load()} />
      )}
    </div>
  );
}
