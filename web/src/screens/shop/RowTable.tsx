import { Fragment, useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { parseNum } from "../../format";
import type { Problem } from "../../shopTypes";

/** One column of an editable shop table. `field` names the row field a server
 * problem points at (dotted for nested: physics.spindle_kw). */
export interface Col<T> {
  key: string;
  label: string;
  unit?: string;
  width?: number;
  right?: boolean;
  field?: string;
  kind: "text" | "num" | "select" | "list" | "readonly";
  get: (r: T) => string | number | null | undefined;
  set?: (r: T, v: string | number | null) => T;
  options?: (r: T) => { value: string; label: string }[];
  render?: (r: T) => ReactNode;
  placeholder?: string;
  /** an empty number is stored as null (optional fields) */
  optional?: boolean;
  datalist?: string[];
}

export const pkey = (row: string | null, field: string | null) => `${row ?? ""}|${field ?? ""}`;

function Editor<T>(props: { col: Col<T>; row: T; onDone: (v: string | number | null | undefined) => void }) {
  const { col, row } = props;
  const init = col.get(row);
  const [v, setV] = useState(col.kind === "list" ? String(init ?? "") : init == null ? "" : String(init));
  const [bad, setBad] = useState(false);
  const ref = useRef<HTMLInputElement & HTMLSelectElement>(null);
  useEffect(() => { ref.current?.focus(); if (ref.current && "select" in ref.current && col.kind !== "select") ref.current.select(); }, [col.kind]);
  const commit = () => {
    if (col.kind === "num") {
      if (v.trim() === "" && col.optional) return props.onDone(null);
      const n = parseNum(v);
      if (n == null) { setBad(true); return; }
      return props.onDone(n);
    }
    props.onDone(v);
  };
  const keys = (e: KeyboardEvent) => {
    e.stopPropagation();
    if (e.key === "Enter") { e.preventDefault(); commit(); }
    if (e.key === "Escape") { e.preventDefault(); props.onDone(undefined); }
  };
  if (col.kind === "select") {
    return (
      <select ref={ref} className="cell" value={v} onChange={(e) => { setV(e.target.value); props.onDone(e.target.value); }}
        onBlur={() => props.onDone(undefined)} onKeyDown={keys}>
        {(col.options?.(row) ?? []).map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
    );
  }
  const listId = col.datalist ? `dl-${col.key}` : undefined;
  return (
    <>
      <input ref={ref} className={`cell${col.kind === "num" ? " num" : ""}${bad ? " bad" : ""}`} value={v}
        placeholder={col.placeholder} list={listId} inputMode={col.kind === "num" ? "decimal" : undefined}
        aria-invalid={bad || undefined} title={bad ? "Enter a number" : undefined}
        onChange={(e) => { setV(e.target.value); setBad(false); }} onBlur={commit} onKeyDown={keys} />
      {listId && <datalist id={listId}>{col.datalist!.map((x) => <option key={x} value={x} />)}</datalist>}
    </>
  );
}

/** Table with click-to-edit cells, changed-cell marks, problems on their cells, and
 * an expandable detail row. Rows are edited by index; `rowId` names them for problems. */
export function RowTable<T>(props: {
  rows: T[];
  orig: T[];
  cols: Col<T>[];
  rowId: (r: T) => string;
  origId?: (r: T) => string;
  onChange: (i: number, r: T) => void;
  onRemove?: (i: number) => void;
  problems: Map<string, Problem[]>;
  detail?: (r: T, set: (r: T) => void) => ReactNode;
  focus?: { row: string; field?: string | null } | null;
  readOnly?: boolean;
  empty?: string;
}) {
  const { rows, cols } = props;
  const [edit, setEdit] = useState<{ i: number; key: string } | null>(null);
  const [open, setOpen] = useState<Set<number>>(new Set());
  const body = useRef<HTMLTableSectionElement>(null);
  const origById = new Map(props.orig.map((r) => [(props.origId ?? props.rowId)(r), r]));

  useEffect(() => {
    if (!props.focus) return;
    const i = rows.findIndex((r) => props.rowId(r) === props.focus!.row);
    if (i < 0) return;
    if (props.detail) setOpen((s) => new Set(s).add(i));
    const t = window.setTimeout(() => {
      body.current?.querySelector(`tr[data-i="${i}"]`)?.scrollIntoView({ block: "center", behavior: "smooth" });
    }, 60);
    return () => window.clearTimeout(t);
    // the focus target changes only on navigation
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.focus?.row, props.focus?.field, rows.length]);

  const toggle = (i: number) => setOpen((s) => { const n = new Set(s); if (n.has(i)) n.delete(i); else n.add(i); return n; });
  const span = cols.length + (props.detail ? 1 : 0) + (props.onRemove ? 1 : 0);

  return (
    <div className="shop-table">
      <table className="grid">
        <colgroup>
          {props.detail && <col style={{ width: 30 }} />}
          {cols.map((c) => <col key={c.key} style={c.width ? { width: c.width } : undefined} />)}
          {props.onRemove && <col style={{ width: 36 }} />}
        </colgroup>
        <thead>
          <tr>
            {props.detail && <th aria-label="Details" />}
            {cols.map((c) => (
              <th key={c.key} className={c.right ? "r" : undefined} title={c.label}>
                {c.label}{c.unit && <span className="unit">{c.unit}</span>}
              </th>
            ))}
            {props.onRemove && <th aria-label="Remove" />}
          </tr>
        </thead>
        <tbody ref={body}>
          {rows.length === 0 && <tr><td colSpan={span} className="faint" style={{ textAlign: "center" }}>{props.empty ?? "No rows."}</td></tr>}
          {rows.map((r, i) => {
            const id = props.rowId(r);
            const o = origById.get(id);
            const isNew = !o;
            const rowProbs = props.problems.get(pkey(id, null)) ?? [];
            const focused = props.focus?.row === id;
            const anyProb = [...props.problems.keys()].some((k) => k.startsWith(`${id}|`));
            return (
              <Fragment key={i}>
                <tr data-i={i} className={`${focused ? "selected " : ""}${anyProb ? "flagged " : ""}${isNew ? "new-row" : ""}`}>
                  {props.detail && (
                    <td>
                      <button className={`exp${open.has(i) ? " open" : ""}`} aria-label={open.has(i) ? "Hide details" : "Show details"}
                        aria-expanded={open.has(i)} onClick={() => toggle(i)}>
                        <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M3.5 2l3 3-3 3" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" /></svg>
                      </button>
                    </td>
                  )}
                  {cols.map((c) => {
                    const probs = props.problems.get(pkey(id, c.field ?? c.key)) ?? [];
                    const changed = !isNew && o != null && JSON.stringify(c.get(o)) !== JSON.stringify(c.get(r));
                    const editing = edit?.i === i && edit.key === c.key;
                    const editable = !props.readOnly && c.kind !== "readonly" && !!c.set;
                    const cls = [c.right ? "r" : "", editable ? "editable" : "", changed ? "changed" : "", probs.length ? "bad" : "",
                      c.kind === "num" ? "num" : ""].filter(Boolean).join(" ");
                    return (
                      <td key={c.key} className={cls} title={probs.map((p) => p.message).join("\n") || undefined}
                        onClick={() => { if (editable && !editing) setEdit({ i, key: c.key }); }}>
                        {editing ? (
                          <Editor col={c} row={r} onDone={(v) => {
                            setEdit(null);
                            if (v !== undefined && c.set) props.onChange(i, c.set(r, v));
                          }} />
                        ) : c.render ? c.render(r) : (() => {
                          const v = c.get(r);
                          return v == null || v === "" ? <span className="faint">{c.placeholder ?? "—"}</span> : String(v);
                        })()}
                      </td>
                    );
                  })}
                  {props.onRemove && (
                    <td>
                      <button className="btn small icon ghost" aria-label={`Remove ${id || "row"}`} title="Remove row"
                        onClick={() => props.onRemove!(i)}>
                        <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M3 3l6 6M9 3l-6 6" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" /></svg>
                      </button>
                    </td>
                  )}
                </tr>
                {rowProbs.length > 0 && (
                  <tr className="prob-row"><td colSpan={span}>{rowProbs.map((p, k) => <div key={k}>{p.message}</div>)}</td></tr>
                )}
                {props.detail && open.has(i) && (
                  <tr className="detail"><td colSpan={span}>{props.detail(r, (nr) => props.onChange(i, nr))}</td></tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** A labelled field in a detail panel, with its problems. */
export function Field(props: { label: string; unit?: string; probs?: Problem[]; children: ReactNode; wide?: boolean; hint?: string }) {
  const bad = (props.probs ?? []).length > 0;
  return (
    <label className={`sf${bad ? " bad" : ""}${props.wide ? " wide" : ""}`}>
      <span className="sf-l">{props.label}{props.unit && <span className="unit"> {props.unit}</span>}</span>
      {props.children}
      {bad ? <span className="sf-err">{props.probs!.map((p) => p.message).join("; ")}</span>
        : props.hint ? <span className="sf-hint">{props.hint}</span> : null}
    </label>
  );
}

/** A number input that commits on blur / Enter; empty = null when optional. */
export function NumInput(props: { value: number | null | undefined; onChange: (v: number | null) => void; optional?: boolean; placeholder?: string; width?: number }) {
  const [v, setV] = useState(props.value == null ? "" : String(props.value));
  const [bad, setBad] = useState(false);
  useEffect(() => { setV(props.value == null ? "" : String(props.value)); }, [props.value]);
  const commit = () => {
    if (v.trim() === "") { if (props.optional) { props.onChange(null); return; } setBad(true); return; }
    const n = parseNum(v);
    if (n == null) { setBad(true); return; }
    if (n !== props.value) props.onChange(n);
  };
  return (
    <input className={`sf-in num${bad ? " bad" : ""}`} value={v} inputMode="decimal" placeholder={props.placeholder}
      style={props.width ? { width: props.width } : undefined} aria-invalid={bad || undefined}
      onChange={(e) => { setV(e.target.value); setBad(false); }} onBlur={commit}
      onKeyDown={(e) => { e.stopPropagation(); if (e.key === "Enter") commit(); }} />
  );
}

/** A text input that commits on blur / Enter. */
export function TextInput(props: { value: string | null | undefined; onChange: (v: string) => void; placeholder?: string; width?: number }) {
  const [v, setV] = useState(props.value ?? "");
  useEffect(() => { setV(props.value ?? ""); }, [props.value]);
  return (
    <input className="sf-in" value={v} placeholder={props.placeholder} style={props.width ? { width: props.width } : undefined}
      onChange={(e) => setV(e.target.value)} onBlur={() => { if (v !== (props.value ?? "")) props.onChange(v); }}
      onKeyDown={(e) => { e.stopPropagation(); if (e.key === "Enter") (e.target as HTMLInputElement).blur(); }} />
  );
}

export const splitList = (s: string) => s.split(/[,;]/).map((x) => x.trim()).filter(Boolean);
