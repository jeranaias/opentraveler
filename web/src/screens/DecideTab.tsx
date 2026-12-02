import { useEffect, useRef, useState } from "react";
import type { Characteristic, CharacteristicPatch, Draft, OperationPatch } from "../types";
import { balloonOf, charName, type Card } from "../resolve";
import { answerPlaceholder, isShopQuestion, mergesFor, pendingMerges, reasonOk, type AnswerField } from "../flags";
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

const DEFAULT_REASON = "Confirmed as drafted";
const reasonOf = (typed: string, fallback = DEFAULT_REASON) => (reasonOk(typed) ? typed.trim() : fallback);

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
  const unit = c.unit === "deg" ? "°" : "mm";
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
  const [rows, setRows] = useState<Record<string, string>>(() => {
    const r: Record<string, string> = { A: "", B: "", C: "" };
    for (const d of planned) if (d.feature_id && d.letter in r) r[d.letter] = d.feature_id;
    return r;
  });
  const [picking, setPicking] = useState<string | null>(null);
  const feats = draft.geometry.features.filter((f) => ["planar_face", "through_hole", "blind_hole", "counterbore", "turned_diameter", "slot", "pocket"].includes(f.kind));
  const label = (id: string) => {
    const f = draft.geometry.features.find((x) => x.id === id);
    if (!f) return id;
    const dia = f.params.diameter ? ` Ø${Math.round(f.params.diameter * 100) / 100}` : "";
    const area = f.params.area ? ` · ${Math.round(f.params.area)} mm²` : "";
    return `${KIND_LABEL[f.kind]}${dia}${area} (${f.id})`;
  };
  const chosen = Object.entries(rows).filter(([, v]) => v);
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
        <button className="btn primary small" disabled={!chosen.length || dup || props.busy}
          onClick={() => props.onSave(Object.fromEntries(chosen))}>{props.busy ? "Re-drafting…" : "Save datums and re-draft"}</button>
        <button className="btn small ghost" onClick={props.onCancel}>Cancel</button>
      </div>
    </div>
  );
}

function DrawingCard(props: { card: Card; draft: Draft; choice: DrawingChoice; onChoice: (c: DrawingChoice) => void; busy: boolean; attach: (f: File) => void }) {
  const { card } = props;
  const file = useRef<HTMLInputElement>(null);
  return (
    <>
      <ul className="dc-problems">{card.problems!.map((p) => <li key={p}>{p}</li>)}</ul>
      {card.asks!.length > 0 && <ul className="dc-asks">{card.asks!.map((a) => <li key={a}>{a}</li>)}</ul>}
      {props.choice === "without" ? (
        <div className="dc-chosen">
          <b>Release without drawing</b> Carbon gets the STEP model and the inspection plan; the drawing follows when the generator passes it.
          <button className="btn small ghost" onClick={() => props.onChoice(null)}>Change</button>
        </div>
      ) : (
        <div className="dc-choices">
          <button className="btn primary" onClick={() => props.onChoice("without")}>
            Release without drawing
            <span className="dc-sub">sends STEP + inspection plan, drawing follows</span>
          </button>
          <button className="btn" disabled={props.busy} onClick={() => file.current?.click()}>
            Attach your own drawing PDF
            <span className="dc-sub">released in place of the generated sheet</span>
          </button>
          <button className={`btn${props.choice === "wait" ? " on" : ""}`} onClick={() => props.onChoice("wait")}>
            Wait for the next generator update
            <span className="dc-sub">Approve stays closed until then</span>
          </button>
          <input ref={file} type="file" accept="application/pdf,.pdf" hidden
            onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) props.attach(f); }} />
        </div>
      )}
      {props.choice === "wait" && <div className="dc-note">Waiting for the generator. Come back to this part after the next update, or choose another way above.</div>}
    </>
  );
}

