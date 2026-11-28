import { draftConfirmations } from "../flags";
import { confirmationDecision, draftNotes, generalLines, isGeneralConfirmation } from "../decide";
import type { Draft } from "../types";
import { FlagShopFixes } from "./ShopFixLink";

/** Draft-level confirmations (each confirmed once at approval, with its own reason) and
 * draft-level notes (facts, no decision). Sits above the review tabs. */
export function DraftDecisions(props: { draft: Draft; onShowGeneral?: () => void }) {
  const { draft } = props;
  const conf = draftConfirmations(draft);
  const notes = draftNotes(draft);
  const general = generalLines(draft).length;
  if (!conf.length && !notes.length) return null;
  const done = !!draft.approved_by;
  return (
    <section className="draft-decisions" aria-label="Draft confirmations">
      {conf.length > 0 && (
        <div className="dd-card">
          <div className="dd-h">
            <span>{conf.length === 1 ? "1 draft confirmation" : `${conf.length} draft confirmations`}</span>
            <span className="faint">{done ? "confirmed at approval" : "confirm once at approval, each with its own reason"}</span>
          </div>
          <ul className="dd-list">
            {conf.map((c, i) => (
              <li key={i} className={done ? "done" : ""}>
                <div className="dd-what">{c}</div>
                <div className="dd-decide"><span className="dd-k">Decide</span>{confirmationDecision(c)}</div>
                <FlagShopFixes draft={draft} flagRef={`confirm:${i}`} />
                {isGeneralConfirmation(c) && general > 0 && props.onShowGeneral && (
                  <button className="btn small ghost dd-show" onClick={props.onShowGeneral}>
                    Show the {general} line{general > 1 ? "s" : ""}
                  </button>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
      {notes.length > 0 && (
        <ul className="dd-notes" aria-label="Draft notes">
          {notes.map((n, i) => <li key={i}>{n}</li>)}
        </ul>
      )}
    </section>
  );
}
