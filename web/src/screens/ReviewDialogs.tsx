import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import type { AcceptItem, Draft, JobState, Me } from "../types";
import { confirmationDecision, drawingNotReady, lineDecision, missingOperations } from "../decide";
import { acceptableRefs, confirmedConfirmations, independenceBlock, MIN_WAIVER_REASON, needsConfirm, openQuestions, pendingMerges, reasonOk, recentReason, refLabel, rememberReason, waiverReasonOk } from "../flags";
import { drawingProblems } from "../resolve";
import { ReasonField } from "../components/Review";
import { Dialog } from "../components/Dialog";

export function ShortcutsDialog(props: { onClose: () => void }) {
  const rows: [string, string][] = [
    ["n / Shift+n", "Next / previous card in the To decide list, then Approve"],
    ["j", "Next flagged line"],
    ["k", "Previous flagged line"],
    ["↓ / ↑", "Next / previous line in the current table"],
    ["Enter", "Edit the selected line (Enter again saves)"],
    ["Esc", "Cancel edit, clear selection, close dialog"],
    ["a", "Confirm the selected flagged line (asks for a reason); on a merge, keep yours"],
    ["s", "Setup view: the part as it sits for each machining setup"],
    ["← / →", "Previous / next setup (in setup view)"],
    ["c", "Colour faces: material, setups, features"],
    ["1 – 6", "To decide, Routing, Inspection, Drawing, Part, History"],
    ["?", "This list"],
  ];
  return (
    <Dialog title="Keyboard shortcuts" onClose={props.onClose}>
      <table className="keys">
        <tbody>
          {rows.map(([k, v]) => (
            <tr key={k}><td>{k.split(" ").map((p, i) => (p === "/" || p === "–" ? <span key={i}> {p} </span> : <kbd key={i}>{p}</kbd>))}</td><td>{v}</td></tr>
          ))}
        </tbody>
      </table>
      <p className="muted" style={{ marginBottom: 0 }}>Double-click a cell to edit that row. Hover a row, a face or a balloon to see the linked items; click to select.</p>
    </Dialog>
  );
}

function reasonsFor(d: Draft, ref: string): string[] {
  if (ref === "drawing") return d.drawing.confidence.reasons;
  const l = ref.startsWith("op:") ? d.routing.operations.find((x) => `op:${x.seq}` === ref)
    : d.inspection.characteristics.find((x) => `char:${x.id}` === ref);
  return l?.confidence.reasons ?? [];
}

/** Approval: critical lines and the drawing are confirmed one by one with their own
 * reason; the other flagged lines share one reason (any line can carry its own). */
