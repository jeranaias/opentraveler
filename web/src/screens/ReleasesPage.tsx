import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import { BASE, MOCK, api } from "../api";
import { fmtTime } from "../format";
import { opsApi, releasesCsvUrl } from "../ops/opsApi";
import { OUTCOME_LABEL, approvers, counts, csvQuery, filterReleases, shortHash, targetLabel, type ReleaseFilter } from "../ops/releases";
import type { ReleaseOutcome, ReleaseRecord } from "../ops/types";
import "../ops/ops.css";

const RESULTS: ("" | ReleaseOutcome)[] = ["", "released", "refused", "failed", "in_progress"];

function ResultCell(props: { r: ReleaseRecord }) {
  const { r } = props;
  const tone = r.result === "released" ? "ok" : r.result === "failed" ? "err" : r.result === "refused" ? "warn-soft" : "accent";
  return (
    <div className="rl-result">
      <span className={`chip ${tone}`}><span className="dot" />{OUTCOME_LABEL[r.result]}</span>
      {r.reason && <span className="rl-reason" title={r.reason}>{r.reason}</span>}
    </div>
  );
}

function ErpCell(props: { r: ReleaseRecord; erpLabel: string }) {
  const { carbon: c, links: l } = props.r;
  if (!c.item_id) return <span className="faint">—</span>;
  const id = (label: string, v: string | null, href: string | null) => v && (
    <span className="rl-id">
      <span className="k">{label}</span>
      {href ? <a className="num" href={href} target="_blank" rel="noreferrer noopener" title={`Open in ${props.erpLabel}: ${v}`}>{v}</a>
        : <span className="num" title={v}>{v}</span>}
    </span>
  );
  return (
    <div className="rl-ids">
      {id("Part", c.item_id, l.part)}
      {id("Method", c.make_method_id, l.make_method)}
      {id("Plan", c.inspection_plan_id, l.inspection_plan)}
    </div>
  );
}

function AttachCell(props: { r: ReleaseRecord }) {
  const a = props.r.attachments;
  const kinds = a.files.map((f) => f.kind.replace("drawing ", ""));
  return (
    <div className="rl-attach">
      {kinds.length > 0 && <span className="rl-files">{kinds.join(" · ")}</span>}
      {a.drawing !== "attached" && (
        <span className={a.drawing_withheld ? "warn-text rl-note" : "faint rl-note"} title={a.drawing}>{a.drawing}</span>
      )}
    </div>
  );
}

function Detail(props: { r: ReleaseRecord }) {
  const { r } = props;
  return (
    <div className="rl-detail">
      <dl>
        <dt>Draft</dt><dd><a href={`#/drafts/${encodeURIComponent(r.draft_id)}`} className="num">{r.draft_id}</a>{r.draft_revision != null && <span className="faint"> · draft revision {r.draft_revision}</span>}</dd>
        <dt>Requested</dt><dd>{r.requested_by} · <span className="num">{fmtTime(r.requested_at)}</span></dd>
        <dt>Approval</dt><dd>{r.approved_by ? <>{r.approved_by} · <span className="num">{fmtTime(r.approved_at)}</span>{r.approval_auth && <span className="faint"> · identified by {r.approval_auth === "local" ? "typed name (local mode)" : r.approval_auth === "proxy" ? "sign-in proxy" : r.approval_auth}</span>}</> : <span className="faint">no approval in force</span>}</dd>
        <dt>Content hash</dt><dd className="num rl-hash">{r.content_sha256 ?? "—"}</dd>
        <dt>Target</dt><dd>{targetLabel(r.target)}{!r.target.recorded && <span className="faint"> (instance not recorded for this job)</span>}</dd>
        {r.job_id && <><dt>Job</dt><dd className="num">{r.job_id} · {r.state}</dd></>}
        {r.carbon.operations > 0 && <><dt>Operations</dt><dd className="num">{r.carbon.operations}</dd></>}
        <dt>Files</dt>
        <dd>
          {r.attachments.files.length
            ? r.attachments.files.map((f) => <div key={f.name} className="num">{f.name} <span className="faint">({f.bytes.toLocaleString()} B)</span></div>)
            : <span className="faint">none</span>}
          <div className={r.attachments.drawing_withheld ? "warn-text" : "muted"}>Drawing: {r.attachments.drawing}</div>
        </dd>
        {r.reason && <><dt>{r.result === "refused" ? "Refused" : "Error"}</dt><dd className="rl-err">{r.reason}</dd></>}
        {r.readback_diff.length > 0 && <><dt>Read-back</dt><dd><ul>{r.readback_diff.map((d, i) => <li key={i}>{d}</li>)}</ul></dd></>}
        {r.warnings.length > 0 && <><dt>Flags</dt><dd><ul>{r.warnings.map((d, i) => <li key={i}>{d}</li>)}</ul></dd></>}
      </dl>
    </div>
  );
}

