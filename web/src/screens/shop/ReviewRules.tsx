import { useCallback, useEffect, useState } from "react";
import { api } from "../../api";
import type { ReviewRule } from "../../shopTypes";
import type { Me } from "../../types";

const fmtWhen = (iso: string) => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
};

/** Shop > Review rules: the kinds of decision the shop always accepts, who set each and when. */
export function ReviewRulesSection(props: { refresh: number; toast: (m: string, err?: boolean) => void; onCount?: (n: number) => void }) {
  const [rules, setRules] = useState<ReviewRule[] | null>(null);
  const [me, setMe] = useState<Me | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const { toast, onCount } = props;

  const load = useCallback(async () => {
    try {
      const a = await api();
      const [r, m] = await Promise.all([a.reviewRules(), a.me().catch(() => null)]);
      setRules(r); setMe(m); setErr(null); onCount?.(r.length);
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
  }, [onCount]);
  useEffect(() => { void load(); }, [load, props.refresh]);

  const approver = !me || me.roles.includes("approver");
  const remove = async (r: ReviewRule) => {
    if (!window.confirm(`Delete the rule "${r.name}"? Lines it already confirmed stay confirmed; new drafts ask again.`)) return;
    setBusy(r.id);
    try { await (await api()).deleteReviewRule(r.id); toast(`Deleted rule: ${r.name}`); void load(); }
    catch (e) { toast(e instanceof Error ? e.message : String(e), true); }
    finally { setBusy(null); }
  };

  return (
    <div className="shop-sec">
      <div className="shop-sec-head">
        <div>
          <h2>Review rules</h2>
          <div className="muted">
            Kinds of decision the shop always accepts. Each line a rule confirms says so in its history.
            Rules never cover failed checks, missing print data, the drawing or approval.
          </div>
        </div>
      </div>
      {err && <div className="shop-problems"><div className="dh">Could not load the rules</div><div>{err}</div></div>}
      {!rules && !err && <div className="card shop-sk"><div className="sk-line" style={{ width: "40%" }} /><div className="sk-line" style={{ width: "65%" }} /></div>}
      {rules && !rules.length && (
        <div className="card rr-empty muted">
          No rules. Add one from <a href="#/decisions">Decisions</a> with "Always accept this kind".
        </div>
      )}
      {rules && rules.length > 0 && (
        <div className="card rr-list">
          {rules.map((r) => (
            <div key={r.id} className="rr-row">
              <div className="rr-main">
                <div className="rr-name">{r.name}</div>
                <div className="muted rr-meta">Set by <b>{r.created_by}</b> · {fmtWhen(r.created_at)}{r.reason ? <> · “{r.reason}”</> : null}</div>
              </div>
              {approver && (
                <button className="btn small ghost danger" disabled={busy === r.id} onClick={() => void remove(r)} aria-label={`Delete rule ${r.name}`}>
                  {busy === r.id ? "Deleting…" : "Delete"}
                </button>
              )}
            </div>
          ))}
        </div>
      )}
      {!approver && <div className="muted small">Adding or deleting a rule needs the approver role.</div>}
    </div>
  );
}
