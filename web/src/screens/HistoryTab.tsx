import { useEffect, useState } from "react";
import { api } from "../api";
import type { AuditRow, Draft } from "../types";
import { fmtTime } from "../format";

function show(v: unknown): string {
  if (v == null) return "—";
  if (typeof v === "object") {
    const o = v as Record<string, unknown>;
    // confidence objects: summarise instead of dumping JSON
    if ("ready" in o && "score" in o) return `${o.ready ? "ready" : "flagged"} ${Number(o.score).toFixed(2)}`;
    return JSON.stringify(v);
  }
  return String(v);
}

/** How the actor's identity was established: signed in through the proxy, or typed in local mode. */
function authOf(e: AuditRow): { tag: string; title: string } | null {
  const a = e.auth as { mode?: string; roles?: string[] } | null | undefined;
  if (!a || !a.mode) return null;
  const roles = (a.roles ?? []).join(", ") || "no roles";
  if (a.mode === "local") return { tag: "local", title: `Local mode: name typed, not signed in (${roles})` };
  return { tag: a.mode === "proxy" ? "signed in" : a.mode, title: `Identity from the sign-in proxy (${roles})` };
}

/** Audit trail from GET /drafts/{id}/audit, newest first. Falls back to draft.edits. */
export function HistoryTab(props: { draft: Draft }) {
  const { draft } = props;
  const [rows, setRows] = useState<AuditRow[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const stamp = `${draft.status}|${draft.edits.length}|${draft.approved_at ?? ""}`;

  useEffect(() => {
    let off = false;
    (async () => {
      try { const r = await (await api()).getAudit(draft.id); if (!off) { setRows(r); setErr(null); } }
      catch (e) {
        if (off) return;
        setErr(String((e as Error).message ?? e));
        setRows(draft.edits.map((e) => ({ ...e, at: String(e.at ?? ""), action: String(e.action ?? "edit") })));
      }
    })();
    return () => { off = true; };
  }, [draft.id, stamp]); // eslint-disable-line react-hooks/exhaustive-deps

  const list = rows ? [...rows].reverse() : [];
  return (
    <div className="tabbody">
      {err && <div className="warn-box" style={{ margin: 10 }}>Audit trail unavailable ({err}); showing draft edits.</div>}
      <table className="grid">
        <colgroup><col style={{ width: 112 }} /><col style={{ width: 96 }} /><col style={{ width: 96 }} /><col style={{ width: "18%" }} /><col /><col style={{ width: "18%" }} /></colgroup>
        <thead>
          <tr><th>Time</th><th>By</th><th>Action</th><th>Field</th><th>Change</th><th>Reason</th></tr>
        </thead>
        <tbody>
          {list.map((e, i) => (
            <tr key={e.seq ?? i}>
              <td className="num">{fmtTime(e.at)}</td>
              <td>
                {show(e.actor ?? e.by)}
                {authOf(e) && <span className="auth-tag" title={authOf(e)!.title}>{authOf(e)!.tag}</span>}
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
          {rows && list.length === 0 && <tr><td colSpan={6} className="empty">No history yet.</td></tr>}
          {!rows && <tr><td colSpan={6} className="empty">Loading…</td></tr>}
        </tbody>
      </table>
    </div>
  );
}
