import { useEffect, useRef, useState } from "react";
import { fileName, type Answers } from "../api";
import { manualOpQuestion, openDecisions } from "../decide";
import { fmtCost } from "../format";
import type { Draft } from "../types";
import {
  ANSWER_FIELDS, LOAD_DIRECTIONS, PRINT_ORIENTATIONS, answerPlaceholder, answeredQuestions,
  isPrintSpecField, isPrintSpecQuestion, isShopQuestion, openQuestions, questionField, reasonedQuestion, type AnswerField,
} from "../flags";
import { ShopFixLink } from "../components/ShopFixLink";
import { questionFix, shopFindings } from "../shopTypes";

type OnAnswer = (field: AnswerField, value: string | number) => Promise<unknown>;
type OnAnswerBatch = (answers: Answers) => Promise<unknown>;
type OnReason = (index: number, reason: string) => Promise<unknown>;

/** A geometry or route question: no part field answers it, the reviewer records why it is fine. */
function ReasonForm(props: { index: number; onReason?: OnReason; locked: boolean }) {
  const [v, setV] = useState("");
  const [busy, setBusy] = useState(false);
  if (!props.onReason) return null;
  const valid = v.trim().length >= 10;
  return (
    <form onSubmit={async (e) => {
      e.preventDefault();
      if (!valid) return;
      setBusy(true);
      try { await props.onReason!(props.index, v.trim()); } finally { setBusy(false); }
    }}>
      <input className="search" style={{ flex: 1 }} value={v} onChange={(e) => setV(e.target.value)} disabled={busy || props.locked}
        placeholder="Answer with a reason, e.g. the small bodies are bought inserts on the print"
        onKeyDown={(e) => { if (e.key === "Escape") (e.target as HTMLInputElement).blur(); e.stopPropagation(); }} />
      <button className="btn primary" disabled={busy || !valid || props.locked}>{busy ? "Saving…" : "Answer"}</button>
    </form>
  );
}

