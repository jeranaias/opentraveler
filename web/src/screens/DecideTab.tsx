import { useEffect, useRef, useState } from "react";
import type { Characteristic, CharacteristicPatch, Draft, OperationPatch } from "../types";
import { balloonOf, charName, type Card } from "../resolve";
import {
  LOAD_DIRECTIONS, MIN_WAIVER_REASON, PRINT_ORIENTATIONS, answerPlaceholder, isShopQuestion,
  mergesFor, pendingMerges, reasonOk, waiverReasonOk, type AnswerField,
} from "../flags";
import { ShopFixLink } from "../components/ShopFixLink";
import { MergePanel } from "../components/Review";
import { KIND_LABEL } from "../setups";
import { parseNum } from "../format";

export type DrawingChoice = "without" | "wait" | null;

export interface DecideActions {
  /** confirm a line unchanged (reason required by the API) or save an edit */
  patchOp: (seq: number, patch: OperationPatch) => Promise<boolean>;
  patchChar: (id: string, patch: CharacteristicPatch) => Promise<boolean>;
  confirmConfirmation: (index: number, reason: string) => Promise<boolean>;
  answer: (field: string, value: string | number) => Promise<boolean>;
  nameDatums: (datums: Record<string, string>) => Promise<boolean>;
  attachDrawing: (file: File | null) => Promise<boolean>;
  resolveMerge: (ref: string, patch: Record<string, unknown>) => void;
  showLine: (ref: string) => void;
  /** arm the 3D view: the next face clicked names this datum */
  pickFace: (letter: string, done: (featureId: string) => void) => void;
}

const reasonOf = (typed: string): string | null => (reasonOk(typed) ? typed.trim() : null);
const UNIT_SYM: Record<string, string> = { deg: "°", kg: "kg", ea: "ea", in: "in", min: "min", hr: "hr", mm: "mm" };

/** A one-line "why" with a More toggle for the draft's own words. */
function Why(props: { card: Card }) {
  const [open, setOpen] = useState(false);
  const { card } = props;
  const more = card.detail.length > 0 && card.detail.join(" ") !== card.why;
  return (
    <div className={`dc-why${open ? " open" : ""}`}>
      <span className="dc-why-t">{card.why}</span>
      {more && (
        <button type="button" className="linkbtn" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
          {open ? "Less" : "More"}
        </button>
      )}
      {open && <ul className="dc-detail">{card.detail.map((r, i) => <li key={i}>{r}</li>)}</ul>}
    </div>
  );
}

function ReasonInput(props: { value: string; onChange: (v: string) => void; onEnter?: () => void }) {
  return (
    <input className="dc-reason" value={props.value} placeholder="Reason (optional)" aria-label="Reason (optional)"
      onChange={(e) => props.onChange(e.target.value)}
      onKeyDown={(e) => { e.stopPropagation(); if (e.key === "Enter" && props.onEnter) { e.preventDefault(); props.onEnter(); } }} />
  );
}

function NumIn(props: { label: string; unit: string; value: string; onChange: (v: string) => void; width?: number; onEnter?: () => void }) {
  return (
    <label className="dc-num">
      <span>{props.label}</span>
      <input inputMode="decimal" value={props.value} style={{ width: props.width ?? 72 }} aria-label={props.label}
        onChange={(e) => props.onChange(e.target.value)}
        onKeyDown={(e) => { e.stopPropagation(); if (e.key === "Enter" && props.onEnter) { e.preventDefault(); props.onEnter(); } }} />
      <span className="dc-unit">{props.unit}</span>
    </label>
  );
}