function DecisionCard(props: {
  card: Card; draft: Draft; actions: DecideActions; locked: boolean; focused: boolean;
  drawingChoice: DrawingChoice; onDrawingChoice: (c: DrawingChoice) => void;
}) {
  const { card, draft, actions, locked } = props;
  const [busy, setBusy] = useState(false);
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
    if (busy || locked) return;
    setBusy(true);
    try { await fn(); } finally { setBusy(false); }
  };
  const confirmLine = (why?: string) => go(async () => {
    const r = reasonOf(reason, why ?? DEFAULT_REASON);
    if (o) return actions.patchOp(o.seq, { reason: r });
    if (c) return actions.patchChar(c.id, { reason: r });
    if (card.ref.startsWith("confirm:")) return actions.confirmConfirmation(Number(card.ref.slice(8)), r);
    return false;
  });
  const timesChanged = !!o && (parseNum(setup) !== o.setup_min || parseNum(run) !== o.run_min_per_part);
  const timesValid = parseNum(setup) != null && parseNum(run) != null && parseNum(setup)! >= 0 && parseNum(run)! >= 0;
  const saveTimes = () => go(async () => {
    if (!o) return false;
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
      const qty = card.field === "quantity";
      const ok = answer.trim() !== "" && (!qty || /^[1-9]\d*$/.test(answer.trim()));
      const save = () => ok && go(() => actions.answer(card.field ?? "material", qty ? Number(answer.trim()) : answer.trim()));
      if (isShopQuestion(card.detail[0] ?? card.title)) {
        // a work center to add: the Shop page answers it, a text box cannot
        controls = <div className="dc-row">{shop ?? <span className="faint">Add the work center on the Shop page, then re-draft.</span>}</div>;
        break;
      }
      controls = (
        <div className="dc-row">
          <label className="dc-num">
            <input value={answer} autoComplete="off" inputMode={qty ? "numeric" : undefined} style={{ width: qty ? 90 : 220 }}
              placeholder={qty ? "e.g. 25" : answerPlaceholder(card.detail[0] ?? card.title, (card.field ?? "material") as AnswerField, draft.routing.family)} aria-label={card.title} onChange={(e) => setAnswer(e.target.value)}
              onKeyDown={(e) => { e.stopPropagation(); if (e.key === "Enter") { e.preventDefault(); void save(); } }} />
            {qty && <span className="dc-unit">pcs</span>}
          </label>
          <button className="btn primary small" disabled={!ok || busy || locked} onClick={() => void save()}>{busy ? "Re-drafting…" : "Save and re-draft"}</button>
        </div>
      );
      break;
    }
    case "general":
      controls = (
        <div className="dc-row">
          <button className="btn primary small" disabled={busy || locked} onClick={() => void confirmLine("General tolerances confirmed")}>Confirm</button>
          {shop}
          <ReasonInput value={reason} onChange={setReason} onEnter={() => void confirmLine("General tolerances confirmed")} />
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
            onClick={() => void confirmLine(card.kind === "locations" ? "± dimensions from the part edges confirmed" : "Profile check to the CAD model confirmed")}>
            {card.kind === "locations" ? "Confirm ± dimensions" : "Confirm profile check"}
          </button>
          <button className="btn small" disabled={locked} onClick={() => setDatums(true)}>Name datums…</button>
          <ReasonInput value={reason} onChange={setReason} />
        </div>
      );
      break;
    case "times":
    case "op":
      controls = (
        <div className="dc-row">
          <NumIn label="Setup" unit="min" value={setup} onChange={setSetup} onEnter={() => void (timesChanged ? saveTimes() : confirmLine("Times confirmed"))} />
          <NumIn label="Run" unit="min/part" value={run} onChange={setRun} onEnter={() => void (timesChanged ? saveTimes() : confirmLine("Times confirmed"))} />
          {timesChanged
            ? <button className="btn primary small" disabled={!timesValid || busy || locked} onClick={() => void saveTimes()}>Save times</button>
            : <button className="btn primary small" disabled={busy || locked} onClick={() => void confirmLine("Times confirmed")}>Confirm times</button>}
          {shop}
          <ReasonInput value={reason} onChange={setReason} />
        </div>
      );
      break;
    case "purchasing":
      controls = (
        <div className="dc-row">
          {card.shop && <ShopFixLink fix={{ ...card.shop, label: "Set in Shop" }} draftId={draft.id} partLabel={draft.part.part_number} />}
          <button className="btn small" disabled={busy || locked} onClick={() => void confirmLine("Supplier, price and lead time confirmed by purchasing")}>Confirm as drafted</button>
          <ReasonInput value={reason} onChange={setReason} />
        </div>
      );
      break;
    case "workholding":
      controls = (
        <div className="dc-row">
          {card.options!.map((opt, i) => (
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
      controls = <div className="dc-row"><button className="btn small" onClick={() => actions.showLine("routing")}>Show routing</button></div>;
      break;
    case "drawing":
      controls = <DrawingCard card={card} draft={draft} choice={props.drawingChoice} onChoice={props.onDrawingChoice} busy={busy}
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
      {controls}
    </article>
  );
}

/** The part's "To decide" list: one card per open decision, each resolvable in place. */
export function DecideTab(props: {
  draft: Draft; cards: Card[]; actions: DecideActions; locked: boolean;
  drawingChoice: DrawingChoice; onDrawingChoice: (c: DrawingChoice) => void;
  focusKey: string | null; canApprove: boolean; approveBlock: string | null; onApprove: () => void;
  attachedUrl: string | null;
}) {
  const { draft, cards } = props;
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
          focused={props.focusKey === c.key} drawingChoice={props.drawingChoice} onDrawingChoice={props.onDrawingChoice} />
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
