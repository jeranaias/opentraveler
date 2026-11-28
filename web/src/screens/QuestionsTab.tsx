import { useState } from "react";
import type { Draft } from "../types";
import { ANSWER_FIELDS, questionField, type AnswerField } from "../flags";
import { ShopFixLink } from "../components/ShopFixLink";
import { questionFix, shopFindings } from "../shopTypes";

type OnAnswer = (field: AnswerField, value: string | number) => Promise<unknown>;

function Question(props: { q: string; onAnswer: OnAnswer; locked: boolean; draft: Draft }) {
  const fix = questionFix(props.draft, props.q);
  const [field, setField] = useState<AnswerField>(() => questionField(props.q));
  const [v, setV] = useState("");
  const [busy, setBusy] = useState(false);
  const isQty = field === "quantity";
  const valid = v.trim() !== "" && (!isQty || /^[1-9]\d*$/.test(v.trim()));
  return (
    <div className="q">
      <p>{props.q}</p>
      {fix && <p style={{ margin: "0 0 8px" }}><ShopFixLink fix={fix} draftId={props.draft.id} partLabel={props.draft.part.part_number} /></p>}
      <form onSubmit={async (e) => {
        e.preventDefault();
        if (!valid) return;
        setBusy(true);
        try { await props.onAnswer(field, isQty ? Number(v.trim()) : v.trim()); } finally { setBusy(false); }
      }}>
        <select className="search" style={{ width: 130 }} value={field} disabled={busy || props.locked}
          title="Part field this answer sets" onChange={(e) => setField(e.target.value as AnswerField)}>
          {ANSWER_FIELDS.map((f) => <option key={f.value} value={f.value}>{f.label}</option>)}
        </select>
        <input value={v} onChange={(e) => setV(e.target.value)} disabled={busy || props.locked}
          placeholder={isQty ? "pcs" : "Answer"} inputMode={isQty ? "numeric" : undefined}
          onKeyDown={(e) => { if (e.key === "Escape") (e.target as HTMLInputElement).blur(); e.stopPropagation(); }} />
        <button className="btn primary" disabled={busy || !valid || props.locked}>{busy ? "Re-drafting…" : "Save"}</button>
      </form>
      <p className="faint" style={{ margin: "6px 0 0", fontSize: 12 }}>Saving re-drafts routing, inspection plan and drawing with the new value.</p>
    </div>
  );
}

export function QuestionsTab(props: { draft: Draft; onAnswer: OnAnswer; locked: boolean }) {
  const { draft } = props;
  const qs = draft.routing.questions;
  const p = draft.part;
  const g = draft.geometry;
  const size = g.bbox ? [g.bbox.max.x - g.bbox.min.x, g.bbox.max.y - g.bbox.min.y, g.bbox.max.z - g.bbox.min.z] : null;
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
        {qs.map((q) => <Question key={q} q={q} draft={draft} locked={props.locked} onAnswer={props.onAnswer} />)}
      </div>
      <dl className="facts">
        <dt>Part</dt><dd>{p.part_number} rev {p.revision}</dd>
        <dt>Description</dt><dd>{p.description || "—"}</dd>
        <dt>Material</dt><dd>{p.material ?? <span className="faint">not given</span>}</dd>
        <dt>Lot size</dt><dd>{p.quantity ?? <span className="faint">not given</span>}</dd>
        <dt>Finish</dt><dd>{p.finish ?? "—"}</dd>
        <dt>Source file</dt><dd className="num">{g.source_file}</dd>
        {size && <><dt>Size</dt><dd className="num">{size.map((n) => n.toFixed(1)).join(" × ")} mm</dd></>}
        <dt>Stock</dt><dd className="num">{g.stock} {g.stock_size_mm.map((n) => n.toFixed(0)).join(" × ")} mm</dd>
        <dt>Volume</dt><dd className="num">{(g.volume_mm3 / 1000).toFixed(1)} cm³ (removed {(g.removed_volume_mm3 / 1000).toFixed(1)} cm³)</dd>
        <dt>Faces / features</dt><dd className="num">{g.face_count} / {g.features.length}</dd>
        <dt>PMI</dt><dd>{g.has_pmi ? "yes" : "no"}</dd>
      </dl>
    </div>
  );
}