/** Value and tolerance of an inspection line, edited in place. */
export function CharValue(props: { c: Characteristic; busy: boolean; suggest?: number | null; onSave: (p: CharacteristicPatch) => void; keepLabel?: string; onKeep: () => void }) {
  const { c } = props;
  const unit = (c.unit && UNIT_SYM[c.unit]) ?? (c.unit || "mm");
  const start = props.suggest ?? c.nominal;
  const [nom, setNom] = useState(String(start));
  const [plus, setPlus] = useState(String(c.plus));
  const [minus, setMinus] = useState(String(c.minus));
  const n = parseNum(nom), p = parseNum(plus), m = parseNum(minus);
  const valid = n != null && p != null && m != null && p >= 0 && m >= 0;
  const changed = valid && (Math.abs(n! - c.nominal) > 1e-9 || Math.abs(p! - c.plus) > 1e-9 || Math.abs(m! - c.minus) > 1e-9);
  const save = () => {
    if (!changed || props.busy) return;
    const patch: CharacteristicPatch = {};
    if (Math.abs(n! - c.nominal) > 1e-9) patch.nominal = n!;
    if (Math.abs(p! - c.plus) > 1e-9) patch.plus = p!;
    if (Math.abs(m! - c.minus) > 1e-9) patch.minus = m!;
    props.onSave(patch);
  };
  return (
    <div className="dc-row">
      <NumIn label="Value" unit={unit} value={nom} onChange={setNom} width={84} onEnter={save} />
      <NumIn label="+" unit="" value={plus} onChange={setPlus} width={60} onEnter={save} />
      <NumIn label="−" unit={unit} value={minus} onChange={setMinus} width={60} onEnter={save} />
      <button className="btn primary small" disabled={!changed || props.busy} onClick={save}>Save value</button>
      <button className="btn small" disabled={props.busy} onClick={props.onKeep}>{props.keepLabel ?? `Keep ${c.nominal}`}</button>
    </div>
  );
}

/** Datum letters named on model features: pick from the list, or click a face in the 3D view. */
function DatumForm(props: { draft: Draft; busy: boolean; pickFace: DecideActions["pickFace"]; onSave: (d: Record<string, string>) => void; onCancel: () => void }) {
  const { draft } = props;
  const planned = ((draft.inspection as unknown as { datums?: { letter: string; feature_id?: string | null }[] }).datums ?? []);
  const initialRef = useRef<Record<string, string>>({});
  const [rows, setRows] = useState<Record<string, string>>(() => {
    const r: Record<string, string> = { A: "", B: "", C: "" };
    for (const d of planned) {
      if (d.letter) r[d.letter] = d.feature_id ?? "";
    }
    initialRef.current = { ...r };
    return r;
  });
  const [picking, setPicking] = useState<string | null>(null);
  const feats = draft.geometry.features.filter((f) => ["planar_face", "through_hole", "blind_hole", "counterbore", "turned_diameter", "slot", "pocket"].includes(f.kind));
  const label = (id: string) => {
    const f = draft.geometry.features.find((x) => x.id === id);
    if (!f) return id;
    const dia = f.params?.diameter ? ` Ø${Math.round(f.params.diameter * 100) / 100}` : "";
    const area = f.params?.area ? ` · ${Math.round(f.params.area)} mm²` : "";
    return `${KIND_LABEL[f.kind]}${dia}${area} (${f.id})`;
  };
  const chosen = Object.entries(rows).filter(([, v]) => v);
  const changedAny = Object.keys(rows).some((k) => rows[k] !== (initialRef.current[k] ?? ""));
  const dup = new Set(chosen.map(([, v]) => v)).size < chosen.length;
  return (
    <div className="datum-form">
      {Object.keys(rows).map((L) => (
        <div key={L} className="dc-row">
          <span className="datum-letter">{L}</span>
          <select value={rows[L]} aria-label={`Datum ${L}`} onChange={(e) => setRows((r) => ({ ...r, [L]: e.target.value }))}>
            <option value="">Not on the print</option>
            {feats.map((f) => <option key={f.id} value={f.id}>{label(f.id)}</option>)}
          </select>
          <button className={`btn small${picking === L ? " on" : ""}`} type="button"
            onClick={() => { setPicking(L); props.pickFace(L, (fid) => { setRows((r) => ({ ...r, [L]: fid })); setPicking(null); }); }}>
            {picking === L ? "Click a face in the 3D view…" : "Pick in 3D"}
          </button>
        </div>
      ))}
      {dup && <div className="dc-err">Each datum needs its own feature.</div>}
      <div className="dc-row">
        <button className="btn primary small" disabled={(!chosen.length && !changedAny) || dup || props.busy}
          onClick={() => props.onSave(Object.fromEntries(Object.entries(rows).filter(([k, v]) => v !== "" || (initialRef.current[k] ?? "") !== "")))}>
          {props.busy ? "Re-drafting…" : "Save datums and re-draft"}
        </button>
        <button className="btn small ghost" onClick={props.onCancel}>Cancel</button>
      </div>
    </div>
  );
}