function Empty(props: { total: number; erpLabel: string }) {
  if (props.total > 0) return <div className="empty">No release attempts match these filters.</div>;
  return (
    <div className="ops-empty">
      <svg width="34" height="34" viewBox="0 0 34 34" aria-hidden="true"><rect x="5" y="7" width="24" height="20" rx="3" fill="none" stroke="currentColor" strokeWidth="1.4" opacity="0.5" /><path d="M10 14h14M10 19h9" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" opacity="0.5" /><path d="M21 22l2.5 2.5L28 20" stroke="var(--accent)" strokeWidth="1.7" fill="none" strokeLinecap="round" strokeLinejoin="round" /></svg>
      <h2>No releases yet</h2>
      <p>
        A release happens on a draft's page: an approver reviews every flagged line and approves, which signs the
        draft's content with a hash; then <b>Release…</b> writes the routing and inspection plan into {props.erpLabel}
        and reads them back. Every attempt is listed here, released, refused or failed, with who approved it, the
        signed hash, the {props.erpLabel} records and the files that went with it.
      </p>
      {MOCK && <p className="faint">Sample data: the sample drafts start drafted and this page talks to no external {props.erpLabel}, so no release is recorded here.</p>}
      <a className="btn" href="#/">Go to Parts</a>
    </div>
  );
}

