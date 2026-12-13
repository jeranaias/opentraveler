import { useRef, useState } from "react";
import type { PrintRequirement } from "../api";

/** One editable requirement row; numbers stay text until submit. */
export interface ReqRow { feature: string; nominal: string; plus: string; minus: string; critical: boolean; note: string }
export interface DatumRow { letter: string; feature: string }
export interface PrintState { rows: ReqRow[]; datums: DatumRow[]; notes: string }

export const emptyPrint = (): PrintState => ({ rows: [], datums: [], notes: "" });
const blankRow = (): ReqRow => ({ feature: "", nominal: "", plus: "", minus: "", critical: false, note: "" });

const STRICT_DEC = /^[-+]?(?:\d+(?:\.\d*)?|\.\d+)$/;
const MAX_META_BYTES = 4 * 1024 * 1024;
const num = (s: string) => Number(s.trim());
const isNum = (s: string) => {
  const t = s.trim();
  return STRICT_DEC.test(t) && Number.isFinite(Number(t));
};

function parseCritical(v: unknown): boolean {
  if (typeof v === "boolean") return v;
  if (typeof v === "number") return v === 1;
  if (typeof v === "string") return /^(true|yes|y|1|critical|key)$/i.test(v.trim());
  return false;
}

/** Problems that block submit, per row index. */
export function rowProblems(r: ReqRow): string | null {
  if (!r.feature.trim() && !r.nominal.trim() && !r.plus.trim() && !r.minus.trim()) return null; // empty row: ignored
  if (!r.feature.trim()) return "feature name";
  if (!isNum(r.nominal)) return "nominal";
  for (const [k, v] of [["+", r.plus], ["−", r.minus]] as const) {
    if (v.trim() === "") continue;
    if (!isNum(v) || num(v) < 0) return `${k} deviation (positive number)`;
  }
  return null;
}

/** The form state as the API's rows and notes. */
export function toRequest(p: PrintState): { requirements: PrintRequirement[]; notes: string[] } {
  const requirements = p.rows.filter((r) => r.feature.trim() && isNum(r.nominal)).map((r) => ({
    feature: r.feature.trim(), nominal: num(r.nominal),
    plus: isNum(r.plus) ? Math.abs(num(r.plus)) : 0, minus: isNum(r.minus) ? Math.abs(num(r.minus)) : 0,
    critical: r.critical, note: r.note.trim() || null,
  }));
  const notes = [
    ...p.datums.filter((d) => d.letter.trim() && d.feature.trim()).map((d) => `Datum ${d.letter.trim().toUpperCase()} = ${d.feature.trim()}`),
    ...p.notes.split("\n").map((s) => s.trim()).filter(Boolean),
  ];
  return { requirements, notes };
}

export interface MetaFields { part_number?: string; revision?: string; description?: string; material?: string; quantity?: string; finish?: string }

const DATUM_RE = /^datums?\s+([A-Z])\s*=\s*(.+)$/i;

/** A meta.json object (examples/hero schema), a JSON row list, or pasted lines
 * "feature, nominal, plus, minus[, critical][, note]" (comma or tab separated;
 * "47 +0.025/-0" and "±0.1" also read). */
export function parsePrint(text: string): { print: PrintState; fields: MetaFields; read: number } {
  const t = text.trim();
  const out = emptyPrint();
  const fields: MetaFields = {};
  const fromRow = (r: Record<string, unknown>): ReqRow => ({
    feature: String(r.feature ?? ""), nominal: r.nominal == null ? "" : String(r.nominal),
    plus: r.plus == null ? "" : String(r.plus), minus: r.minus == null ? "" : String(r.minus),
    critical: parseCritical(r.critical), note: r.note == null ? "" : String(r.note),
  });
  const takeNotes = (notes: unknown[]) => {
    const rest: string[] = [];
    for (const n of notes.map(String)) {
      const m = DATUM_RE.exec(n.trim());
      if (m) out.datums.push({ letter: m[1].toUpperCase(), feature: m[2].trim() });
      else rest.push(n);
    }
    out.notes = rest.join("\n");
  };
  if (t.startsWith("{") || t.startsWith("[")) {
    const j = JSON.parse(t) as unknown;
    if (Array.isArray(j)) out.rows = j.filter((r) => r && typeof r === "object").map((r) => fromRow(r as Record<string, unknown>));
    else if (j && typeof j === "object") {
      const m = j as Record<string, unknown>;
      out.rows = Array.isArray(m.tolerances) ? (m.tolerances as Record<string, unknown>[]).map(fromRow) : [];
      if (Array.isArray(m.notes)) takeNotes(m.notes);
      for (const k of ["part_number", "revision", "description", "material", "quantity", "finish"] as const) {
        if (m[k] != null && m[k] !== "") fields[k] = String(m[k]);
      }
    }
    return { print: out, fields, read: out.rows.length };
  }
  const notes: string[] = [];
  for (const line of t.split(/\r?\n/)) {
    const s = line.trim();
    if (!s) continue;
    const parts = s.includes("\t") ? s.split("\t") : s.split(",");
    const cells = parts.map((c) => c.trim());
    // "Bore dia 47 +0.025/-0" or "Length 120 ±0.2"
    const tol = /^(.*?)\s+(-?\d+(?:\.\d+)?)\s*(?:\+(\d*\.?\d+)\s*\/\s*-(\d*\.?\d+)|±\s*(\d*\.?\d+))\s*(.*)$/.exec(s);
    if (cells.length >= 2 && isNum(cells[1])) {
      const critIdx = cells.slice(4).findIndex((c) => /^(critical|yes|y|true|false|no|n|0|key|1)$/i.test(c));
      const critRaw = critIdx >= 0 ? cells[4 + critIdx] : "";
      const note = cells.slice(4).filter((_, idx) => idx !== critIdx).join(", ");
      out.rows.push({ feature: cells[0], nominal: cells[1], plus: cells[2] ?? "", minus: (cells[3] ?? "").replace(/^-/, ""), critical: parseCritical(critRaw), note });
    } else if (tol) {
      const pm = tol[5];
      out.rows.push({ feature: tol[1], nominal: tol[2], plus: pm ?? tol[3], minus: pm ?? tol[4], critical: /critical/i.test(tol[6]), note: tol[6].replace(/critical/i, "").trim() });
    } else {
      notes.push(s);
    }
  }
  takeNotes(notes);
  return { print: out, fields, read: out.rows.length };
}