function DrawingCard(props: {
  card: Card; draft: Draft; choice: DrawingChoice; onChoice: (c: DrawingChoice, rationale?: string) => void;
  waiverReason?: string; erpLabel: string; busy: boolean; attach: (f: File) => void;
}) {
  const { card, erpLabel } = props;
  const file = useRef<HTMLInputElement>(null);
  const [confirmWithout, setConfirmWithout] = useState(false);
  const [rationale, setRationale] = useState(props.waiverReason ?? "");
  const rationaleValid = waiverReasonOk(rationale);
  const problems = card.problems ?? [];
  const asks = card.asks ?? [];
  return (
    <>
      {problems.length > 0 && <ul className="dc-problems">{problems.map((p) => <li key={p}>{p}</li>)}</ul>}
      {asks.length > 0 && <ul className="dc-asks">{asks.map((a) => <li key={a}>{a}</li>)}</ul>}
      {props.choice === "without" ? (
        <div className="dc-chosen">
          <b>Release without drawing</b> {erpLabel} gets the STEP model and the inspection plan; the drawing follows when the generator passes it.
          {props.waiverReason && <span className="faint"> Rationale: {props.waiverReason}</span>}
          <button className="btn small ghost" onClick={() => props.onChoice(null)}>Change</button>
        </div>
      ) : (
        <>
          <div className="dc-choices">
            <button className="btn primary" disabled={props.busy} onClick={() => file.current?.click()}>
              Attach your own drawing PDF
              <span className="dc-sub">released in place of the generated sheet</span>
            </button>
            <button className={`btn${props.choice === "wait" ? " on" : ""}`} onClick={() => { setConfirmWithout(false); props.onChoice("wait"); }}>
              Wait for the next generator update
              <span className="dc-sub">Approve stays closed until then</span>
            </button>
            <button className="btn danger" onClick={() => setConfirmWithout((v) => !v)}>
              Release without drawing…
              <span className="dc-sub">requires written rationale (&ge;{MIN_WAIVER_REASON} chars)</span>
            </button>
            <input ref={file} type="file" accept="application/pdf,.pdf" hidden
              onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) props.attach(f); }} />
          </div>
          {confirmWithout && (
            <div className="dc-waiver-box">
              <label className="dc-waiver-label">
                <span>Waiver rationale (minimum {MIN_WAIVER_REASON} characters, recorded in the approval audit)</span>
                <textarea rows={2} value={rationale} onChange={(e) => setRationale(e.target.value)}
                  placeholder="Explain why STEP + inspection plan may release without a passing drawing…"
                  onKeyDown={(e) => e.stopPropagation()} />
              </label>
              <div className="dc-row">
                <span className="faint num">{rationale.trim().length} / {MIN_WAIVER_REASON} chars</span>
                <button type="button" className="btn small danger" disabled={!rationaleValid}
                  onClick={() => { props.onChoice("without", rationale.trim()); setConfirmWithout(false); }}>
                  Confirm release without drawing
                </button>
                <button type="button" className="btn small ghost" onClick={() => setConfirmWithout(false)}>Cancel</button>
              </div>
            </div>
          )}
        </>
      )}
      {props.choice === "wait" && <div className="dc-note">Waiting for the generator. Come back to this part after the next update, or choose another way above.</div>}
    </>
  );
}

