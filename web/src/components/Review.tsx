import { useMemo, useState } from "react";
import type { Draft, Merge } from "../types";
import { MIN_REASON, QUICK_REASONS, needsConfirm, reasonOk, recentReason, refLabel, rememberReason } from "../flags";
import { Dialog } from "./Dialog";

/** Reasons offered as one-click chips: the last one typed first, then the stock ones. */
export function reasonChoices(): string[] {
  const r = recentReason();
  return r ? [r, ...QUICK_REASONS.filter((q) => q !== r)].slice(0, 4) : QUICK_REASONS;
}

/** A reason input with one-click chips. Enter submits when the reason is long enough. */
export function ReasonField(props: {
  value: string;
  onChange: (v: string) => void;
  onSubmit?: () => void;
  placeholder?: string;
  autoFocus?: boolean;
  compact?: boolean;
}) {
  const ok = reasonOk(props.value);
  const choices = useMemo(() => reasonChoices(), [props.value]);
  return (
    <div className={`reason${props.compact ? " compact" : ""}`}>
      <input
        className={`reason-in${props.value && !ok ? " short" : ""}`}
        value={props.value}
        autoFocus={props.autoFocus}
        placeholder={props.placeholder ?? "Reason: what you checked"}
        onChange={(e) => props.onChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && ok && props.onSubmit) { e.preventDefault(); e.stopPropagation(); props.onSubmit(); }
          else if (e.key === "Escape") { e.stopPropagation(); (e.target as HTMLInputElement).blur(); }
        }}
      />
      <span className="reason-chips">
        {choices.map((r) => (
          <button key={r} type="button" className={`rchip${props.value === r ? " on" : ""}`} tabIndex={-1}
            onClick={() => props.onChange(r)}>{r}</button>
        ))}
      </span>
    </div>
  );
}

/** Confirm one flagged line as drafted: a reason is required, Enter confirms. */
export function ConfirmLineDialog(props: {
  draft: Draft;
  refKey: string;
  onClose: () => void;
  onConfirm: (reason: string) => Promise<void>;
}) {
  const { draft, refKey } = props;
  const [reason, setReason] = useState(recentReason());
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const critical = needsConfirm(draft, refKey);
  const go = async () => {
    const clean = reason.trim();
    if (!reasonOk(clean) || busy) return;
    setBusy(true);
    setErr(null);
    rememberReason(clean);
    try {
      await props.onConfirm(clean);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog title="Confirm line as drafted" onClose={props.onClose} footer={<>
      <button type="button" className="btn" onClick={props.onClose}>Cancel</button>
      <button type="button" className="btn primary" disabled={!reasonOk(reason) || busy} onClick={() => void go()}>
        {busy ? "Saving…" : <>Confirm <kbd>Enter</kbd></>}
      </button>
    </>}>
      <p style={{ marginTop: 0 }}><b>{refLabel(draft, refKey)}</b></p>
      {critical && <div className="warn-box">Critical line: check it against the print before you confirm it.</div>}
      {err && <div className="err-box" role="alert">{err}</div>}
      <ReasonField value={reason} onChange={setReason} onSubmit={() => void go()} autoFocus />
      <p className="faint" style={{ margin: "8px 0 0", fontSize: 12 }}>
        Recorded in the history with your name and the time. At least {MIN_REASON} characters.
      </p>
    </Dialog>
  );
}

function val(v: unknown): string {
  if (v == null) return "—";
  if (typeof v === "number") return Number.isFinite(v) ? String(v) : "—";
  if (typeof v === "object") {
    const o = v as Record<string, unknown>;
    if ("kind" in o) return [o.kind, o.n ?? o.aql].filter((x) => x != null).join(" ");
    return JSON.stringify(v);
  }
  return String(v);
}

const FIELD_LABEL: Record<string, string> = {
  setup_min: "Setup min", run_min_per_part: "Run min/part", machine_min_per_part: "Machine min/part",
  work_center_id: "Work center", description: "Description", nominal: "Nominal", plus: "Plus", minus: "Minus",
  gauge: "Gauge", sampling: "Sampling", operation_seq: "Op", critical: "Critical",
};

/** Values a re-draft changed after the engineer edited them; keep one per field. */
export function MergePanel(props: {
  merges: Merge[];
  locked: boolean;
  onResolve: (patch: Record<string, unknown>) => void;
}) {
  const { merges } = props;
  if (!merges.length) return null;
  const keepAllPatch = Object.fromEntries(merges.map((m) => [m.field, m.engineer]));
  return (
    <div className="grow mergebox" onClick={(e) => e.stopPropagation()}>
      <div className="dh">Re-draft changed {merges.length === 1 ? "a value you edited" : `${merges.length} values you edited`}</div>
      <table className="merge">
        <thead><tr><th>Field</th><th>Drafted</th><th>Yours</th><th>Re-draft</th><th /></tr></thead>
        <tbody>
          {merges.map((m, i) => (
            <tr key={`${m.id ?? m.field}:${i}`}>
              <td>{FIELD_LABEL[m.field] ?? m.field}</td>
              <td className="num faint">{val(m.before)}</td>
              <td className="num"><b>{val(m.engineer)}</b></td>
              <td className="num diff-new">{val(m.redrafted)}</td>
              <td className="acts">
                {!props.locked && <>
                  <button type="button" className="btn small" onClick={() => props.onResolve({ [m.field]: m.engineer })}>Keep yours</button>
                  <button type="button" className="btn small ghost" onClick={() => props.onResolve({ [m.field]: m.redrafted })}>Take re-draft</button>
                </>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {merges.length > 1 && !props.locked && (
        <div style={{ marginTop: 6 }}>
          <button type="button" className="btn small" onClick={() => props.onResolve(keepAllPatch)}>Keep all yours <kbd>a</kbd></button>
        </div>
      )}
    </div>
  );
}
