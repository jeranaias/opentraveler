import { Fragment, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { flexRender, getCoreRowModel, useReactTable, type ColumnDef } from "@tanstack/react-table";
import type { SamplingRule } from "../types";
import { parseNum } from "../format";

export type Editor =
  | { type: "text" }
  | { type: "number"; min?: number }
  | { type: "select"; options: { value: string; label: string }[]; numeric?: boolean }
  | { type: "sampling" };

export interface ColSpec<T> {
  id: string;
  header: string;
  align?: "r";
  width?: number;
  /** Raw value; used as the editor's initial value. */
  get: (row: T) => unknown;
  render: (row: T) => ReactNode;
  edit?: Editor;
  title?: string;
  /** unit shown after the header in lighter text */
  unit?: string;
  /** more fields edited inside this cell, above its own editor */
  alsoEdit?: ColSpec<T>[];
}

type Values = Record<string, unknown>;

function toInput(v: unknown): string {
  if (v == null) return "";
  return String(v);
}

function SamplingEditor(props: { value: SamplingRule; onChange: (v: SamplingRule) => void; onKey: (e: React.KeyboardEvent) => void; autoFocus?: boolean; disabled?: boolean }) {
  const v = props.value;
  return (
    <span style={{ display: "flex", gap: 4 }}>
      <select className="cell" value={v.kind} autoFocus={props.autoFocus} disabled={props.disabled} onKeyDown={props.onKey}
        onChange={(e) => {
          const kind = e.target.value as SamplingRule["kind"];
          props.onChange({ kind, n: kind === "every_n" ? v.n ?? 5 : null, aql: kind === "aql" ? v.aql ?? 1.0 : null });
        }}>
        <option value="all">100%</option>
        <option value="first_last">First + last</option>
        <option value="every_n">1 in n</option>
        <option value="aql">AQL</option>
      </select>
      {(v.kind === "every_n" || v.kind === "aql") && (
        <input className="cell num" style={{ width: 52 }} disabled={props.disabled} onKeyDown={props.onKey}
          value={toInput(v.kind === "every_n" ? v.n : v.aql)}
          onChange={(e) => {
            const n = parseNum(e.target.value);
            props.onChange(v.kind === "every_n" ? { ...v, n: n == null ? null : Math.round(n) } : { ...v, aql: n });
          }} />
      )}
    </span>
  );
}

/**
 * Dense review table. Row editing: Enter or double-click opens every editable
 * cell of the row; Enter saves, Esc cancels. Only changed fields are sent.
 */
export function ReviewTable<T>(props: {
  rows: T[];
  rowKey: (row: T) => string;
  columns: ColSpec<T>[];
  selectedKey: string | null;
  onSelect: (key: string) => void;
  editingKey: string | null;
  onEditingChange: (key: string | null) => void;
  onCommit: (row: T, patch: Values) => Promise<void> | void;
  flagged: (row: T) => boolean;
  detail: (row: T) => ReactNode | null;
  expanded: Set<string>;
  empty?: string;
  hoveredKey?: string | null;
  onHover?: (key: string | null) => void;
}) {
  const { columns, editingKey } = props;
  const [edit, setEdit] = useState<{ key: string | null; vals: Values }>({ key: null, vals: {} });
  const [focusCol, setFocusCol] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveErr, setSaveErr] = useState<string | null>(null);
  const savingRef = useRef(false);
  const bodyRef = useRef<HTMLTableSectionElement>(null);

  const colMap = useMemo(() => new Map(columns.map((c) => [c.id, c])), [columns]);
  const editCols = useMemo(() => columns.flatMap((c) => [...(c.alsoEdit ?? []), c]), [columns]);
  const editingRow = useMemo(
    () => (editingKey ? props.rows.find((r) => props.rowKey(r) === editingKey) ?? null : null),
    [editingKey, props.rows, props.rowKey],
  );

  // editor values are seeded from the row the first time it renders in edit mode
  const seed = (): Values => {
    const v: Values = {};
    if (editingRow) for (const c of editCols) if (c.edit) v[c.id] = c.get(editingRow);
    return v;
  };
  const vals = edit.key === editingKey ? edit.vals : seed();
  const setVal = (id: string, v: unknown) => {
    setSaveErr(null);
    setEdit({ key: editingKey, vals: { ...vals, [id]: v } });
  };
  useEffect(() => {
    if (!editingKey) {
      setFocusCol(null);
      setEdit({ key: null, vals: {} });
      setSaveErr(null);
    }
  }, [editingKey]);

  // keep the selected row in view
  useEffect(() => {
    if (!props.selectedKey) return;
    const tr = bodyRef.current?.querySelector<HTMLElement>(`tr[data-key="${CSS.escape(props.selectedKey)}"]`);
    tr?.scrollIntoView({ block: "nearest" });
  }, [props.selectedKey]);

  const cancelEdit = () => {
    if (saving || savingRef.current) return;
    setEdit({ key: null, vals: {} });
    setSaveErr(null);
    props.onEditingChange(null);
  };

  const commit = async () => {
    if (saving || savingRef.current || !editingRow) return;
    const patch: Values = {};
    for (const c of editCols) {
      if (!c.edit) continue;
      const before = c.get(editingRow);
      let after = vals[c.id];
      if (c.edit.type === "number") {
        const n = parseNum(toInput(after));
        if (n == null) continue; // blank or invalid: keep the old value
        if (c.edit.min != null && n < c.edit.min) {
          setSaveErr(`${c.header} must be at least ${c.edit.min}`);
          return;
        }
        after = n;
      }
      if (c.edit.type === "select" && c.edit.numeric) {
        after = after === "" || after == null ? null : parseNum(toInput(after));
      }
      if (JSON.stringify(before) !== JSON.stringify(after)) patch[c.id] = after;
    }
    if (Object.keys(patch).length) {
      savingRef.current = true;
      setSaving(true);
      setSaveErr(null);
      try {
        await props.onCommit(editingRow, patch);
      } catch (e) {
        setSaveErr(e instanceof Error ? e.message : String(e));
        savingRef.current = false;
        setSaving(false);
        return;
      }
      savingRef.current = false;
      setSaving(false);
    }
    setEdit({ key: null, vals: {} });
    props.onEditingChange(null);
  };

  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); if (!saving && !savingRef.current) void commit(); }
    else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); cancelEdit(); }
    else e.stopPropagation();
  };

  const defs = useMemo<ColumnDef<T>[]>(() => columns.map((c) => ({
    id: c.id,
    header: () => <>{c.header}{c.unit && <span className="unit">{c.unit}</span>}</>,
    size: c.width,
    cell: (info) => c.render(info.row.original),
  })), [columns]);

  const table = useReactTable({ data: props.rows, columns: defs, getCoreRowModel: getCoreRowModel() });

  const editorFor = (c: ColSpec<T>): ReactNode => {
    if (c.alsoEdit?.length) {
      return (
        <span className="stack-edit">
          {c.alsoEdit.filter((x) => x.edit).map((x) => <Fragment key={x.id}>{editorFor({ ...x, alsoEdit: undefined })}</Fragment>)}
          {c.edit ? editorFor({ ...c, alsoEdit: undefined }) : null}
        </span>
      );
    }
    if (!c.edit) return null;
    const ed = c.edit;
    const autoFocus = focusCol ? focusCol === c.id : editCols.find((x) => x.edit)?.id === c.id;
    const set = (v: unknown) => setVal(c.id, v);
    if (ed.type === "sampling") {
      return <SamplingEditor value={(vals[c.id] as SamplingRule) ?? { kind: "all" }} onChange={set} onKey={onKey} autoFocus={autoFocus} disabled={saving} />;
    }
    if (ed.type === "select") {
      return (
        <select className="cell" value={toInput(vals[c.id])} autoFocus={autoFocus} disabled={saving} onKeyDown={onKey} onChange={(e) => set(e.target.value)}>
          {ed.options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
        </select>
      );
    }
    return (
      <input
        className={`cell${ed.type === "number" ? " num" : ""}`}
        value={toInput(vals[c.id])}
        autoFocus={autoFocus}
        inputMode={ed.type === "number" ? "decimal" : undefined}
        min={ed.type === "number" ? ed.min : undefined}
        onFocus={(e) => e.currentTarget.select()}
        onKeyDown={onKey}
        onChange={(e) => set(e.target.value)}
        disabled={saving}
      />
    );
  };

  return (
    <table className="grid">
      <colgroup>{columns.map((c) => <col key={c.id} style={c.width ? { width: c.width } : undefined} />)}</colgroup>
      <thead>
        {table.getHeaderGroups().map((hg) => (
          <tr key={hg.id}>
            {hg.headers.map((h) => {
              const col = colMap.get(h.column.id);
              return (
                <th key={h.id} className={col?.align === "r" ? "r" : undefined} title={col?.title}>
                  {flexRender(h.column.columnDef.header, h.getContext())}
                </th>
              );
            })}
          </tr>
        ))}
      </thead>
      <tbody ref={bodyRef}>
        {table.getRowModel().rows.map((row) => {
          const r = row.original;
          const key = props.rowKey(r);
          const editing = key === editingKey;
          const sel = key === props.selectedKey;
          const detail = props.expanded.has(key) ? props.detail(r) : null;
          return (
            <Fragment key={key}>
              <tr
                data-key={key}
                className={["clickable", sel && "selected", key === props.hoveredKey && "hovered", props.flagged(r) && "flagged"].filter(Boolean).join(" ")}
                onMouseEnter={() => props.onHover?.(key)}
                onMouseLeave={() => props.onHover?.(null)}
                onClick={() => props.onSelect(key)}
              >
                {row.getVisibleCells().map((cell) => {
                  const c = colMap.get(cell.column.id);
                  const canEdit = !!(c && (c.edit || c.alsoEdit?.some((x) => x.edit)));
                  const cls = [c?.align === "r" && "r", canEdit && !editing && "editable"].filter(Boolean).join(" ") || undefined;
                  return (
                    <td key={cell.id} className={cls}
                      onDoubleClick={() => { if (c && canEdit && !editing) { setFocusCol(c.id); props.onSelect(key); props.onEditingChange(key); } }}>
                      {editing && c && canEdit ? editorFor(c) : flexRender(cell.column.columnDef.cell, cell.getContext())}
                    </td>
                  );
                })}
              </tr>
              {editing && (
                <tr className="detail"><td colSpan={columns.length}>
                  <span className="faint"><kbd>Enter</kbd> save · <kbd>Esc</kbd> cancel · <kbd>Tab</kbd> next field</span>
                  {saveErr && <span className="warn-text" role="alert" style={{ marginLeft: 10 }}>{saveErr}</span>}
                  <span style={{ float: "right", display: "inline-flex", gap: 6 }}>
                    <button type="button" className="btn small" disabled={saving} onClick={(e) => { e.stopPropagation(); cancelEdit(); }}>Cancel</button>
                    <button type="button" className="btn small primary" disabled={saving} onClick={(e) => { e.stopPropagation(); void commit(); }}>{saving ? "Saving…" : "Save"}</button>
                  </span>
                </td></tr>
              )}
              {!editing && detail && <tr className="detail"><td colSpan={columns.length}>{detail}</td></tr>}
            </Fragment>
          );
        })}
        {props.rows.length === 0 && <tr><td colSpan={columns.length} className="empty">{props.empty ?? "No rows."}</td></tr>}
      </tbody>
    </table>
  );
}