function DecisionCard(props: {
  card: Card; draft: Draft; actions: DecideActions; locked: boolean; focused: boolean;
  drawingChoice: DrawingChoice; drawingWaiverReason?: string; onDrawingChoice: (c: DrawingChoice, rationale?: string) => void;
  erpLabel: string;
}) {
  const { card, draft, actions, locked } = props;
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const [cardErr, setCardErr] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [datums, setDatums] = useState(false);
  const [editValue, setEditValue] = useState(false);
  const [answer, setAnswer] = useState("");
  const el = useRef<HTMLElement>(null);
  const o = card.op, c = card.char;
  const [setup, setSetup] = useState(o ? String(o.setup_min) : "");
  const [run, setRun] = useState(o ? String(o.run_min_per_part) : "");
  useEffect(() => {
    if (!props.focused) return;
    el.current?.scrollIntoView({ block: "nearest" });
    el.current?.querySelector<HTMLElement>("input, button.btn")?.focus({ preventScroll: true });
  }, [props.focused]);

  const go = async (fn: () => Promise<boolean>) => {
    if (busyRef.current || busy || locked) return;
    busyRef.current = true;
    setBusy(true);
    setCardErr(null);
    try {
      await fn();
    } catch (e) {
      setCardErr(e instanceof Error ? e.message : String(e));
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  };
  const confirmLine = (explicitWhy?: string) => go(async () => {
    const typed = reasonOf(reason);
    const r = typed ?? (explicitWhy && reasonOk(explicitWhy) ? explicitWhy.trim() : null);
    if (!r) {
      setCardErr("Type a reason (at least 3 characters) explaining what you checked.");
      el.current?.querySelector<HTMLInputElement>("input.dc-reason")?.focus();
      return false;
    }
    if (o) return actions.patchOp(o.seq, { reason: r });
    if (c) return actions.patchChar(c.id, { reason: r });
    if (card.ref.startsWith("confirm:")) return actions.confirmConfirmation(Number(card.ref.slice(8)), r);
    return false;
  });
  const timesChanged = !!o && (parseNum(setup) !== o.setup_min || parseNum(run) !== o.run_min_per_part);
  const timesValid = parseNum(setup) != null && parseNum(run) != null && parseNum(setup)! >= 0 && parseNum(run)! >= 0;
  const saveTimes = () => go(async () => {
    if (!o || !timesValid) {
      setCardErr("Setup and run minutes must be finite numbers >= 0.");
      return false;
    }
    const patch: OperationPatch = {};
    if (parseNum(setup) !== o.setup_min) patch.setup_min = parseNum(setup)!;
    if (parseNum(run) !== o.run_min_per_part) patch.run_min_per_part = parseNum(run)!;
    if (reasonOk(reason)) patch.reason = reason.trim();
    return actions.patchOp(o.seq, patch);
  });
  const saveChar = (patch: CharacteristicPatch) => go(async () => {
    if (!c) return false;
    return actions.patchChar(c.id, reasonOk(reason) ? { ...patch, reason: reason.trim() } : patch);
  });
  const option = (opt: string) => {
    if (c && card.kind === "gauge" && opt.startsWith("Use ")) return saveChar({ gauge: opt.slice(4) });
    if (c && card.kind === "gauge" && opt === "CMM") return saveChar({ gauge: "CMM" });
    return confirmLine(card.kind === "workholding" ? `Workholding: ${opt}` : opt);
  };

  const shop = card.shop && <ShopFixLink fix={{ ...card.shop, label: card.shop.label || "Set in Shop" }} draftId={draft.id} partLabel={draft.part.part_number} />;
  const showable = card.ref.startsWith("op:") || card.ref.startsWith("char:");

  let controls: React.ReactNode = null;
  switch (card.kind) {
    case "question": {
      const f = (card.field ?? "material") as AnswerField;
      const qty = f === "quantity";
      const isLoad = f === "design_load_n";
      const isInfill = f === "infill_pct";
      const numVal = Number(answer.trim());
      const ok = answer.trim() !== "" && (
        qty ? /^[1-9]\d*$/.test(answer.trim())
          : isLoad ? (Number.isFinite(numVal) && numVal > 0)
            : isInfill ? (Number.isFinite(numVal) && numVal >= 0 && numVal <= 100)
              : true
      );
      const save = () => ok && go(() => actions.answer(f, qty || isLoad || isInfill ? Number(answer.trim()) : answer.trim()));
      if (isShopQuestion(card.detail[0] ?? card.title)) {
        // a work center to add: the Shop page answers it, a text box cannot
        controls = <div className="dc-row">{shop ?? <span className="faint">Add the work center on the Shop page, then re-draft.</span>}</div>;
        break;
      }
      controls = (
        <div className="dc-row">
          {f === "orientation" ? (
            <select className="select" value={answer} aria-label={card.title} onChange={(e) => setAnswer(e.target.value)}>
              <option value="">Select build orientation…</option>
              {PRINT_ORIENTATIONS.map((ax) => <option key={ax} value={ax}>{ax.toUpperCase()} up</option>)}
            </select>
          ) : f === "load_direction" ? (
            <select className="select" value={answer} aria-label={card.title} onChange={(e) => setAnswer(e.target.value)}>
              <option value="">Select load direction…</option>
              {LOAD_DIRECTIONS.map((ax) => <option key={ax} value={ax}>{ax.toUpperCase()}</option>)}
            </select>
          ) : (
            <label className="dc-num">
              <input value={answer} autoComplete="off" inputMode={qty ? "numeric" : isLoad || isInfill ? "decimal" : undefined}
                style={{ width: qty || isLoad || isInfill ? 100 : 220 }}
                placeholder={qty ? "e.g. 25" : answerPlaceholder(card.detail[0] ?? card.title, f, draft.routing.family)}
                aria-label={card.title} onChange={(e) => setAnswer(e.target.value)}
                onKeyDown={(e) => { e.stopPropagation(); if (e.key === "Enter") { e.preventDefault(); void save(); } }} />
              {qty && <span className="dc-unit">pcs</span>}
              {isLoad && <span className="dc-unit">N</span>}
              {isInfill && <span className="dc-unit">%</span>}
            </label>
          )}
          <button className="btn primary small" disabled={!ok || busy || locked} onClick={() => void save()}>{busy ? "Re-drafting…" : "Save and re-draft"}</button>
        </div>
      );
      break;
    }
    case "general":
      controls = (
        <div className="dc-row">
          <button className="btn primary small" disabled={busy || locked} onClick={() => void confirmLine()}>Confirm</button>
          {shop}
          <ReasonInput value={reason} onChange={setReason} onEnter={() => void confirmLine()} />
        </div>
      );
      break;
    case "locations":
    case "profile":
      controls = datums ? (
        <DatumForm draft={draft} busy={busy} pickFace={actions.pickFace} onCancel={() => setDatums(false)}
          onSave={(d) => void go(async () => { const ok = await actions.nameDatums(d); if (ok) setDatums(false); return ok; })} />
      ) : (
        <div className="dc-row">
          <button className="btn primary small" disabled={busy || locked}
            onClick={() => void confirmLine()}>
            {card.kind === "locations" ? "Confirm ± dimensions" : "Confirm profile check"}
          </button>
          <button className="btn small" disabled={locked} onClick={() => setDatums(true)}>Name datums…</button>
          <ReasonInput value={reason} onChange={setReason} onEnter={() => void confirmLine()} />
        </div>
      );
      break;
    case "times":
    case "op":
      controls = (
        <div className="dc-row">
          <NumIn label="Setup" unit="min" value={setup} onChange={setSetup} onEnter={() => { if (timesChanged) { if (timesValid) void saveTimes(); } else void confirmLine(); }} />
          <NumIn label="Run" unit="min/part" value={run} onChange={setRun} onEnter={() => { if (timesChanged) { if (timesValid) void saveTimes(); } else void confirmLine(); }} />
          {timesChanged
            ? <button className="btn primary small" disabled={!timesValid || busy || locked} onClick={() => void saveTimes()}>Save times</button>
            : <button className="btn primary small" disabled={busy || locked} onClick={() => void confirmLine()}>Confirm times</button>}
          {shop}
          <ReasonInput value={reason} onChange={setReason} onEnter={() => void confirmLine()} />
        </div>
      );
      break;
    case "purchasing":
      controls = (
        <div className="dc-row">
          {card.shop && <ShopFixLink fix={{ ...card.shop, label: "Set in Shop" }} draftId={draft.id} partLabel={draft.part.part_number} />}
          <button className="btn small" disabled={busy || locked} onClick={() => void confirmLine()}>Confirm as drafted</button>
          <ReasonInput value={reason} onChange={setReason} onEnter={() => void confirmLine()} />
        </div>
      );
      break;
    case "workholding":
      controls = (
        <div className="dc-row">
          {(card.options ?? []).map((opt, i) => (
            <button key={opt} className={`btn small${i === 0 ? " primary" : ""}`} disabled={busy || locked} onClick={() => void option(opt)}>{opt}</button>
          ))}
          {shop}
        </div>
      );
      break;
    case "value":
      if (c) {
        const nm = /no dimension of the model/.test(card.title);
        const suggest = nm ? null : Math.round(c.nominal * 10) / 10;
        controls = (
          <CharValue c={c} busy={busy || locked} suggest={suggest} onSave={(p) => void saveChar(p)}
            keepLabel={nm ? `Keep ${c.nominal} as printed` : `Use model value ${c.nominal}`}
            onKeep={() => void confirmLine(nm ? "Print value kept as printed" : "Model value is the design value")} />
        );
      }
      break;
    case "gauge":
    case "print_feature":
    case "char":
      controls = (
        <>
          <div className="dc-row">
            {(card.options ?? ["Confirm as drafted"]).map((opt, i) => (
              <button key={opt} className={`btn small${i === 0 ? " primary" : ""}`} disabled={busy || locked} onClick={() => void option(opt)}>{opt}</button>
            ))}
            {c && <button className="btn small ghost" onClick={() => setEditValue((v) => !v)} aria-expanded={editValue}>{editValue ? "Close" : "Edit value"}</button>}
            {shop}
            <ReasonInput value={reason} onChange={setReason} />
          </div>
          {editValue && c && <CharValue c={c} busy={busy || locked} onSave={(p) => void saveChar(p)} onKeep={() => setEditValue(false)} keepLabel="Cancel" />}
        </>
      );
      break;
    case "weld":
    case "confirmation":
      controls = (
        <div className="dc-row">
          <button className="btn primary small" disabled={busy || locked} onClick={() => void confirmLine()}>Confirm</button>
          {shop}
          <ReasonInput value={reason} onChange={setReason} onEnter={() => void confirmLine()} />
        </div>
      );
      break;
    case "merge":
      controls = <MergePanel merges={mergesFor(draft, card.ref)} locked={locked} onResolve={(p) => actions.resolveMerge(card.ref, p)} />;
      break;
    case "missing_op":
      controls = <div className="dc-row"><button className="btn small" onClick={() => actions.showLine("section:routing")}>Show routing</button></div>;
      break;
    case "drawing":
      controls = <DrawingCard card={card} draft={draft} choice={props.drawingChoice} waiverReason={props.drawingWaiverReason}
        onChoice={props.onDrawingChoice} erpLabel={props.erpLabel} busy={busy}
        attach={(f) => void go(() => actions.attachDrawing(f))} />;
      break;
  }

  const done = card.kind === "drawing" && props.drawingChoice === "without";
  return (
    <article ref={el} className={`dcard k-${card.kind}${props.focused ? " focus" : ""}${done ? " done" : ""}`} data-key={card.key}>
      <header className="dc-h">
        <span className="dc-subject">{card.subject}</span>
        {showable && <button className="linkbtn dc-show" onClick={() => actions.showLine(card.ref)}>Show</button>}
      </header>
      <h3 className="dc-title">{card.title}</h3>
      <Why card={card} />
      {cardErr && <div className="dc-err" role="alert">{cardErr}</div>}
      {controls}
    </article>
  );
}

/** The part's "To decide" list: one card per open decision, each resolvable in place. */
export function DecideTab(props: {
  draft: Draft; cards: Card[]; actions: DecideActions; locked: boolean;
  drawingChoice: DrawingChoice; drawingWaiverReason?: string; onDrawingChoice: (c: DrawingChoice, rationale?: string) => void;
  focusKey: string | null; canApprove: boolean; approveBlock: string | null; onApprove: () => void;
  attachedUrl: string | null; erpLabel?: string;
}) {
  const { draft, cards } = props;
  const erpLabel = props.erpLabel || "ERP";
  const open = cards.filter((c) => !(c.kind === "drawing" && props.drawingChoice === "without"));
  const own = draft.part.drawing_pdf;
  const merges = pendingMerges(draft).length;
  const status = draft.status;
  return (
    <div className="tabbody decide">
      {own && (status === "drafted" || status === "in_review" || status === "approved") && (
        <div className="dc-own">
          <span>Drawing: the shop's own PDF <b>{own.split(/[\\/]/).pop()}</b> is released in place of the generated sheet.</span>
          {props.attachedUrl && <a className="btn small" href={props.attachedUrl} target="_blank" rel="noreferrer">Open PDF</a>}
          {!props.locked && <button className="btn small ghost" onClick={() => void props.actions.attachDrawing(null)}>Use the generated drawing</button>}
        </div>
      )}
      {cards.length === 0 && status !== "drafted" && status !== "in_review" && (
        <div className="dc-empty">Nothing to decide: this draft is {status.replace("_", " ")}.</div>
      )}
      {cards.map((c) => (
        <DecisionCard key={c.key} card={c} draft={draft} actions={props.actions} locked={props.locked}
          focused={props.focusKey === c.key} drawingChoice={props.drawingChoice} drawingWaiverReason={props.drawingWaiverReason}
          onDrawingChoice={props.onDrawingChoice} erpLabel={erpLabel} />
      ))}
      {(status === "drafted" || status === "in_review") && (
        <div className={`dc-final${open.length ? "" : " ready"}`}>
          {open.length
            ? <span>{open.length} to decide{merges ? ` · ${merges} re-draft merge${merges > 1 ? "s" : ""}` : ""}. Approve opens when each card is settled.</span>
            : <span>Everything is decided.</span>}
          <button className="btn primary" disabled={!props.canApprove} title={props.approveBlock ?? undefined} onClick={props.onApprove}>Approve…</button>
          {props.approveBlock && open.length === 0 && <span className="faint">{props.approveBlock}</span>}
        </div>
      )}
    </div>
  );
}

export { balloonOf, charName };