export function ReleasesPage(props: { erpLabel?: string }) {
  const erpLabel = props.erpLabel || "ERP";
  const [rows, setRows] = useState<ReleaseRecord[] | null>(null);
  const [projects, setProjects] = useState<string[]>([]);
  const [project, setProject] = useState<string>("");
  const [err, setErr] = useState<string | null>(null);
  const [f, setF] = useState<ReleaseFilter>({ part: "", approver: "", result: "" });
  const [open, setOpen] = useState<string | null>(null);

  const load = useCallback(async () => {
    try { setRows((await opsApi.listReleases()).releases); setErr(null); }
    catch (e) { setErr(String((e as Error).message ?? e)); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    let off = false;
    void (async () => {
      try {
        const s = await (await api()).summary();
        if (!off) {
          setProjects(s.projects);
          if (s.projects.length && !project) setProject(s.projects[0]);
        }
      } catch { /* older API without summary */ }
    })();
    return () => { off = true; };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const shown = useMemo(() => (rows ? filterReleases(rows, f) : null), [rows, f]);
  const c = useMemo(() => counts(rows ?? []), [rows]);
  const names = useMemo(() => approvers(rows ?? []), [rows]);
  const tdpProject = project || projects[0] || "default";

  return (
    <div className="page ops">
      <div className="page-head">
        <div className="ph-title">
          <h1>Releases</h1>
          <span className="muted">Every release attempt to {erpLabel}, newest first: who approved, what was signed, where it went and what came back.</span>
        </div>
        {rows && rows.length > 0 && (
          <div className="stats">
            <div className="stat ok"><span className="v num">{c.released}</span><span className="l">Released</span></div>
            <div className="stat warn"><span className="v num">{c.refused}</span><span className="l">Refused</span></div>
            <div className="stat"><span className="v num">{c.failed}</span><span className="l">Failed</span></div>
          </div>
        )}
      </div>
      <div className="toolbar">
        {projects.length > 0 && (
          <select className="select" value={project} aria-label="Project for Technical Data Package" onChange={(e) => setProject(e.target.value)}>
            {projects.map((p) => <option key={p} value={p}>{p}</option>)}
          </select>
        )}
        {MOCK
          ? <button className="btn" disabled title="Run the server to generate a Technical Data Package ZIP">Download TDP ZIP</button>
          : <a className="btn" href={`${BASE}/projects/${encodeURIComponent(tdpProject)}/package.zip`} download title={`Download Technical Data Package ZIP for ${tdpProject}`}>Download TDP ZIP</a>}
        <div className="spacer" />
        <button className="btn ghost" onClick={() => void load()}>Refresh</button>
        {MOCK
          ? <button className="btn" disabled title="Sample data has no release records">Export CSV</button>
          : <a className="btn" href={releasesCsvUrl(csvQuery(f))} download title="Download the filtered register as CSV (generated by the server)">Export CSV</a>}
      </div>
      {rows && rows.length > 0 && (
        <div className="toolbar">
          <div className="searchbox">
            <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><circle cx="7" cy="7" r="4.5" stroke="currentColor" strokeWidth="1.5" fill="none" /><path d="M10.5 10.5L14 14" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>
            <input placeholder="Part number" value={f.part} aria-label="Filter by part number"
              onChange={(e) => setF({ ...f, part: e.target.value })}
              onKeyDown={(e) => { if (e.key === "Escape") setF({ ...f, part: "" }); }} />
          </div>
          <select className="select" value={f.approver} aria-label="Filter by approver" onChange={(e) => setF({ ...f, approver: e.target.value })}>
            <option value="">All approvers</option>
            {names.map((n) => <option key={n} value={n}>{n}</option>)}
          </select>
          <div className="seg" role="tablist" aria-label="Filter by result">
            {RESULTS.map((x) => (
              <button key={x || "all"} role="tab" aria-selected={f.result === x} className={f.result === x ? "on" : ""} onClick={() => setF({ ...f, result: x })}>
                {x ? OUTCOME_LABEL[x] : "All"}
                <span className="n num">{x ? c[x] : rows.length}</span>
              </button>
            ))}
          </div>
        </div>
      )}
      {err && <div className="err-box">Could not load releases: {err}</div>}
      {!rows && !err && <div className="empty">Loading…</div>}
      {shown && shown.length === 0 && <Empty total={rows?.length ?? 0} erpLabel={erpLabel} />}
      {shown && shown.length > 0 && (
        <div className="card ops-table">
          <table className="grid rl">
            <thead>
              <tr>
                <th>Part / rev</th><th>Approver</th><th>Approved</th><th>Content hash</th><th>Released</th>
                <th>Target</th><th>{erpLabel}</th><th>Result</th><th>Attached</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((r) => (
                <Fragment key={r.id}>
                  <tr className={`clickable${open === r.id ? " selected" : ""}`} onClick={() => setOpen(open === r.id ? null : r.id)}
                    aria-expanded={open === r.id}>
                    <td>
                      <span className="num rl-pn">{r.part_number ?? "—"}</span>
                      {r.part_revision && <span className="faint"> rev {r.part_revision}</span>}
                    </td>
                    <td>{r.approved_by ?? <span className="faint">—</span>}</td>
                    <td className="num">{fmtTime(r.approved_at)}</td>
                    <td className="num" title={r.content_sha256 ?? "no signed approval"}>{shortHash(r.content_sha256)}</td>
                    <td className="num">{r.released_at ? fmtTime(r.released_at) : <span className="faint">—</span>}</td>
                    <td className="rl-target" title={targetLabel(r.target, erpLabel)}>{targetLabel(r.target, erpLabel)}</td>
                    <td onClick={(e) => e.stopPropagation()}><ErpCell r={r} erpLabel={erpLabel} /></td>
                    <td><ResultCell r={r} /></td>
                    <td><AttachCell r={r} /></td>
                  </tr>
                  {open === r.id && <tr className="detail"><td colSpan={9}><Detail r={r} /></td></tr>}
                </Fragment>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