/** Structured inputs for structural printed parts (`orientation`, `load_direction`, `design_load_n`, `infill_pct`). */
function PrintSpecForm(props: { draft: Draft; locked: boolean; onSubmit: (answers: Answers) => Promise<unknown> }) {
  const ps = props.draft.part.print_spec ?? props.draft.routing.print_spec ?? {};
  const [orientation, setOrientation] = useState<string>(String(ps.orientation ?? ""));
  const [loadDir, setLoadDir] = useState<string>(typeof ps.load_direction === "string" ? ps.load_direction : "");
  const [designLoad, setDesignLoad] = useState<string>(
    ps.design_load_n != null ? String(ps.design_load_n) : ps.load_n != null ? String(ps.load_n) : "",
  );
  const [infillPct, setInfillPct] = useState<string>(ps.infill_pct != null ? String(ps.infill_pct) : "");
  const [busy, setBusy] = useState(false);

  const loadVal = designLoad.trim() === "" ? null : Number(designLoad.trim());
  const infillVal = infillPct.trim() === "" ? null : Number(infillPct.trim());
  const loadOk = loadVal === null || (Number.isFinite(loadVal) && loadVal > 0);
  const infillOk = infillVal === null || (Number.isFinite(infillVal) && infillVal >= 0 && infillVal <= 100);
  const hasAny = !!(orientation.trim() || loadDir.trim() || loadVal !== null || infillVal !== null);
  const valid = hasAny && loadOk && infillOk;

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!valid || busy || props.locked) return;
    const payload: Answers = {};
    if (orientation.trim()) payload.orientation = orientation.trim();
    if (loadDir.trim()) payload.load_direction = loadDir.trim();
    if (loadVal !== null) payload.design_load_n = loadVal;
    if (infillVal !== null) payload.infill_pct = infillVal;
    setBusy(true);
    try { await props.onSubmit(payload); } finally { setBusy(false); }
  };

  return (
    <form className="print-spec-form" onSubmit={(e) => void submit(e)} aria-label="Print specification answers">
      <div className="ps-grid">
        <label>
          <span>Build orientation</span>
          <select name="orientation" value={orientation} disabled={busy || props.locked} onChange={(e) => setOrientation(e.target.value)}>
            <option value="">Select axis up…</option>
            {PRINT_ORIENTATIONS.map((ax) => <option key={ax} value={ax}>{ax.toUpperCase()} up</option>)}
          </select>
        </label>
        <label>
          <span>Load direction</span>
          <select name="load_direction" value={loadDir} disabled={busy || props.locked} onChange={(e) => setLoadDir(e.target.value)}>
            <option value="">Select load axis…</option>
            {LOAD_DIRECTIONS.map((ax) => <option key={ax} value={ax}>{ax.toUpperCase()}</option>)}
          </select>
        </label>
        <label>
          <span>Design load (N)</span>
          <input name="design_load_n" type="number" min="0.1" step="any" inputMode="decimal" value={designLoad}
            placeholder="e.g. 250" disabled={busy || props.locked} onChange={(e) => setDesignLoad(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Escape") (e.target as HTMLInputElement).blur(); e.stopPropagation(); }} />
        </label>
        <label>
          <span>Infill (%)</span>
          <input name="infill_pct" type="number" min="0" max="100" step="1" inputMode="numeric" value={infillPct}
            placeholder="e.g. 40" disabled={busy || props.locked} onChange={(e) => setInfillPct(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Escape") (e.target as HTMLInputElement).blur(); e.stopPropagation(); }} />
        </label>
      </div>
      <div className="ps-foot">
        <button className="btn primary small" type="submit" disabled={busy || !valid || props.locked}>
          {busy ? "Re-drafting…" : "Save print specification"}
        </button>
        <span className="faint">Sets print_spec fields and re-drafts structural checks.</span>
      </div>
    </form>
  );
}

function Question(props: { q: string; index: number; onAnswer: OnAnswer; onReason?: OnReason; locked: boolean; draft: Draft; clears: number; touches: number; focus: number }) {
  const fix = questionFix(props.draft, props.q);
  const [field, setField] = useState<AnswerField>(() => questionField(props.q));
  const [v, setV] = useState("");
  const [busy, setBusy] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  // "Next decision" landed here: bring the card into view and put the cursor in the answer
  useEffect(() => {
    if (!props.focus) return;
    input.current?.scrollIntoView({ block: "nearest" });
    input.current?.focus();
  }, [props.focus]);
  const effect = [
    props.clears ? `Answering clears ${props.clears} flagged line${props.clears > 1 ? "s" : ""}` : "",
    props.touches ? `${props.clears ? "and changes" : "Answering changes"} ${props.touches} more that stay flagged for other reasons` : "",
  ].filter(Boolean).join(" ");
  const isQty = field === "quantity";
  const isNum = isQty || field === "design_load_n" || field === "infill_pct";
  const numVal = Number(v.trim());
  const valid = v.trim() !== "" && (
    isQty ? /^[1-9]\d*$/.test(v.trim())
      : field === "design_load_n" ? (Number.isFinite(numVal) && numVal > 0)
        : field === "infill_pct" ? (Number.isFinite(numVal) && numVal >= 0 && numVal <= 100)
          : true
  );
  return (
    <div className={`q${props.focus ? " focus" : ""}`}>
      <p>{props.q}</p>
      {effect && <p className="q-effect">{effect}.</p>}
      {manualOpQuestion(props.q) !== null && (
        <p className="q-effect">Closes only when the routing has an operation for '{manualOpQuestion(props.q)}', or the finish no longer asks for it. Approval is blocked until then.</p>
      )}
      {fix && <p style={{ margin: "0 0 8px" }}><ShopFixLink fix={fix} draftId={props.draft.id} partLabel={props.draft.part.part_number} /></p>}
      {reasonedQuestion(props.q) ? (<>
        {isShopQuestion(props.q) && <p className="faint" style={{ margin: "0 0 6px", fontSize: 12 }}>Add the work center on the Shop page and re-draft, or, when the route needs no such work center, answer with the reason.</p>}
        <ReasonForm index={props.index} onReason={props.onReason} locked={props.locked} />
        <p className="faint" style={{ margin: "6px 0 0", fontSize: 12 }}>The answer and its reason are recorded, audited and printed on the traveler.</p>
      </>) : isShopQuestion(props.q) ? (
        <p className="faint" style={{ margin: "6px 0 0", fontSize: 12 }}>Answered on the Shop page: add the work center, then re-draft this part.</p>
      ) : (<>
      <form onSubmit={async (e) => {
        e.preventDefault();
        if (!valid) return;
        setBusy(true);
        try { await props.onAnswer(field, isNum ? Number(v.trim()) : v.trim()); } finally { setBusy(false); }
      }}>
        <select className="search" style={{ width: 148 }} value={field} disabled={busy || props.locked}
          title="Part field this answer sets" onChange={(e) => { setField(e.target.value as AnswerField); setV(""); }}>
          {ANSWER_FIELDS.map((f) => <option key={f.value} value={f.value}>{f.label}</option>)}
        </select>
        {field === "orientation" ? (
          <select className="search" style={{ flex: 1 }} value={v} disabled={busy || props.locked} aria-label="Build orientation" onChange={(e) => setV(e.target.value)}>
            <option value="">Select build orientation…</option>
            {PRINT_ORIENTATIONS.map((ax) => <option key={ax} value={ax}>{ax.toUpperCase()} up</option>)}
          </select>
        ) : field === "load_direction" ? (
          <select className="search" style={{ flex: 1 }} value={v} disabled={busy || props.locked} aria-label="Load direction" onChange={(e) => setV(e.target.value)}>
            <option value="">Select load direction…</option>
            {LOAD_DIRECTIONS.map((ax) => <option key={ax} value={ax}>{ax.toUpperCase()}</option>)}
          </select>
        ) : (
          <input ref={input} value={v} onChange={(e) => setV(e.target.value)} disabled={busy || props.locked}
            placeholder={answerPlaceholder(props.q, field, props.draft.routing.family)}
            inputMode={isQty ? "numeric" : isNum ? "decimal" : undefined}
            onKeyDown={(e) => { if (e.key === "Escape") (e.target as HTMLInputElement).blur(); e.stopPropagation(); }} />
        )}
        <button className="btn primary" disabled={busy || !valid || props.locked}>{busy ? "Re-drafting…" : "Save"}</button>
      </form>
      <p className="faint" style={{ margin: "6px 0 0", fontSize: 12 }}>Saving re-drafts routing, inspection plan and drawing with the new value.</p>
      </>)}
    </div>
  );
}

export function QuestionsTab(props: {
  draft: Draft;
  onAnswer: OnAnswer;
  onAnswerBatch?: OnAnswerBatch;
  onReason?: OnReason;
  locked: boolean;
  focus?: { index: number; n: number } | null;
}) {
  const { draft } = props;
  const qs = openQuestions(draft);
  const answered = answeredQuestions(draft);
  const dec = openDecisions(draft);
  const p = draft.part;
  const g = draft.geometry;
  const isBought = p.make_buy === "buy" || draft.routing.family === "buy";
  const isConsumable = p.make_buy === "consumable";
  const isPurchased = isBought || isConsumable;
  const size = g.bbox ? [g.bbox.max.x - g.bbox.min.x, g.bbox.max.y - g.bbox.min.y, g.bbox.max.z - g.bbox.min.z] : null;
  const hasStock = !isPurchased && g.stock_size_mm.some((n) => n > 0);
  const stockVol = g.volume_mm3 + g.removed_volume_mm3;
  const srcName = fileName(g.source_file || p.step_path || "") || "—";
  const hasPrintSpecQ = qs.some(([, q]) => isPrintSpecQuestion(q));
  const submitBatch = async (payload: Answers) => {
    if (props.onAnswerBatch) return props.onAnswerBatch(payload);
    for (const [k, val] of Object.entries(payload)) {
      if (isPrintSpecField(k) && (typeof val === "string" || typeof val === "number")) {
        await props.onAnswer(k, val);
      }
    }
  };
  return (
    <div className="tabbody">
      <div className="qlist">
        {qs.length === 0 && <div className="muted">No open questions.</div>}
        {shopFindings(draft).length > 0 && (
          <div className="shop-findings">
            <div className="dh">Shop gaps for this part</div>
            <ul>{shopFindings(draft).map((f) => (
              <li key={f.fix.href}>{f.message}<br /><ShopFixLink fix={f.fix} draftId={draft.id} partLabel={draft.part.part_number} compact /></li>
            ))}</ul>
          </div>
        )}
        {hasPrintSpecQ && (
          <div className="q print-spec-card">
            <p>Structural print specification (answer all fields together)</p>
            <PrintSpecForm draft={draft} locked={props.locked} onSubmit={submitBatch} />
          </div>
        )}
        {qs.map(([i, q], k) => (
          <Question key={q} q={q} index={i} draft={draft} locked={props.locked} onAnswer={props.onAnswer} onReason={props.onReason}
            clears={dec.questions[k]?.clears.length ?? 0} touches={dec.questions[k]?.touches.length ?? 0}
            focus={props.focus?.index === i ? props.focus.n : 0} />
        ))}
        {answered.size > 0 && (
          <div className="q answered">
            <p className="faint" style={{ margin: "0 0 6px" }}>Answered with a reason (printed on the traveler)</p>
            <ul style={{ margin: 0, paddingLeft: 18 }}>
              {[...answered].map(([q, a]) => (
                <li key={q}>{q} <span className="faint">— {a.reason} ({a.by}{a.at ? `, ${String(a.at).slice(0, 10)}` : ""})</span></li>
              ))}
            </ul>
          </div>
        )}
      </div>
      <dl className="facts">
        <dt>Part</dt><dd>{p.part_number} rev {p.revision}</dd>
        <dt>Item type</dt><dd>{isConsumable ? "Consumable" : isBought ? "Buy" : "Make"}{p.serialized ? " · Serialized" : ""}</dd>
        <dt>Description</dt><dd>{p.description || "—"}</dd>
        {isPurchased && <><dt>Supplier</dt><dd>{p.supplier || <span className="faint">not given</span>}</dd></>}
        {isPurchased && <><dt>MPN</dt><dd className="num">{p.mpn || <span className="faint">not given</span>}</dd></>}
        {(isPurchased || p.unit_cost != null) && (
          <><dt>Unit cost</dt><dd className="num">{p.unit_cost != null ? fmtCost(p.unit_cost, p.currency) : <span className="faint">not given</span>}</dd></>
        )}
        {p.mass_kg != null && <><dt>Declared mass</dt><dd className="num">{p.mass_kg.toFixed(4)} kg</dd></>}
        {p.facility && <><dt>Facility</dt><dd>{p.facility}</dd></>}
        {p.spec && <><dt>Specification</dt><dd>{p.spec}</dd></>}
        {p.ply_schedule && <><dt>Ply schedule</dt><dd>{p.ply_schedule}</dd></>}
        {p.cure_cycle && <><dt>Cure cycle</dt><dd>{p.cure_cycle}</dd></>}
        {(p.cut_dxf_path || p.dxf_file) && <><dt>1:1 Cut DXF</dt><dd className="num">{fileName(p.cut_dxf_path || p.dxf_file || "")}</dd></>}
        <dt>Material</dt><dd>{p.material ?? <span className="faint">not given</span>}</dd>
        {!isPurchased && <><dt>Lot size</dt><dd>{p.quantity ?? <span className="faint">not given</span>}</dd></>}
        {!isPurchased && <><dt>Finish</dt><dd>{p.finish ?? "—"}</dd></>}
        <dt>Source file</dt><dd className="num">{srcName}</dd>
        {size && size.some((n) => n > 0) && <><dt>Size</dt><dd className="num">{size.map((n) => n.toFixed(1)).join(" × ")} mm</dd></>}
        {hasStock && <><dt>Stock</dt><dd className="num">{g.stock} {g.stock_size_mm.map((n) => n.toFixed(0)).join(" × ")} mm</dd></>}
        {!isPurchased && stockVol > 0 && (
          <><dt>Volume</dt><dd className="num">{(g.volume_mm3 / 1000).toFixed(1)} cm³ (removed {(g.removed_volume_mm3 / 1000).toFixed(1)} cm³)</dd></>
        )}
        {!isPurchased && <><dt>Faces / features</dt><dd className="num">{g.face_count} / {g.features.length}</dd></>}
        {!isPurchased && <><dt>PMI</dt><dd>{g.has_pmi ? "yes" : "no"}</dd></>}
        {p.notes && p.notes.length > 0 && <><dt>Notes</dt><dd>{p.notes.join(" · ")}</dd></>}
      </dl>
    </div>
  );
}
