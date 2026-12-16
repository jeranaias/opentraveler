import { useEffect, useMemo, useRef, useState } from "react";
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
  const [err, setErr] = useState<string | null>(null);
  if (!props.onReason) {
    return <div className="faint" role="note" style={{ fontSize: 12 }}>Reason capture is unavailable in this view.</div>;
  }
  const valid = v.trim().length >= 10;
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!valid || busy || props.locked) return;
    setBusy(true);
    setErr(null);
    try {
      const res = await props.onReason!(props.index, v.trim());
      if (res === false) setErr("Could not save answer — please try again.");
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <form onSubmit={(e) => void submit(e)}>
        <input className="search" style={{ flex: 1 }} value={v} onChange={(e) => setV(e.target.value)} disabled={busy || props.locked}
          placeholder="Answer with a reason, e.g. the small bodies are bought inserts on the print"
          onKeyDown={(e) => { if (e.key === "Escape") (e.target as HTMLInputElement).blur(); e.stopPropagation(); }} />
        <button className="btn primary" disabled={busy || !valid || props.locked}>{busy ? "Saving…" : "Answer"}</button>
      </form>
      {err && <div className="err-box" role="alert" style={{ marginTop: 6 }}>{err}</div>}
    </>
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
  const [err, setErr] = useState<string | null>(null);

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
    setErr(null);
    try {
      const res = await props.onSubmit(payload);
      if (res === false) setErr("Failed to save print specification.");
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="print-spec-form" onSubmit={(e) => void submit(e)} aria-label="Print specification answers">
      {err && <div className="err-box" role="alert" style={{ marginBottom: 8 }}>{err}</div>}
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
  const fix = useMemo(() => questionFix(props.draft, props.q, props.index), [props.draft, props.q, props.index]);
  const [field, setField] = useState<AnswerField>(() => questionField(props.q));
  const [v, setV] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const select = useRef<HTMLSelectElement>(null);
  const cardRef = useRef<HTMLDivElement>(null);
  // "Next decision" landed here: bring the card into view and put focus in the rendered answer control
  useEffect(() => {
    if (!props.focus) return;
    (input.current ?? select.current ?? cardRef.current)?.scrollIntoView({ block: "nearest" });
    (input.current ?? select.current)?.focus();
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
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!valid || busy || props.locked) return;
    setBusy(true);
    setErr(null);
    try {
      const res = await props.onAnswer(field, isNum ? Number(v.trim()) : v.trim());
      if (res === false) setErr("Failed to save answer.");
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div ref={cardRef} className={`q${props.focus ? " focus" : ""}`}>
      <p>{props.q}</p>
      {effect && <p className="q-effect">{effect}.</p>}
      {manualOpQuestion(props.q) !== null && (
        <p className="q-effect">Closes only when the routing has an operation for '{manualOpQuestion(props.q)}', or the finish no longer asks for it. Approval is blocked until then.</p>
      )}
      {fix && <p style={{ margin: "0 0 8px" }}><ShopFixLink fix={fix} draftId={props.draft.id} partLabel={props.draft.part.part_number} project={props.draft.part.project ?? undefined} /></p>}
      {reasonedQuestion(props.q) ? (<>
        {isShopQuestion(props.q) && <p className="faint" style={{ margin: "0 0 6px", fontSize: 12 }}>Add the work center on the Shop page and re-draft, or, when the route needs no such work center, answer with the reason.</p>}
        <ReasonForm index={props.index} onReason={props.onReason} locked={props.locked} />
        <p className="faint" style={{ margin: "6px 0 0", fontSize: 12 }}>The answer and its reason are recorded, audited and printed on the traveler.</p>
      </>) : isShopQuestion(props.q) ? (
        <p className="faint" style={{ margin: "6px 0 0", fontSize: 12 }}>Answered on the Shop page: add the work center, then re-draft this part.</p>
      ) : (<>
      <form onSubmit={(e) => void submit(e)}>
        <select className="search" style={{ width: 148 }} value={field} disabled={busy || props.locked}
          title="Part field this answer sets" onChange={(e) => { setField(e.target.value as AnswerField); setV(""); }}>
          {ANSWER_FIELDS.map((f) => <option key={f.value} value={f.value}>{f.label}</option>)}
        </select>
        {field === "orientation" ? (
          <select ref={select} className="search" style={{ flex: 1 }} value={v} disabled={busy || props.locked} aria-label="Build orientation" onChange={(e) => setV(e.target.value)}>
            <option value="">Select build orientation…</option>
            {PRINT_ORIENTATIONS.map((ax) => <option key={ax} value={ax}>{ax.toUpperCase()} up</option>)}
          </select>
        ) : field === "load_direction" ? (
          <select ref={select} className="search" style={{ flex: 1 }} value={v} disabled={busy || props.locked} aria-label="Load direction" onChange={(e) => setV(e.target.value)}>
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
      {err && <div className="err-box" role="alert" style={{ marginTop: 6 }}>{err}</div>}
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
  const decByIndex = useMemo(() => {
    const m = new Map<number, { clears: number; touches: number }>();
    qs.forEach(([origIdx], pos) => {
      const entry = dec.questions[pos];
      if (entry) m.set(origIdx, { clears: entry.clears.length, touches: entry.touches.length });
    });
    return m;
  }, [qs, dec.questions]);
  const findings = useMemo(() => shopFindings(draft), [draft]);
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
        const res = await props.onAnswer(k, val);
        if (res === false) return false;
      }
    }
    return true;
  };
  return (
    <div className="tabbody">
      <div className="qlist">
        {qs.length === 0 && <div className="muted">No open questions.</div>}
        {findings.length > 0 && (
          <div className="shop-findings">
            <div className="dh">Shop gaps for this part</div>
            <ul>{findings.map((f, idx) => (
              <li key={`${f.fix.href}:${idx}`}>{f.message}<br /><ShopFixLink fix={f.fix} draftId={draft.id} partLabel={draft.part.part_number} project={draft.part.project ?? undefined} compact /></li>
            ))}</ul>
          </div>
        )}
        {hasPrintSpecQ && (
          <div className="q print-spec-card">
            <p>Structural print specification (answer all fields together)</p>
            <PrintSpecForm draft={draft} locked={props.locked} onSubmit={submitBatch} />
          </div>
        )}
        {qs.map(([i, q]) => {
          const counts = decByIndex.get(i);
          return (
            <Question key={`${i}:${q}`} q={q} index={i} draft={draft} locked={props.locked} onAnswer={props.onAnswer} onReason={props.onReason}
              clears={counts?.clears ?? 0} touches={counts?.touches ?? 0}
              focus={props.focus?.index === i ? props.focus.n : 0} />
          );
        })}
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
