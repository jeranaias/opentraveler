import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api";
import { auditActor, type AuditRow, type Draft } from "../types";
import { fmtTime } from "../format";

function show(v: unknown): string {
  if (v == null) return "—";
  if (typeof v === "object") {
    const o = v as Record<string, unknown>;
    // confidence objects: summarise instead of dumping JSON
    if (typeof o.ready === "boolean" && typeof o.score === "number" && Number.isFinite(o.score)
      && (Array.isArray(o.reasons) || o.estimates != null)) {
      return `${o.ready ? "ready" : "flagged"} ${o.score.toFixed(2)}`;
    }
    try {
      return JSON.stringify(v);
    } catch {
      return String(v);
    }
  }
  return String(v);
}

/** How the actor's identity was established: signed in through the proxy, or typed in local mode. */
function authOf(e: AuditRow): { tag: string; title: string } | null {
  if (e.action?.endsWith("(unaudited)")) {
    return { tag: "unaudited", title: "Local draft edit shown while audit endpoint was unreachable" };
  }
  const a = e.auth as { mode?: string; roles?: string[] } | null | undefined;
  if (!a || !a.mode) return null;
  const roles = (a.roles ?? []).join(", ") || "no roles";
  if (a.mode === "local") return { tag: "local", title: `Local mode: name typed, not signed in (${roles})` };
  return { tag: a.mode === "proxy" ? "signed in" : a.mode, title: `Identity from the sign-in proxy (${roles})` };
}

/** Audit trail from GET /drafts/{id}/audit, newest first. Explicitly labels fallback rows when unreachable. */
export function HistoryTab(props: { draft: Draft }) {
  const { draft } = props;
  const [rows, setRows] = useState<AuditRow[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [reloadSeq, setReloadSeq] = useState(0);
  const stamp = `${draft.status}|${draft.edits.length}|${draft.approved_at ?? ""}|${reloadSeq}`;

  const retry = useCallback(() => setReloadSeq((n) => n + 1), []);

  useEffect(() => {
    const ac = new AbortController();
    setErr(null);
    (async () => {
      try {
        const raw = await (await api()).getAudit(draft.id);
        if (ac.signal.aborted) return;
        if (!Array.isArray(raw)) throw new Error("unexpected audit payload");
        setRows(raw);
        setErr(null);
      } catch (e) {
        if (ac.signal.aborted) return;
        setErr(e instanceof Error ? e.message : String(e));
        setRows(draft.edits.map((ed) => ({
          ...ed,
          at: ed.at ?? ed.timestamp ?? ed.time ?? "",
          action: `${String(ed.action ?? "edit")} (unaudited)`,
          auth: null,
        })));
      }
    })();
    return () => ac.abort();
  }, [draft.id, stamp]); // eslint-disable-line react-hooks/exhaustive-deps

  const decorated = useMemo(() => {
    if (!rows) return [];
    const sorted = [...rows].sort((a, b) => {
      if (a.seq != null && b.seq != null) return b.seq - a.seq;
      const ta = Date.parse(String(a.at ?? ""));
      const tb = Date.parse(String(b.at ?? ""));
      if (Number.isFinite(ta) && Number.isFinite(tb) && ta !== tb) return tb - ta;
      return 0;
    });
    return sorted.map((e) => ({ e, auth: authOf(e), actor: auditActor(e) }));
  }, [rows]);

  return (
    <div className="tabbody">
      {err && (
        <div className="warn-box" role="alert" style={{ margin: 10 }}>
          Audit trail unavailable ({err}); showing local draft edits (unaudited).{" "}
          <button type="button" className="btn small" onClick={retry}>Retry</button>
        </div>
      )}
      <table className="grid">
        <colgroup><col style={{ width: 112 }} /><col style={{ width: 96 }} /><col style={{ width: 96 }} /><col style={{ width: "18%" }} /><col /><col style={{ width: "18%" }} /></colgroup>
        <thead>
          <tr><th>Time</th><th>By</th><th>Action</th><th>Field</th><th>Change</th><th>Reason</th></tr>
        </thead>
        <tbody>
          {decorated.map(({ e, auth, actor }, i) => (
            <tr key={e.seq ?? i}>
              <td className="num">{fmtTime(e.at)}</td>
              <td>
                {actor}
                {auth && <span className="auth-tag" title={auth.title}>{auth.tag}</span>}
              </td>
              <td>{e.action}</td>
              <td className="num" style={{ wordBreak: "break-all" }}>{e.field ?? "—"}</td>
              <td style={{ overflowWrap: "anywhere" }}>
                {e.old != null && <><span className="num diff-old">{show(e.old)}</span>{" → "}</>}
                {e.new != null && <span className={`num${e.old != null ? " diff-new" : ""}`}>{show(e.new)}</span>}
                {e.detail != null && <span className="muted"> {show(e.detail)}</span>}
              </td>
              <td className="why">{typeof e.reason === "string" && e.reason ? e.reason : <span className="faint">—</span>}</td>
            </tr>
          ))}
          {rows && decorated.length === 0 && <tr><td colSpan={6} className="empty">Audit trail empty. <button type="button" className="linkbtn" onClick={retry}>Refresh</button></td></tr>}
          {!rows && !err && <tr><td colSpan={6} className="empty">Loading…</td></tr>}
        </tbody>
      </table>
    </div>
  );
}