/** The "Print requirements" section of the upload dialog. */
export function PrintRequirements(props: {
  value: PrintState;
  onChange: (p: PrintState) => void;
  onFields: (f: MetaFields) => void;
  disabled?: boolean;
}) {
  const p = props.value;
  const latestRef = useRef(p);
  latestRef.current = p;
  const set = (patch: Partial<PrintState>) => props.onChange({ ...latestRef.current, ...patch });
  const [paste, setPaste] = useState<string | null>(null);
  const [msg, setMsg] = useState<{ text: string; err: boolean } | null>(null);
  const file = useRef<HTMLInputElement>(null);

  const load = (text: string, from: string) => {
    try {
      const r = parsePrint(text);
      const cur = latestRef.current;
      const keepRows = cur.rows.filter((x) =>
        x.feature.trim() || x.nominal.trim() || x.plus.trim() || x.minus.trim() || x.note.trim());
      const merged: PrintState = {
        rows: [...keepRows, ...r.print.rows],
        datums: [...cur.datums, ...r.print.datums],
        notes: [cur.notes, r.print.notes].filter(Boolean).join("\n"),
      };
      props.onChange(merged);
      if (Object.keys(r.fields).length > 0) props.onFields(r.fields);
      setMsg({ text: `${from}: ${r.read} requirement${r.read === 1 ? "" : "s"}, ${r.print.datums.length} datum${r.print.datums.length === 1 ? "" : "s"}`, err: false });
      setPaste(null);
    } catch (e) {
      setMsg({ text: `${from}: ${e instanceof Error ? e.message : String(e ?? "parse error")}`, err: true });
    }
  };
  const updRow = (i: number, patch: Partial<ReqRow>) => set({ rows: latestRef.current.rows.map((r, j) => (j === i ? { ...r, ...patch } : r)) });
  const updDatum = (i: number, patch: Partial<DatumRow>) => set({ datums: latestRef.current.datums.map((r, j) => (j === i ? { ...r, ...patch } : r)) });
  const n = toRequest(p).requirements.length;
  const usedLetters = new Set(p.datums.map((d) => d.letter.trim().toUpperCase()).filter((c) => /^[A-Z]$/.test(c)));
  let nextLetter: string | null = null;
  for (let code = 65; code <= 90; code++) {
    const ch = String.fromCharCode(code);
    if (!usedLetters.has(ch)) { nextLetter = ch; break; }
  }
  const datumDupCounts = new Map<string, number>();
  for (const d of p.datums) {
    const ch = d.letter.trim().toUpperCase();
    if (ch) datumDupCounts.set(ch, (datumDupCounts.get(ch) ?? 0) + 1);
  }

  return (
    <section className="printreq">
      <div className="pr-head">
        <div>
          <div className="pr-title">Print requirements <span className="faint">{n ? `${n} row${n > 1 ? "s" : ""}` : "optional"}</span></div>
          <div className="pr-sub">Tolerances, datums and notes from the print. A characteristic that matches a requirement takes its limits and is not flagged; without them every characteristic gets a default tolerance to confirm.</div>
        </div>
        <span className="pr-acts">
          <button type="button" className="btn small" disabled={props.disabled} onClick={() => file.current?.click()}>Load meta.json</button>
          <button type="button" className="btn small" disabled={props.disabled} onClick={() => setPaste((x) => (x == null ? "" : null))}>Paste</button>
          <input ref={file} type="file" accept=".json,application/json" hidden
            onChange={async (e) => {
              const fl = e.target.files?.[0];
              e.target.value = "";
              if (!fl) return;
              if (fl.size > MAX_META_BYTES) {
                setMsg({ text: `${fl.name}: exceeds 4 MB limit`, err: true });
                return;
              }
              try {
                load(await fl.text(), fl.name);
              } catch (err) {
                setMsg({ text: `${fl.name}: ${err instanceof Error ? err.message : String(err ?? "read failed")}`, err: true });
              }
            }} />
        </span>
      </div>
      {msg && <div className={msg.err ? "err-box" : "pr-msg"}>{msg.text}</div>}
      {paste != null && (
        <div className="pr-paste">
          <textarea value={paste} rows={5} autoFocus disabled={props.disabled}
            placeholder={"Bearing seat dia, 47, 0.025, 0, critical, H7\nOverall length, 120, 0.2, 0.2\nDatum A = bearing seat bore\nBreak all sharp edges 0.2 max\n\nor a meta.json / JSON list"}
            onChange={(e) => setPaste(e.target.value)} onKeyDown={(e) => e.stopPropagation()} />
          <div className="pr-paste-acts">
            <span className="faint">One requirement per line: feature, nominal, plus, minus, then optional "critical" and a note. Other lines become notes.</span>
            <button type="button" className="btn small primary" disabled={!paste.trim()} onClick={() => load(paste, "Pasted")}>Read</button>
          </div>
        </div>
      )}
      {p.rows.length > 0 && (
        <div className="pr-table-wrap">
          <table className="pr-table">
            <thead><tr><th>Feature</th><th className="n">Nominal</th><th className="n">+</th><th className="n">−</th><th title="Critical characteristic">Crit.</th><th>Note</th><th /></tr></thead>
            <tbody>
              {p.rows.map((r, i) => {
                const bad = rowProblems(r);
                return (
                  <tr key={i} className={bad ? "bad" : undefined} title={bad ? `Check the ${bad}` : undefined}>
                    <td><input value={r.feature} placeholder="Bore dia" disabled={props.disabled} onChange={(e) => updRow(i, { feature: e.target.value })} /></td>
                    <td className="n"><input value={r.nominal} inputMode="decimal" disabled={props.disabled} onChange={(e) => updRow(i, { nominal: e.target.value })} /></td>
                    <td className="n"><input value={r.plus} inputMode="decimal" placeholder="0" disabled={props.disabled} onChange={(e) => updRow(i, { plus: e.target.value })} /></td>
                    <td className="n"><input value={r.minus} inputMode="decimal" placeholder="0" disabled={props.disabled} onChange={(e) => updRow(i, { minus: e.target.value })} /></td>
                    <td className="c"><input type="checkbox" checked={r.critical} disabled={props.disabled} onChange={(e) => updRow(i, { critical: e.target.checked })} aria-label="Critical" /></td>
                    <td><input value={r.note} placeholder="H7" disabled={props.disabled} onChange={(e) => updRow(i, { note: e.target.value })} /></td>
                    <td><button type="button" className="btn small icon ghost" aria-label="Remove row" title="Remove row" disabled={props.disabled}
                      onClick={() => set({ rows: p.rows.filter((_, j) => j !== i) })}>×</button></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <div className="pr-row-acts">
        <button type="button" className="btn small ghost" disabled={props.disabled} onClick={() => set({ rows: [...p.rows, blankRow()] })}>+ Requirement</button>
        <button type="button" className="btn small ghost" disabled={props.disabled || nextLetter == null}
          title={nextLetter == null ? "All 26 datum letters A–Z are in use" : undefined}
          onClick={() => { if (nextLetter) set({ datums: [...p.datums, { letter: nextLetter, feature: "" }] }); }}>+ Datum</button>
      </div>
      {p.datums.length > 0 && (
        <div className="pr-datums">
          {p.datums.map((d, i) => {
            const letter = d.letter.trim().toUpperCase();
            const badLetter = !/^[A-Z]$/.test(letter) || (datumDupCounts.get(letter) ?? 0) > 1;
            return (
              <div key={i} className={`pr-datum${badLetter ? " bad" : ""}`} title={badLetter ? "Use a unique A–Z datum letter" : undefined}>
                <span className="faint">Datum</span>
                <input className="dl" value={d.letter} maxLength={1} disabled={props.disabled} aria-label="Datum letter"
                  aria-invalid={badLetter || undefined}
                  onChange={(e) => updDatum(i, { letter: e.target.value.toUpperCase().replace(/[^A-Z]/g, "") })} />
                <span className="faint">=</span>
                <input value={d.feature} placeholder="25 H7 bore, bottom face, front journal…" disabled={props.disabled}
                  onChange={(e) => updDatum(i, { feature: e.target.value })} />
                <button type="button" className="btn small icon ghost" aria-label="Remove datum" disabled={props.disabled}
                  onClick={() => set({ datums: p.datums.filter((_, j) => j !== i) })}>×</button>
              </div>
            );
          })}
        </div>
      )}
      <label className="pr-notes">
        Notes <span className="faint">one per line, printed on the drawing</span>
        <textarea rows={2} value={p.notes} disabled={props.disabled} placeholder="Break all sharp edges 0.2 max"
          onChange={(e) => set({ notes: e.target.value })} onKeyDown={(e) => e.stopPropagation()} />
      </label>
    </section>
  );
}
