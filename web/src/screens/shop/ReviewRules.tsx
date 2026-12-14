import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../api";
import type { ReviewRule } from "../../shopTypes";
import type { Me } from "../../types";

const fmtWhen = (iso: string) => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
};

/** Shop > Review rules: the kinds of decision the shop always accepts, who set each and when. */
export function ReviewRulesSection(props: {
  refresh: number; version?: string; toast: (m: string, err?: boolean) => void; onCount?: (n: number) => void;
  /** first-render state (server render and tests); the browser still loads both from the API */
  initialRules?: ReviewRule[] | null; initialMe?: Me | null;
}) {
  const [rules, setRules] = useState<ReviewRule[] | null>(props.initialRules ?? null);
  const [me, setMe] = useState<Me | null>(props.initialMe ?? null);
  const [meErr, setMeErr] = useState<string | null>(null);
  const [busyIds, setBusyIds] = useState<Set<string>>(() => new Set());
  const [err, setErr] = useState<string | null>(null);
  const { toast, onCount } = props;
  const onCountRef = useRef(onCount);
  onCountRef.current = onCount;
  const reqSeqRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);

  const load = useCallback(async () => {
    abortRef.current?.abort();
    const ac = new AbortController();
    abortRef.current = ac;
    const seq = ++reqSeqRef.current;
    try {
      const a = await api();
      const [r, meRes] = await Promise.all([
        a.reviewRules(ac.signal),
        a.me(ac.signal).then(
          (m) => ({ ok: true as const, m }),
          (e) => ({ ok: false as const, err: e instanceof Error ? e.message : String(e) }),
        ),
      ]);
      if (ac.signal.aborted || seq !== reqSeqRef.current) return;
      if (Array.isArray(r)) {
        setRules(r);
        setErr(null);
        onCountRef.current?.(r.length);
      } else {
        setRules([]);
        setErr("Unexpected review rules payload (expected a list).");
        onCountRef.current?.(0);
      }
      if (meRes.ok) {
        setMe(meRes.m);
        setMeErr(null);
      } else {
        setMe(null);
        setMeErr(meRes.err);
      }
    } catch (e) {
      if (ac.signal.aborted || seq !== reqSeqRef.current) return;
      setErr(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    void load();
    return () => { abortRef.current?.abort(); };
  }, [load, props.refresh]);

  const approver = !!me && !meErr && Array.isArray(me.roles) && me.roles.includes("approver");
  const remove = async (r: ReviewRule) => {
    if (busyIds.has(r.id)) return;
    if (!approver) return;
    if (!window.confirm(`Delete the rule "${r.name}"? Lines it already confirmed stay confirmed; new drafts ask again.`)) return;
    setBusyIds((prev) => { const next = new Set(prev); next.add(r.id); return next; });
    try {
      await (await api()).deleteReviewRule(r.id, {
        ...(props.version ? { version: props.version } : {}),
        reason: `Deleted review rule "${r.name}" from Shop > Review rules`,
      });
      toast(`Deleted rule: ${r.name}`);
      void load();
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e), true);
    } finally {
      setBusyIds((prev) => {
        if (!prev.has(r.id)) return prev;
        const next = new Set(prev);
        next.delete(r.id);
        return next;
      });
    }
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
      {err && <div className="shop-problems" role="alert"><div className="dh">Could not load the rules</div><div>{err}</div></div>}
      {meErr && <div className="warn-box" role="status">Sign-in identity unavailable ({meErr}); rule deletion is disabled until signed in.</div>}
      {!rules && !err && <div className="card shop-sk"><div className="sk-line" style={{ width: "40%" }} /><div className="sk-line" style={{ width: "65%" }} /></div>}
      {rules && !rules.length && (
        <div className="card rr-empty muted">
          No rules. Add one from <a href="#/decisions">Decisions</a> with "Always accept this kind".
        </div>
      )}
      {rules && rules.length > 0 && (
        <div className="card rr-list">
          {rules.map((r) => {
            const rowBusy = busyIds.has(r.id);
            return (
              <div key={r.id} className="rr-row">
                <div className="rr-main">
                  <div className="rr-name">{r.name}</div>
                  <div className="muted rr-meta">Set by <b>{r.created_by}</b> · {fmtWhen(r.created_at)}{r.reason ? <> · “{r.reason}”</> : null}</div>
                </div>
                {approver && (
                  <button type="button" className="btn small ghost danger" disabled={rowBusy} onClick={() => void remove(r)} aria-label={`Delete rule ${r.name}`}>
                    {rowBusy ? "Deleting…" : "Delete"}
                  </button>
                )}
              </div>
            );
          })}
        </div>
      )}
      {me && !approver && <div className="muted small">Adding or deleting a rule needs the approver role.</div>}
    </div>
  );
}