export function ApproveDialog(props: {
  draft: Draft;
  me: Me | null;
  reviewer: string;
  /** what the engineer chose for a generated drawing that is not ready */
  drawingChoice?: "without" | "wait" | null;
  drawingWaiverReason?: string;
  erpLabel?: string;
  onClose: () => void;
  /** returns an error message to show, or null */
  onApprove: (accept: AcceptItem[], reason: string, withoutDrawing: boolean, waiverReason?: string) => Promise<string | null>;
}) {
  const { draft } = props;
  const erpLabel = props.erpLabel || "ERP";
  const questions = openQuestions(draft).map(([, q]) => q);
  const merges = pendingMerges(draft);
  const refs = acceptableRefs(draft);
  const confirms = refs.filter((r) => r.startsWith("confirm:"));
  const each = refs.filter((r) => !r.startsWith("confirm:") && needsConfirm(draft, r));
  const bulk = refs.filter((r) => !needsConfirm(draft, r));
  const user = props.me?.user ?? (props.me?.mode === "local" ? props.reviewer : "");
  const approver = !!props.me && (props.me.mode === "local" || (Array.isArray(props.me.roles) && props.me.roles.includes("approver")));
  const independent = independenceBlock(draft, user);
  // a generated sheet that is not ready is released without (STEP + inspection plan); the
  // shop's own PDF, when attached, replaces it
  const unmet = drawingNotReady(draft);
  const missingOps = missingOperations(draft);
  const blocked = !props.me || questions.length > 0 || merges.length > 0 || !approver || !!independent || missingOps.length > 0;
  const chosen = props.drawingChoice === "without";
  const pre = [...confirmedConfirmations(draft).values()];

  const [shared, setShared] = useState(recentReason());
  const [waiverReason, setWaiverReason] = useState(props.drawingWaiverReason ?? "");
  const [own, setOwn] = useState<Record<string, string>>(() => (chosen && refs.includes("drawing") && waiverReasonOk(props.drawingWaiverReason) ? { drawing: props.drawingWaiverReason!.trim() } : ({} as Record<string, string>)));
  const [ownOpen, setOwnOpen] = useState<Set<string>>(new Set());
  const [checked, setChecked] = useState<Set<string>>(() => new Set(chosen && refs.includes("drawing") ? ["drawing"] : []));
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [withoutDrawing, setWithoutDrawing] = useState(chosen);

  const sharedOk = reasonOk(shared);
  const waiverOk = !unmet || (withoutDrawing && waiverReasonOk(waiverReason));
  const missingEach = [...confirms, ...each].filter((r) => !checked.has(r) || !reasonOk(own[r]));
  const missingBulk = bulk.filter((r) => !reasonOk(own[r]) && !sharedOk);
  const ready = !blocked && missingEach.length === 0 && missingBulk.length === 0 && waiverOk;
  const n = refs.length - confirms.length;
  const c = confirms.length;

  const submit = async () => {
    if (!ready || busy) return;
    setBusy(true);
    setErr(null);
    const items: AcceptItem[] = refs.map((ref) => {
      const r = reasonOk(own[ref]) ? own[ref].trim() : undefined;
      return each.includes(ref) || confirms.includes(ref) ? { ref, reason: r, confirm: true } : r ? { ref, reason: r } : { ref };
    });
    if (sharedOk) rememberReason(shared);
    try {
      const msg = await props.onApprove(items, sharedOk ? shared.trim() : "", unmet && withoutDrawing, unmet && withoutDrawing ? waiverReason.trim() : undefined);
      setErr(msg);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const toggle = (set: Set<string>, ref: string) => { const s = new Set(set); if (s.has(ref)) s.delete(ref); else s.add(ref); return s; };

  return (
    <Dialog
      title={n ? `Approve with ${n} flagged line${n > 1 ? "s" : ""}` : "Approve draft"}
      onClose={props.onClose}
      wide={n + c > 0}
      footer={<>
        {!blocked && !ready && (n + c > 0 || unmet) && (
          <span className="faint foot-note">
            {[missingEach.length ? `${missingEach.length} to confirm` : "", missingBulk.length ? `${missingBulk.length} need a reason` : "",
              unmet && !withoutDrawing ? "drawing: attach PDF or waive with rationale" : unmet && !waiverReasonOk(waiverReason) ? `drawing waiver needs ${MIN_WAIVER_REASON}+ chars` : ""].filter(Boolean).join(" · ")}
          </span>
        )}
        <button className="btn" onClick={props.onClose}>Cancel</button>
        <button className="btn primary" disabled={busy || !ready} onClick={() => void submit()}>
          {(n ? `Accept ${n} line${n > 1 ? "s" : ""} and approve` : c ? "Confirm and approve" : "Approve") + (unmet && withoutDrawing ? " without drawing" : "")}
        </button>
      </>}
    >
      <div className="signer">
        <span>Approving as <b>{user || "—"}</b></span>
        {props.me && props.me.mode !== "local" && <span className="faint">{props.me.roles.join(", ")}</span>}
        {props.me?.mode === "local" && <span className="chip neutral" title={props.me.label ?? undefined}>Local mode</span>}
      </div>
      <p style={{ marginTop: 0 }} className="muted">
        {draft.part.part_number} rev {draft.part.revision}: {draft.routing.operations.length} operations, {draft.inspection.characteristics.length} characteristics.
        The approval is signed with a hash of the draft; any later edit revokes it.
        By approving, you take responsibility for this routing, inspection plan and drawing as released.
      </p>
      {independent && <div className="err-box">{independent}</div>}
      {!props.me && <div className="err-box">Sign in required (identity unresolved — cannot approve).</div>}
      {props.me && !approver && <div className="err-box">Approval needs the approver role. {props.me.user} has: {(props.me.roles ?? []).join(", ") || "no roles"}.</div>}
      {err && <div className="err-box">{err}</div>}
      {missingOps.length > 0 && (
        <div className="err-box">
          The routing has no operation for {missingOps.map((p) => `'${p}'`).join(", ")}. Add the operation or correct the finish first.
        </div>
      )}
      {pre.length > 0 && (
        <section className="acc pre">
          <div className="acc-h">Confirmed before approval <span className="faint">signed with this approval</span></div>
          <ul className="acc-list">
            {pre.map((p) => {
              const splitAt = p.text.search(/[.:]\s/);
              const title = splitAt >= 0 ? p.text.slice(0, splitAt + 1) : p.text;
              return (
                <li key={p.text}><div className="acc-li"><span className="acc-name">{title}
                  <span className="acc-why">{p.rule ? p.reason : `${p.by}: ${p.reason ?? "confirmed"}`}</span></span></div></li>
              );
            })}
          </ul>
        </section>
      )}
      {unmet && (
        <section className="acc no-drawing">
          <div className="acc-h">Drawing not ready (generator issue) <span className="faint">{drawingProblems(draft).problems.join("; ")}</span></div>
          <div className="acc-row each">
            <label className="acc-l">
              <input type="checkbox" checked={withoutDrawing} onChange={(e) => setWithoutDrawing(e.target.checked)} />
              <span><b>Release without drawing (waiver)</b>
                <span className="acc-why">{erpLabel} gets the STEP model and the inspection plan, flagged "drawing: not released". Or attach the shop's own PDF on the To decide list.</span>
              </span>
            </label>
            {withoutDrawing && (
              <div className="dc-waiver-box">
                <label className="dc-waiver-label">
                  <span>Waiver rationale (minimum {MIN_WAIVER_REASON} characters, saved to approval audit)</span>
                  <textarea rows={2} value={waiverReason} onChange={(e) => {
                    const next = e.target.value;
                    setWaiverReason(next);
                    if (refs.includes("drawing") && waiverReasonOk(next)) {
                      setOwn((o) => ({ ...o, drawing: next.trim() }));
                      setChecked((s) => new Set(s).add("drawing"));
                    }
                  }} placeholder="Explain why releasing without a passing drawing is acceptable…" />
                </label>
                <span className="faint num">{waiverReason.trim().length} / {MIN_WAIVER_REASON} chars</span>
              </div>
            )}
          </div>
        </section>
      )}
      {questions.length > 0 && (
        <div className="err-box">
          Answer the open question{questions.length > 1 ? "s" : ""} on the Part tab first. Questions cannot be accepted as drafted.
          <ul style={{ margin: "4px 0 0", paddingLeft: 18 }}>{questions.map((q) => <li key={q}>{q}</li>)}</ul>
        </div>
      )}
      {merges.length > 0 && (
        <div className="err-box">
          A re-draft changed {merges.length} value{merges.length > 1 ? "s" : ""} you edited. Keep yours or take the re-draft on each line first.
          <ul style={{ margin: "4px 0 0", paddingLeft: 18 }}>{[...new Set(merges.map((m) => m.ref))].map((r) => <li key={r}>{refLabel(draft, r)}</li>)}</ul>
        </div>
      )}
      {confirms.length > 0 && (
        <section className="acc">
          <div className="acc-h">Draft confirmations <span className="faint">each covers many lines: own check, own reason</span></div>
          {confirms.map((ref) => (
            <div key={ref} className={`acc-row each${checked.has(ref) && reasonOk(own[ref]) ? " done" : ""}`}>
              <label className="acc-l">
                <input type="checkbox" checked={checked.has(ref)} onChange={() => setChecked((s) => toggle(s, ref))} />
                <span><b>{refLabel(draft, ref)}</b>
                  <span className="acc-why">Decide: {confirmationDecision(refLabel(draft, ref))}</span>
                </span>
              </label>
              <ReasonField compact value={own[ref] ?? ""} placeholder="Reason for this confirmation"
                onChange={(v) => { setOwn((o) => ({ ...o, [ref]: v })); if (reasonOk(v)) setChecked((s) => new Set(s).add(ref)); }} />
            </div>
          ))}
        </section>
      )}
      {each.length > 0 && (
        <section className="acc">
          <div className="acc-h">Confirm each <span className="faint">critical lines and the drawing: own check, own reason</span></div>
          {each.map((ref) => (
            <div key={ref} className={`acc-row each${checked.has(ref) && reasonOk(own[ref]) ? " done" : ""}`}>
              <label className="acc-l">
                <input type="checkbox" checked={checked.has(ref)} onChange={() => setChecked((s) => toggle(s, ref))} />
                <span><b>{refLabel(draft, ref)}</b>
                  {ref === "drawing"
                    ? <span className="acc-why">Generated sheet not ready: {drawingProblems(draft).problems.join("; ")}</span>
                    : <>
                      {reasonsFor(draft, ref).length > 0 && <span className="acc-why">{reasonsFor(draft, ref).join("; ")}</span>}
                      <span className="acc-why">Decide: {lineDecision(reasonsFor(draft, ref))}</span>
                    </>}
                </span>
              </label>
              <ReasonField compact value={own[ref] ?? ""} placeholder="Reason for this line"
                onChange={(v) => { setOwn((o) => ({ ...o, [ref]: v })); if (reasonOk(v)) setChecked((s) => new Set(s).add(ref)); }} />
            </div>
          ))}
        </section>
      )}
      {bulk.length > 0 && (
        <section className="acc">
          <div className="acc-h">Accept as drafted <span className="faint">{bulk.length} line{bulk.length > 1 ? "s" : ""}, one shared reason</span></div>
          <ReasonField value={shared} onChange={setShared} onSubmit={() => void submit()} placeholder="Shared reason for these lines" />
          <ul className="acc-list">
            {bulk.map((ref) => (
              <li key={ref}>
                <div className="acc-li">
                  <span className="acc-name">{refLabel(draft, ref)}
                    {reasonsFor(draft, ref).length > 0 && <span className="acc-why">{reasonsFor(draft, ref).join("; ")}</span>}
                  </span>
                  <button className="btn small ghost" onClick={() => setOwnOpen((s) => toggle(s, ref))}>
                    {ownOpen.has(ref) ? "Use shared" : "Own reason"}
                  </button>
                </div>
                {ownOpen.has(ref) && (
                  <ReasonField compact value={own[ref] ?? ""} placeholder="Reason for this line"
                    onChange={(v) => setOwn((o) => ({ ...o, [ref]: v }))} />
                )}
              </li>
            ))}
          </ul>
        </section>
      )}
    </Dialog>
  );
}

const POLL_MS = 400;

/** What a release does, in order. The job API may report its own step labels. */
export const RELEASE_STEPS = ["Part", "Make method", "Operations", "Inspection plan", "Activate", "Read-back"];

/** VITE_CARBON_ITEM_URL, e.g. "https://carbon.example.com/x/part/{id}"; no link when unset. */
const CARBON_ITEM_URL = (import.meta.env.VITE_CARBON_ITEM_URL as string | undefined) ?? "";

export function ReleaseDialog(props: { draft: Draft; erpLabel?: string; onClose: () => void; onDone: (outcome?: "done" | "failed") => void }) {
  const { draft } = props;
  const erpLabel = props.erpLabel || "ERP";
  const [job, setJob] = useState<JobState | null>(null);
  const [started, setStarted] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [pollStuck, setPollStuck] = useState(false);
  const [retryPoll, setRetryPoll] = useState(0);
  const onDone = useRef(props.onDone);
  onDone.current = props.onDone;

  const start = async () => {
    setStarted(true);
    setErr(null);
    setPollStuck(false);
    try {
      const { job_id } = await (await api()).release(draft.id);
      setJob({ id: job_id, state: "queued", step: 0, total: 0, label: "Queued", steps: null, result: null, error: null });
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
      setStarted(false);
    }
  };

  // poll while running (bounded retries + exponential backoff)
  const jobId = job?.id;
  const running = job && (job.state === "queued" || job.state === "running");
  useEffect(() => {
    if (!jobId || !running) return;
    let stop = false;
    let t = 0;
    let errCount = 0;
    const tick = async () => {
      try {
        const j = await (await api()).getJob(jobId);
        if (stop) return;
        errCount = 0;
        setErr(null);
        setPollStuck(false);
        setJob(j);
        if (j.state === "done" || j.state === "failed") onDone.current(j.state);
        else t = window.setTimeout(tick, POLL_MS);
      } catch (e) {
        if (stop) return;
        errCount++;
        const msg = e instanceof Error ? e.message : String(e);
        if (errCount >= 5) {
          setErr(`Poll failed after ${errCount} attempts (${msg}) — retry manually`);
          setPollStuck(true);
          return;
        }
        setErr(msg);
        t = window.setTimeout(tick, Math.min(8000, POLL_MS * Math.pow(2, errCount)));
      }
    };
    t = window.setTimeout(tick, POLL_MS / 2);
    return () => { stop = true; clearTimeout(t); };
  }, [jobId, running, retryPoll]);

  const r = job?.result;
  const done = job?.state === "done" && (!r || r.ok);
  const failed = job?.state === "failed";
  // step labels: from the job when it reports them, else the fixed release order
  const totalSteps = job?.total ?? 0;
  const labels = job?.steps && totalSteps > 0 && job.steps.length === totalSteps ? job.steps : RELEASE_STEPS;
  const known = !!job?.steps && totalSteps > 0 && job.steps.length === totalSteps;
  const cur = known ? Math.max(0, Math.min(totalSteps - 1, job!.step - 1)) : -1;
  const link = done && r?.carbon_item_id && CARBON_ITEM_URL ? CARBON_ITEM_URL.replace("{id}", encodeURIComponent(r.carbon_item_id)) : null;

  const ops = draft.routing.operations, chars = draft.inspection.characteristics;
  const setupMin = ops.reduce((a, o) => a + o.setup_min, 0);
  // what each step writes, from the approved draft
  const detail = (label: string): string => ({
    "Part": `${draft.part.part_number} rev ${draft.part.revision}${draft.part.material ? ` · ${draft.part.material}` : ""}`,
    "Make method": `${ops.length} operations · ${setupMin.toFixed(0)} min setup`,
    "Operations": `${ops.length} operations, ${new Set(ops.map((o) => o.work_center_id)).size} work centers`,
    "Inspection plan": `${chars.length} characteristics, ${chars.filter((c) => c.critical).length} critical`,
    "Activate": "Part and make method set active",
    "Read-back": `${erpLabel} compared with the approved draft`,
  } as Record<string, string>)[label] ?? "";
  const pct = done ? 100 : known && totalSteps > 0 ? ((cur + 0.5) / totalSteps) * 100 : job ? 10 : 0;
  const hasDrawingFile = !!(draft.drawing.svg_path || draft.assets?.svg);
  const balloonsCount = draft.drawing.dimensions.filter((x) => x.balloon != null).length;
  const drawingFailed = drawingNotReady(draft);

  return (
    <Dialog
      title={done ? `Released to ${erpLabel}` : failed ? "Release failed" : started ? `Releasing to ${erpLabel}` : `Release to ${erpLabel}`}
      onClose={props.onClose}
      wide
      footer={!started
        ? <><button className="btn" onClick={props.onClose}>Cancel</button><button className="btn primary" onClick={start}>Release to {erpLabel}</button></>
        : <>
          {link && <a className="btn" href={link} target="_blank" rel="noreferrer">Open in {erpLabel}</a>}
          <button className={`btn${done ? " primary" : ""}`} onClick={props.onClose}>{done || failed ? "Close" : "Hide"}</button>
        </>}
    >
      {err && (
        <div className="err-box">
          {err}
          {pollStuck && (
            <button type="button" className="btn small" style={{ marginLeft: 8 }} onClick={() => { setPollStuck(false); setRetryPoll((n) => n + 1); }}>
              Retry poll
            </button>
          )}
        </div>
      )}
      {!started && (
        <>
          <p style={{ marginTop: 0 }} className="muted">
            Writes the approved draft to {erpLabel} in six steps, then reads it back and compares it with the draft.
            Approved by {draft.approved_by ?? "—"}.
          </p>
          <div className="rel-tiles">
            <div><span className="k">Part</span><b className="num">{draft.part.part_number}</b><span className="faint">rev {draft.part.revision}</span></div>
            <div><span className="k">Operations</span><b className="num">{ops.length}</b><span className="faint">{setupMin.toFixed(0)} min setup</span></div>
            <div><span className="k">Characteristics</span><b className="num">{chars.length}</b><span className="faint">{chars.filter((c) => c.critical).length} critical</span></div>
            {draft.release_without_drawing
              ? <div><span className="k">Drawing</span><b>Withheld</b><span className="faint">approved without drawing: STEP and inspection plan only</span></div>
              : draft.part.drawing_pdf
                ? <div><span className="k">Drawing</span><b>Shop PDF</b><span className="faint">{draft.part.drawing_pdf.split(/[\\/]/).pop()}</span></div>
                : !hasDrawingFile
                  ? <div><span className="k">Drawing</span><b>None</b><span className="faint">no drawing generated</span></div>
                  : drawingFailed
                    ? <div><span className="k">Drawing</span><b>Not ready</b><span className="faint">drawing checks failed or pending</span></div>
                    : <div><span className="k">Drawing</span><b className="num">{draft.drawing.sheet}</b><span className="faint">{balloonsCount > 0 ? `${balloonsCount} balloons` : "unballooned"}</span></div>}
          </div>
        </>
      )}
      {job && (
        <div className={`release${done ? " done" : ""}${failed ? " failed" : ""}`}>
          <div className="rel-head">
            <span>{done ? "Complete" : failed ? "Stopped" : known ? `Writing: ${labels[cur]}` : job.state === "queued" ? "Queued" : `Writing to ${erpLabel}`}</span>
            {known && <span className="num faint">step {Math.min(job.step, job.total)} of {job.total}</span>}
          </div>
          <div className="bar"><div style={{ width: `${pct}%` }} /></div>
          <ol className="steps">
            {labels.map((label, i) => {
              const st = done ? "done"
                : failed ? (known && i < cur ? "done" : known && i === cur ? "fail" : "")
                  : known ? (i < cur ? "done" : i === cur ? "cur" : "") : "";
              return (
                <li key={label} className={st} style={{ ["--i" as string]: i }}>
                  <span className="mark">
                    {st === "done" ? <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M2 5.3l2 2L8 3" stroke="currentColor" strokeWidth="1.8" fill="none" strokeLinecap="round" strokeLinejoin="round" /></svg>
                      : st === "fail" ? "!" : st === "cur" ? null : <span className="num">{i + 1}</span>}
                  </span>
                  <span className="st-body">
                    <span className="st-l">{label}</span>
                    <span className="st-d">{detail(label)}</span>
                  </span>
                </li>
              );
            })}
          </ol>
        </div>
      )}
      {failed && <div className="err-box" style={{ marginTop: 10 }}>{job?.error ?? r?.error ?? "Release failed"}</div>}
      {done && (
        <div className="released-head">
          <svg width="22" height="22" viewBox="0 0 22 22" aria-hidden="true"><circle cx="11" cy="11" r="10" className="c" /><path d="M6.5 11.3l3 3 6-6.3" className="t" /></svg>
          Released to {erpLabel}
          {r && <span className="faint num" style={{ fontWeight: 400, marginLeft: "auto" }}>{r.calls} API calls</span>}
        </div>
      )}
      {r && (
        <dl className="ids">
          <IdRow k="Part" v={r.carbon_item_id} i={0} />
          <IdRow k="Make method" v={r.carbon_make_method_id} i={1} />
          <IdRow k="Operations" v={(r.carbon_operation_ids ?? []).length ? (r.carbon_operation_ids ?? []).join(", ") : null} i={2} />
          <IdRow k="Inspection plan" v={r.carbon_inspection_plan_id} i={3} />
          <div className="idrow" style={{ ["--i" as string]: 4 }}>
            <dt>Read-back</dt>
            <dd className={!Array.isArray(r.readback_diff) ? "bad" : r.readback_diff.length ? "bad" : "good"}>
              {!Array.isArray(r.readback_diff)
                ? "Unknown (not returned)"
                : r.readback_diff.length === 0
                  ? "Matches the approved draft, 0 differences"
                  : <ul className="reasons" style={{ color: "var(--err)" }}>{r.readback_diff.map((x, i) => <li key={i}>{x}</li>)}</ul>}
            </dd>
          </div>
        </dl>
      )}
    </Dialog>
  );
}

function IdRow(props: { k: string; v: string | null | undefined; i: number }) {
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<number | null>(null);
  useEffect(() => () => { if (timerRef.current != null) window.clearTimeout(timerRef.current); }, []);
  return (
    <div className="idrow" style={{ ["--i" as string]: props.i }}>
      <dt>{props.k}</dt>
      <dd className="num">{props.v ?? "—"}</dd>
      {props.v && (
        <button className="btn small ghost copy" title="Copy" onClick={() => {
          void navigator.clipboard?.writeText(props.v!).then(() => {
            setCopied(true);
            if (timerRef.current != null) window.clearTimeout(timerRef.current);
            timerRef.current = window.setTimeout(() => setCopied(false), 1200);
          }, () => undefined);
        }}>{copied ? "Copied" : "Copy"}</button>
      )}
    </div>
  );
}
