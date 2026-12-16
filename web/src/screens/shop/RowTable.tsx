import { Fragment, useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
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

export type ProblemMap = Map<string, Map<string, Problem[]>>;

function cellEqual(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true;
  if (a == null || b == null || typeof a !== typeof b) return false;
  if (typeof a !== "object") return false;
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
    for (let i = 0; i < a.length; i++) if (!cellEqual(a[i], b[i])) return false;
    return true;
  }
  const oa = a as Record<string, unknown>;
  const ob = b as Record<string, unknown>;
  const ka = Object.keys(oa);
  const kb = Object.keys(ob);
  if (ka.length !== kb.length) return false;
  for (const k of ka) {
    if (!Object.prototype.hasOwnProperty.call(ob, k) || !cellEqual(oa[k], ob[k])) return false;
  }
  return true;
}

function rowIdentities<T>(rows: T[], rowId: (r: T) => string): string[] {
  const counts = new Map<string, number>();
  return rows.map((r) => {
    const id = rowId(r);
    const n = counts.get(id) ?? 0;
    counts.set(id, n + 1);
    return id && n === 0 ? `id:${id}` : `id:${id}#${n}`;
  });
}

function Editor<T>(props: { col: Col<T>; row: T; onDone: (v: string | number | null | undefined) => void }) {
  const { col, row } = props;
  const init = col.get(row);
  const [v, setV] = useState(col.kind === "list" ? String(init ?? "") : init == null ? "" : String(init));
  const [bad, setBad] = useState(false);
  const ref = useRef<HTMLInputElement & HTMLSelectElement>(null);
  useEffect(() => { ref.current?.focus(); if (ref.current && "select" in ref.current && col.kind !== "select") ref.current.select(); }, [col.kind]);
  const commit = () => {
    if (col.kind === "num") {
      if (v.trim() === "") {
        if (col.optional) return props.onDone(null);
        setBad(true);
        return;
      }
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
        aria-invalid={bad || undefined} title={bad ? "Enter a valid number" : undefined}
        onChange={(e) => { setV(e.target.value); setBad(false); }}
        onBlur={() => {
          if (col.kind === "num" && (v.trim() === "" ? !col.optional : parseNum(v) == null)) {
            props.onDone(undefined);
            return;
          }
          commit();
        }}
        onKeyDown={keys} />
      {listId && <datalist id={listId}>{col.datalist!.map((x) => <option key={x} value={x} />)}</datalist>}
    </>
  );
}

/** Table with click-to-edit cells, changed-cell marks, problems on their cells, and
 * an expandable detail row. Edits, expansions and keys follow row identity, never index. */
export function RowTable<T>(props: {
  rows: T[];
  orig: T[];
  cols: Col<T>[];
  rowId: (r: T) => string;
  origId?: (r: T) => string;
  onChange: (prev: T, next: T) => void;
  onRemove?: (row: T) => void;
  problems: ProblemMap;
  detail?: (r: T, set: (r: T) => void) => ReactNode;
  focus?: { row: string; field?: string | null } | null;
  readOnly?: boolean;
  empty?: string;
}) {
  const { rows, cols } = props;
  const [edit, setEdit] = useState<{ rowKey: string; key: string } | null>(null);
  const [open, setOpen] = useState<Set<string>>(new Set());
  const body = useRef<HTMLTableSectionElement>(null);
  const origById = useMemo(
    () => new Map(props.orig.map((r) => [(props.origId ?? props.rowId)(r), r])),
    [props.orig, props.origId, props.rowId],
  );
  const rowKeys = useMemo(() => rowIdentities(rows, props.rowId), [rows, props.rowId]);
  const colFields = useMemo(() => new Set(cols.map((c) => c.field ?? c.key)), [cols]);

  useEffect(() => {
    if (!props.focus) return;
    const i = rows.findIndex((r) => props.rowId(r) === props.focus!.row);
    if (i < 0) return;
    const rk = rowKeys[i];
    if (props.detail && rk) setOpen((s) => new Set(s).add(rk));
    const t = window.setTimeout(() => {
      const trs = body.current?.querySelectorAll("tr[data-rk]");
      if (trs) {
        for (const el of trs) {
          if (el.getAttribute("data-rk") === rk) { el.scrollIntoView({ block: "center", behavior: "smooth" }); break; }
        }
      }
    }, 60);
    return () => window.clearTimeout(t);
    // the focus target changes only on navigation
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.focus?.row, props.focus?.field, rows.length]);

  const toggle = (rk: string) => setOpen((s) => { const n = new Set(s); if (n.has(rk)) n.delete(rk); else n.add(rk); return n; });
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
            const rk = rowKeys[i];
            const o = origById.get(id);
            const isNew = !o;
            const byRow = props.problems.get(id);
            const isOpen = open.has(rk);
            const rowProbs: Problem[] = [...(byRow?.get("") ?? [])];
            if (byRow) {
              for (const [f, ps] of byRow.entries()) {
                if (f !== "" && !colFields.has(f) && !(props.detail && isOpen)) rowProbs.push(...ps);
              }
            }
            const focused = props.focus?.row === id;
            const anyProb = (byRow?.size ?? 0) > 0;
            return (
              <Fragment key={rk}>
                <tr data-rk={rk} className={`${focused ? "selected " : ""}${anyProb ? "flagged " : ""}${isNew ? "new-row" : ""}`}>
                  {props.detail && (
                    <td>
                      <button type="button" className={`exp${isOpen ? " open" : ""}`} aria-label={isOpen ? "Hide details" : "Show details"}
                        aria-expanded={isOpen} onClick={() => toggle(rk)}>
                        <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M3.5 2l3 3-3 3" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" /></svg>
                      </button>
                    </td>
                  )}
                  {cols.map((c) => {
                    const probs = byRow ? (c.field !== undefined ? (byRow.get(c.field) ?? []) : (byRow.get(c.key) ?? [])) : [];
                    const changed = !isNew && o != null && !cellEqual(c.get(o), c.get(r));
                    const editing = edit?.rowKey === rk && edit.key === c.key;
                    const editable = !props.readOnly && c.kind !== "readonly" && !!c.set;
                    const cls = [c.right ? "r" : "", editable ? "editable" : "", changed ? "changed" : "", probs.length ? "bad" : "",
                      c.kind === "num" ? "num" : ""].filter(Boolean).join(" ");
                    return (
                      <td key={c.key} className={cls} title={probs.map((p) => p.message).join("\n") || undefined}
                        onClick={() => { if (editable && !editing) setEdit({ rowKey: rk, key: c.key }); }}>
                        {editing ? (
                          <Editor col={c} row={r} onDone={(v) => {
                            setEdit(null);
                            if (v !== undefined && c.set) {
                              const next = c.set(r, v);
                              const nextId = props.rowId(next);
                              if (nextId && nextId !== id && open.has(rk)) {
                                setOpen((s) => { const n = new Set(s); n.delete(rk); n.add(`id:${nextId}`); return n; });
                              }
                              props.onChange(r, next);
                            }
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
                      <button type="button" className="btn small icon ghost" aria-label={`Remove ${id || "row"}`} title="Remove row"
                        onClick={() => props.onRemove!(r)}>
                        <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M3 3l6 6M9 3l-6 6" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" /></svg>
                      </button>
                    </td>
                  )}
                </tr>
                {rowProbs.length > 0 && (
                  <tr className="prob-row"><td colSpan={span}>{rowProbs.map((p, k) => <div key={k}>{p.message}</div>)}</td></tr>
                )}
                {props.detail && isOpen && (
                  <tr className="detail"><td colSpan={span}>{props.detail(r, (nr) => props.onChange(r, nr))}</td></tr>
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

/** A number input that commits on blur / Enter; empty = null when optional. Restores persisted value on invalid blur. */
export function NumInput(props: { value: number | null | undefined; onChange: (v: number | null) => void; optional?: boolean; placeholder?: string; width?: number }) {
  const formatted = props.value == null ? "" : String(props.value);
  const [v, setV] = useState(formatted);
  const [bad, setBad] = useState(false);
  const focusedRef = useRef(false);
  const dirtyRef = useRef(false);

  useEffect(() => {
    if (!focusedRef.current && !dirtyRef.current) {
      setV(props.value == null ? "" : String(props.value));
      setBad(false);
    }
  }, [props.value]);

  const commit = (restoreOnInvalid = false) => {
    if (v.trim() === "") {
      if (props.optional) {
        dirtyRef.current = false;
        setBad(false);
        if (props.value !== null) props.onChange(null);
        return;
      }
      if (restoreOnInvalid) {
        dirtyRef.current = false;
        setV(props.value == null ? "" : String(props.value));
        setBad(false);
      } else {
        setBad(true);
      }
      return;
    }
    const n = parseNum(v);
    if (n == null) {
      if (restoreOnInvalid) {
        dirtyRef.current = false;
        setV(props.value == null ? "" : String(props.value));
        setBad(false);
      } else {
        setBad(true);
      }
      return;
    }
    dirtyRef.current = false;
    setBad(false);
    if (n !== props.value) props.onChange(n);
  };

  return (
    <input className={`sf-in num${bad ? " bad" : ""}`} value={v} inputMode="decimal" placeholder={props.placeholder}
      style={props.width ? { width: props.width } : undefined} aria-invalid={bad || undefined}
      onFocus={() => { focusedRef.current = true; }}
      onChange={(e) => { dirtyRef.current = true; setV(e.target.value); setBad(false); }}
      onBlur={() => { focusedRef.current = false; commit(true); }}
      onKeyDown={(e) => {
        e.stopPropagation();
        if (e.key === "Enter") commit(false);
        if (e.key === "Escape") {
          dirtyRef.current = false;
          setV(props.value == null ? "" : String(props.value));
          setBad(false);
          (e.currentTarget as HTMLInputElement).blur();
        }
      }} />
  );
}

/** A text input that commits on blur / Enter while preserving in-flight edits against background syncs. */
export function TextInput(props: { value: string | null | undefined; onChange: (v: string) => void; placeholder?: string; width?: number }) {
  const [v, setV] = useState(props.value ?? "");
  const focusedRef = useRef(false);
  const dirtyRef = useRef(false);

  useEffect(() => {
    if (!focusedRef.current && !dirtyRef.current) setV(props.value ?? "");
  }, [props.value]);

  const commit = () => {
    dirtyRef.current = false;
    if (v !== (props.value ?? "")) props.onChange(v);
  };

  return (
    <input className="sf-in" value={v} placeholder={props.placeholder} style={props.width ? { width: props.width } : undefined}
      onFocus={() => { focusedRef.current = true; }}
      onChange={(e) => { dirtyRef.current = true; setV(e.target.value); }}
      onBlur={() => { focusedRef.current = false; commit(); }}
      onKeyDown={(e) => {
        e.stopPropagation();
        if (e.key === "Enter") { commit(); (e.currentTarget as HTMLInputElement).blur(); }
        if (e.key === "Escape") {
          dirtyRef.current = false;
          setV(props.value ?? "");
          (e.currentTarget as HTMLInputElement).blur();
        }
      }} />
  );
}

export const splitList = (s: string) => s.split(/[,;]/).map((x) => x.trim()).filter(Boolean);
