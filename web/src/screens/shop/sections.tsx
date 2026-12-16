import { useEffect, useMemo, useRef, useState } from "react";
import type { StockKind } from "../../types";
import type { Finish, Material, Process, Problem, SaveResult, ShopTool, ShopView, WorkCenter } from "../../shopTypes";
import { filterShopRows, lookupUsage, type ShopUsageEntry } from "../../projects";
import { ChangeHistory } from "./ChangeHistory";
import { CsvTools } from "./CsvTools";
import { Field, NumInput, RowTable, TextInput, splitList, type Col } from "./RowTable";
import { ProblemList, SaveBar, SectionHead, problemMap, useSection, type SectionCtx } from "./SectionEditor";

export interface Focus { row?: string | null; field?: string | null; add?: Record<string, unknown> | null; key: string }

const KIND_LABEL: Record<string, string> = {
  saw: "Saw", mill_3ax: "3-axis mill", mill_5ax: "5-axis mill", lathe: "Lathe", laser: "Laser", brake: "Press brake",
  weld: "Weld", deburr: "Deburr", finish: "Finish", inspect: "Inspect", cmm: "CMM", pack: "Pack", outside: "Outside",
  press: "Press",
};
export const kindLabel = (k: string) => KIND_LABEL[k] ?? k;
const PHYS_LABEL: Record<string, [string, string]> = {
  spindle_kw: ["Spindle power", "kW"], rapid_mm_min: ["Rapid traverse", "mm/min"], tool_change_min: ["Tool change", "min"],
  load_unload_min: ["Load / unload", "min/part"], fixture_min: ["Fixture per setup", "min"], tool_load_min: ["Tool load", "min/tool"],
  prove_out_min: ["Prove-out per setup", "min"], mrr_factor: ["Rigidity factor", "× MRR"], overhead_rate_per_hr: ["Overhead", "$/h"],
  sub_spindle: ["Sub-spindle", ""],
};
const num = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : null);
const money = (v: number | null | undefined) => (v == null ? null : v.toFixed(2));

function usageCount(u: ShopUsageEntry | null, activeProject: string): number {
  if (!u || u.count === 0) return 0;
  return activeProject ? (u.project_count ?? u.count) : u.count;
}

function renderUsage(u: ShopUsageEntry | null, activeProject: string) {
  const n = usageCount(u, activeProject);
  if (!u || n === 0) return <span className="faint">—</span>;
  const scopedProjects = activeProject ? (u.projects ?? []).filter((p) => p === activeProject) : (u.projects ?? []);
  const tip = scopedProjects.length ? `Projects: ${scopedProjects.join(", ")}` : `${n} uses`;
  return (
    <span className="shop-usage-cell" title={tip}>
      <span className="shop-usage-pill num">{n}</span>
      {!activeProject && scopedProjects.length > 0 && (
        <span className="faint num">{scopedProjects.length}p</span>
      )}
    </span>
  );
}

function byField(probs: Problem[], row: string, field: string) {
  return probs.filter((p) => p.row === row && (p.field === field || p.field?.startsWith(field + ".")));
}

/** Applies a Shop-link once per version/focus key: adds the prefilled row, or points at the row. */
function useDeepLink<T>(focus: Focus | null, rows: T[], setRows: (r: T[]) => void, rowId: (r: T) => string,
  blank: () => T, version = ""): { row: string; field?: string | null } | null {
  const done = useRef<string | null>(null);
  const lastVer = useRef(version);
  const [target, setTarget] = useState<{ row: string; field?: string | null } | null>(null);
  useEffect(() => {
    if (lastVer.current !== version) {
      lastVer.current = version;
      done.current = null;
    }
    if (!focus || done.current === focus.key) return;
    done.current = focus.key;
    if (focus.add) {
      const row = { ...blank(), ...focus.add } as T;
      const existing = rows.find((r) => rowId(r) === rowId(row) && rowId(row));
      if (existing) { setTarget({ row: rowId(existing) }); return; }
      setRows([...rows, row]);
      setTarget({ row: rowId(row) });
    } else if (focus.row) setTarget({ row: focus.row, field: focus.field });
  }, [focus, rows, setRows, rowId, blank, version]);
  return target;
}

// ---------------------------------------------------------------- work centers

const blankWc = (): WorkCenter => ({
  id: "", name: "", process_id: "", process_name: "", kind: "mill_3ax", max_envelope_mm: [500, 400, 400],
  labor_rate_per_hr: 0, machine_rate_per_hr: 0, default_setup_min: 30, physics: {}, rates_include_overhead: false,
  axes: null, carbon_id: null,
});

export function parseEnvelope(s: string): [number, number, number] | null {
  const tokens = s.split(/[x×*,\s]+/i).map((t) => t.trim()).filter(Boolean);
  if (tokens.length !== 3) return null;
  const xs = tokens.map((t) => Number(t.replace(",", ".")));
  if (xs.some((n) => !Number.isFinite(n) || n <= 0)) return null;
  return [xs[0], xs[1], xs[2]];
}

const setPhys = (w: WorkCenter, k: string, v: number | boolean | null): WorkCenter => {
  const p = { ...(w.physics ?? {}) };
  if (v == null) delete p[k]; else p[k] = v;
  return { ...w, physics: p };
};

function normalizeWorkCenters(list: WorkCenter[] | undefined): WorkCenter[] {
  return (Array.isArray(list) ? list : []).map((w) => ({
    ...w,
    max_envelope_mm: Array.isArray(w.max_envelope_mm) && w.max_envelope_mm.length === 3
      ? [Number(w.max_envelope_mm[0]) || 0, Number(w.max_envelope_mm[1]) || 0, Number(w.max_envelope_mm[2]) || 0]
      : [0, 0, 0],
    physics: w.physics && typeof w.physics === "object" && !Array.isArray(w.physics) ? w.physics : {},
  }));
}

function MaxSheetEditor(props: { value: Record<string, number> | undefined; onChange: (m: Record<string, number>) => void }) {
  const format = (obj: Record<string, number> | undefined) => Object.entries(obj ?? {}).map(([g, t]) => `${g}=${t}`).join(", ");
  const [v, setV] = useState(() => format(props.value));
  const [bad, setBad] = useState<string | null>(null);
  const focusedRef = useRef(false);
  const dirtyRef = useRef(false);

  useEffect(() => {
    if (!focusedRef.current && !dirtyRef.current) {
      setV(format(props.value));
      setBad(null);
    }
  }, [props.value]);

  const commit = () => {
    const trimmed = v.trim();
    if (!trimmed) {
      dirtyRef.current = false;
      setBad(null);
      props.onChange({});
      return;
    }
    const next: Record<string, number> = {};
    for (const rawPart of trimmed.split(",")) {
      const part = rawPart.trim();
      if (!part) { setBad("Remove empty entries"); return; }
      const eqIdx = part.indexOf("=");
      if (eqIdx <= 0 || eqIdx === part.length - 1) { setBad(`Invalid entry "${part}": use group=thickness`); return; }
      const g = part.slice(0, eqIdx).trim();
      const rawN = part.slice(eqIdx + 1).trim();
      const n = Number(rawN);
      if (!g || !Number.isFinite(n) || n <= 0) { setBad(`Invalid thickness in "${part}": expected > 0`); return; }
      next[g] = n;
    }
    dirtyRef.current = false;
    setBad(null);
    props.onChange(next);
  };

  return (
    <div>
      <input className={`sf-in${bad ? " bad" : ""}`} value={v} placeholder="steel=20, stainless=12"
        aria-invalid={!!bad || undefined}
        onFocus={() => { focusedRef.current = true; }}
        onChange={(e) => { dirtyRef.current = true; setV(e.target.value); setBad(null); }}
        onBlur={() => { focusedRef.current = false; commit(); }}
        onKeyDown={(e) => {
          e.stopPropagation();
          if (e.key === "Enter") commit();
          if (e.key === "Escape") {
            dirtyRef.current = false;
            setV(format(props.value));
            setBad(null);
            (e.currentTarget as HTMLInputElement).blur();
          }
        }} />
      {bad && <div className="sf-err">{bad}</div>}
    </div>
  );
}

export function WorkCentersSection(props: { ctx: SectionCtx; focus: Focus | null; refresh: number; onImported: (r: SaveResult) => void }) {
  const { ctx } = props;
  const origWcs = useMemo(() => normalizeWorkCenters(ctx.view.shop.work_centers), [ctx.view.shop.work_centers]);
  const s = useSection(ctx, "work_centers", origWcs);
  const rows = s.value;
  const setRows = s.setValue;
  const procIds = useMemo(() => (ctx.view.shop.processes ?? []).map((p) => p.id), [ctx.view.shop.processes]);
  const target = useDeepLink(props.focus, rows, setRows, (r) => r.id, blankWc, ctx.view.version);
  const meta = ctx.view.meta;
  const probs = problemMap(s.problems);
  const [pick, setPick] = useState<{ row: string; field?: string | null } | null>(null);

  const cols: Col<WorkCenter>[] = useMemo(() => [
    { key: "id", field: "id", label: "ID", width: 104, kind: "text", get: (r) => r.id, set: (r, v) => ({ ...r, id: String(v).trim() }), render: (r) => <b className="num">{r.id || <span className="faint">new</span>}</b> },
    { key: "name", field: "name", label: "Name", kind: "text", get: (r) => r.name, set: (r, v) => ({ ...r, name: String(v) }) },
    { key: "usage", label: "Projects", width: 82, kind: "readonly", get: (r) => usageCount(lookupUsage(ctx.filter.usage?.work_centers, [r.id]), ctx.filter.project),
      render: (r) => renderUsage(lookupUsage(ctx.filter.usage?.work_centers, [r.id]), ctx.filter.project) },
    { key: "kind", field: "kind", label: "Kind", width: 116, kind: "select", get: (r) => r.kind, set: (r, v) => ({ ...r, kind: String(v) }),
      options: () => meta.kinds.map((k) => ({ value: k, label: kindLabel(k) })), render: (r) => <span className="kind-tag">{kindLabel(r.kind)}</span> },
    { key: "process_id", field: "process_id", label: "Process", width: 128, kind: "text", datalist: procIds, get: (r) => r.process_id,
      set: (r, v) => { const id = String(v).trim(); const p = ctx.view.shop.processes.find((x) => x.id === id); return { ...r, process_id: id, process_name: p?.name ?? (r.process_name || id) }; },
      render: (r) => <span className="num" title={r.process_name}>{r.process_id}</span> },
    { key: "labor", field: "labor_rate_per_hr", label: "Labor", unit: "$/h", width: 76, right: true, kind: "num", get: (r) => r.labor_rate_per_hr, set: (r, v) => ({ ...r, labor_rate_per_hr: Number(v) }), render: (r) => money(r.labor_rate_per_hr) },
    { key: "machine", field: "machine_rate_per_hr", label: "Machine", unit: "$/h", width: 80, right: true, kind: "num", get: (r) => r.machine_rate_per_hr, set: (r, v) => ({ ...r, machine_rate_per_hr: Number(v) }), render: (r) => money(r.machine_rate_per_hr) },
    { key: "overhead", field: "physics.overhead_rate_per_hr", label: "Overhead", unit: "$/h", width: 84, right: true, kind: "num", optional: true,
      get: (r) => num(r.physics?.overhead_rate_per_hr), set: (r, v) => setPhys(r, "overhead_rate_per_hr", v == null ? null : Number(v)),
      render: (r) => r.rates_include_overhead ? <span className="faint" title="Labor and machine rates include overhead">in rates</span>
        : num(r.physics?.overhead_rate_per_hr) == null ? <span className="warn-text" title={`No overhead rate: ${ctx.erpLabel} gets 0`}>not set</span> : money(num(r.physics?.overhead_rate_per_hr)) },
    { key: "env", field: "max_envelope_mm", label: "Envelope X × Y × Z", unit: "mm", width: 150, right: true, kind: "text",
      get: (r) => r.max_envelope_mm.map((x) => +x.toFixed(1)).join(" × "),
      set: (r, v) => {
        const e = parseEnvelope(String(v));
        if (!e) { ctx.toast("Envelope must be 3 positive numbers: X × Y × Z (mm)", true); return r; }
        return { ...r, max_envelope_mm: e };
      } },
    { key: "spindle", field: "physics.spindle_kw", label: "Spindle", unit: "kW", width: 66, right: true, kind: "num", optional: true,
      get: (r) => num(r.physics?.spindle_kw) || null, set: (r, v) => setPhys(r, "spindle_kw", v == null ? null : Number(v)) },
    { key: "axes", field: "axes", label: "Axes", width: 52, right: true, kind: "num", optional: true, get: (r) => r.axes ?? null, set: (r, v) => ({ ...r, axes: v == null ? null : Math.round(Number(v)) }) },
    { key: "setup", field: "default_setup_min", label: "Setup", unit: "min", width: 64, right: true, kind: "num", get: (r) => r.default_setup_min, set: (r, v) => ({ ...r, default_setup_min: Number(v) }) },
  ], [meta.kinds, procIds, ctx]);

  const shownWcs = useMemo(() => filterShopRows(rows, {
    project: ctx.filter.project, onlyUsed: ctx.filter.onlyUsed, q: ctx.filter.q, sort: ctx.filter.sort,
    usage: ctx.filter.usage?.work_centers,
    getKeys: (r) => [r.id], getName: (r) => r.id || r.name,
    getSearchText: (r) => `${r.id} ${r.name} ${r.kind} ${r.process_id} ${r.process_name}`,
  }), [rows, ctx.filter]);

  const detail = (r: WorkCenter, set: (r: WorkCenter) => void) => {
    const pk = (k: string) => byField(s.problems, r.id, `physics.${k}`);
    const sheet = r.physics?.max_sheet_mm as Record<string, number> | undefined;
    return (
      <div className="sf-grid">
        <Field label="Rates include overhead" hint={`Labor and machine rates are fully burdened; no separate overhead goes to ${ctx.erpLabel}.`} probs={pk("overhead_rate_per_hr")}>
          <input type="checkbox" checked={!!r.rates_include_overhead} onChange={(e) => set({ ...r, rates_include_overhead: e.target.checked })} />
        </Field>
        <Field label="Process name" probs={byField(s.problems, r.id, "process_name")}>
          <TextInput value={r.process_name} onChange={(v) => set({ ...r, process_name: v })} />
        </Field>
        {meta.physics.filter((p) => !["spindle_kw", "overhead_rate_per_hr", "max_sheet_mm"].includes(p.key)).map((p) => {
          const [label, unit] = PHYS_LABEL[p.key] ?? [p.key.replace(/_/g, " "), ""];
          const v = r.physics?.[p.key];
          return (
            <Field key={p.key} label={label} unit={unit} probs={pk(p.key)} hint={p.type === "number" && p.default != null && v == null ? `default ${p.default}` : undefined}>
              {p.type === "bool"
                ? <input type="checkbox" checked={!!v} onChange={(e) => set(setPhys(r, p.key, e.target.checked))} />
                : <NumInput value={num(v)} optional placeholder={p.default != null ? String(p.default) : ""} onChange={(n) => set(setPhys(r, p.key, n))} />}
            </Field>
          );
        })}
        {(r.kind === "laser" || (sheet && Object.keys(sheet).length > 0)) && (
          <Field label="Max sheet by material group" unit="mm" wide probs={pk("max_sheet_mm")} hint="group=thickness, e.g. steel=20, stainless=12">
            <MaxSheetEditor value={sheet} onChange={(m) => set({ ...r, physics: { ...(r.physics ?? {}), max_sheet_mm: m } })} />
          </Field>
        )}
        <Field label={`${ctx.erpLabel} work center`} hint="Overrides the mapping file for this work center." probs={byField(s.problems, r.id, "carbon_id")}>
          <TextInput value={r.carbon_id} placeholder="from the mapping file" onChange={(v) => set({ ...r, carbon_id: v.trim() || null })} />
        </Field>
      </div>
    );
  };

  return (
    <div className="shop-sec">
      <SectionHead title="Work centers" sub={<>{shownWcs.length}{shownWcs.length !== rows.length ? ` of ${rows.length}` : ""} machines and benches{ctx.filter.project && ctx.filter.onlyUsed ? ` used by ${ctx.filter.project}` : ""}. Rates in $/h, envelopes in mm; open a row for its time-model data.</>}>
        <CsvTools sheet="work_centers" version={ctx.view.version} disabled={s.dirty} toast={ctx.toast} onImported={props.onImported} />
        <button type="button" className="btn small" onClick={() => { setRows([...rows, blankWc()]); }}>Add work center</button>
      </SectionHead>
      <SaveBar dirty={s.dirty} busy={s.busy} stale={s.stale} what="work centers" onSave={s.save} onDiscard={s.discard} onReload={s.reload} />
      <ProblemList problems={s.problems} onPick={(p) => setPick({ row: p.row ?? "", field: p.field })} />
      <RowTable rows={shownWcs.map((x) => x.row)} orig={origWcs} cols={cols} rowId={(r) => r.id} problems={probs}
        onChange={(prev, next) => setRows(rows.map((x) => (x === prev ? next : x)))}
        onRemove={(row) => setRows(rows.filter((x) => x !== row))}
        detail={detail} focus={pick ?? target} empty={ctx.filter.project ? `No work centers used by ${ctx.filter.project} match.` : "No work centers."} />
      <ChangeHistory section="work_centers" refresh={props.refresh} />
    </div>
  );
}

// ---------------------------------------------------------------- materials

const blankMat = (): Material => ({
  code: "", name: "", density_g_cm3: 2.7, machinability: 1.0, mrr_cm3_per_min_baseline: 30, aliases: [], cutting_class: null,
  forms: [], carbon_item: null,
});
const formLabel = (f: string) => f.replace("_", " ");

function normalizeMaterials(list: Material[] | undefined): Material[] {
  return (Array.isArray(list) ? list : []).map((m) => ({
    ...m,
    aliases: Array.isArray(m.aliases) ? m.aliases : [],
    forms: (Array.isArray(m.forms) ? m.forms : []).map((f) => ({
      ...f,
      sizes_mm: Array.isArray(f.sizes_mm) ? f.sizes_mm : [],
    })),
  }));
}

export function MaterialsSection(props: { ctx: SectionCtx; focus: Focus | null; refresh: number; onImported: (r: SaveResult) => void }) {
  const { ctx } = props;
  const origMats = useMemo(() => normalizeMaterials(ctx.view.shop.materials), [ctx.view.shop.materials]);
  const s = useSection(ctx, "materials", origMats);
  const rows = s.value, setRows = s.setValue;
  const meta = ctx.view.meta;
  const target = useDeepLink(props.focus, rows, setRows, (r) => r.code, blankMat, ctx.view.version);
  const probs = problemMap(s.problems);
  const [pick, setPick] = useState<{ row: string; field?: string | null } | null>(null);

  const cols: Col<Material>[] = useMemo(() => [
    { key: "code", field: "code", label: "Code", width: 104, kind: "text", get: (r) => r.code, set: (r, v) => ({ ...r, code: String(v).trim() }), render: (r) => <b className="num">{r.code || <span className="faint">new</span>}</b> },
    { key: "name", field: "name", label: "Name", width: 190, kind: "text", get: (r) => r.name, set: (r, v) => ({ ...r, name: String(v) }) },
    { key: "usage", label: "Projects", width: 82, kind: "readonly", get: (r) => usageCount(lookupUsage(ctx.filter.usage?.materials, [r.code, r.name, ...r.aliases]), ctx.filter.project),
      render: (r) => renderUsage(lookupUsage(ctx.filter.usage?.materials, [r.code, r.name, ...r.aliases]), ctx.filter.project) },
    { key: "aliases", field: "aliases", label: "Aliases", kind: "list", get: (r) => r.aliases.join(", "), set: (r, v) => ({ ...r, aliases: splitList(String(v)) }),
      placeholder: "names prints use", render: (r) => r.aliases.length ? <span className="alias-list">{r.aliases.map((a) => <span key={a} className="alias">{a}</span>)}</span> : <span className="faint">none</span> },
    { key: "density", field: "density_g_cm3", label: "Density", unit: "g/cm³", width: 70, right: true, kind: "num", get: (r) => r.density_g_cm3, set: (r, v) => ({ ...r, density_g_cm3: Number(v) }) },
    { key: "mach", field: "machinability", label: "Machin.", unit: "× 6061", width: 68, right: true, kind: "num", get: (r) => r.machinability, set: (r, v) => ({ ...r, machinability: Number(v) }) },
    { key: "mrr", field: "mrr_cm3_per_min_baseline", label: "MRR", unit: "cm³/min", width: 70, right: true, kind: "num", get: (r) => r.mrr_cm3_per_min_baseline, set: (r, v) => ({ ...r, mrr_cm3_per_min_baseline: Number(v) }) },
    { key: "cut", field: "cutting_class", label: "Cutting data", width: 118, kind: "select", get: (r) => r.cutting_class ?? "",
      set: (r, v) => ({ ...r, cutting_class: v ? String(v) : null }),
      options: () => [{ value: "", label: "Scaled default" }, ...meta.cutting_classes.map((c) => ({ value: c.code, label: `${c.code} (${c.group})` }))],
      render: (r) => r.cutting_class ? <span className="num">{r.cutting_class}</span> : <span className="faint" title="Steel-like data scaled by machinability">scaled default</span> },
    { key: "forms", label: "Stock", width: 170, kind: "readonly", get: (r) => JSON.stringify(r.forms),
      render: (r) => r.forms.length ? r.forms.map((f) => `${formLabel(f.form)}${f.sizes_mm.length ? " " + f.sizes_mm.join("/") : ""}`).join(" · ") : <span className="faint">any form</span> },
    { key: "carbon", field: "carbon_item", label: `${ctx.erpLabel} item`, width: 128, kind: "text", get: (r) => r.carbon_item ?? "", set: (r, v) => ({ ...r, carbon_item: String(v).trim() || null }),
      render: (r) => r.carbon_item ? <span className="num">{r.carbon_item}</span> : <span className="faint" title="From the mapping file, if it maps this code">mapping file</span> },
  ], [meta.cutting_classes, ctx.erpLabel, ctx.filter.usage, ctx.filter.project]);

  const shownMats = useMemo(() => filterShopRows(rows, {
    project: ctx.filter.project, onlyUsed: ctx.filter.onlyUsed, q: ctx.filter.q, sort: ctx.filter.sort,
    usage: ctx.filter.usage?.materials,
    getKeys: (r) => [r.code, r.name, ...r.aliases], getName: (r) => r.code || r.name,
    getSearchText: (r) => `${r.code} ${r.name} ${r.aliases.join(" ")} ${r.cutting_class ?? ""}`,
  }), [rows, ctx.filter]);

  const detail = (r: Material, set: (r: Material) => void) => (
    <div className="sf-grid">
      <Field label="Stock forms and sizes" unit="mm" wide probs={byField(s.problems, r.code, "forms")}
        hint="Empty: any form. Sizes are plate / sheet thickness, round bar diameter, or the small side of rectangular bar.">
        <div className="forms">
          {r.forms.map((f, k) => (
            <div key={`${f.form}:${k}`} className="form-row">
              <select className="sf-in" value={f.form} onChange={(e) => set({ ...r, forms: r.forms.map((x, j) => (j === k ? { ...x, form: e.target.value as StockKind } : x)) })}>
                {meta.stock_forms.map((sf) => <option key={sf} value={sf}>{formLabel(sf)}</option>)}
              </select>
              <TextInput value={f.sizes_mm.join(", ")} placeholder="sizes, e.g. 6, 10, 12.7" width={220}
                onChange={(v) => set({ ...r, forms: r.forms.map((x, j) => (j === k ? { ...x, sizes_mm: splitList(v).map(Number).filter((n) => Number.isFinite(n) && n > 0) } : x)) })} />
              <button type="button" className="btn small ghost" onClick={() => set({ ...r, forms: r.forms.filter((_, j) => j !== k) })}>Remove</button>
            </div>
          ))}
          <button type="button" className="btn small" onClick={() => {
            const free = meta.stock_forms.find((sf) => !r.forms.some((f) => f.form === sf)) ?? meta.stock_forms[0];
            set({ ...r, forms: [...r.forms, { form: free, sizes_mm: [] }] });
          }}>Add form</button>
        </div>
      </Field>
    </div>
  );

  return (
    <div className="shop-sec">
      <SectionHead title="Materials" sub={<>{shownMats.length}{shownMats.length !== rows.length ? ` of ${rows.length}` : ""} materials{ctx.filter.project && ctx.filter.onlyUsed ? ` used by ${ctx.filter.project}` : ""}. A part's material matches by code, name or alias (case, spacing and word order ignored).</>}>
        <CsvTools sheet="materials" version={ctx.view.version} disabled={s.dirty} toast={ctx.toast} onImported={props.onImported} />
        <button type="button" className="btn small" onClick={() => setRows([...rows, blankMat()])}>Add material</button>
      </SectionHead>
      <SaveBar dirty={s.dirty} busy={s.busy} stale={s.stale} what="materials" onSave={s.save} onDiscard={s.discard} onReload={s.reload} />
      {props.focus?.add && target && rows.some((r) => r.code === target.row) && !origMats.some((m) => m.code === target.row) && (
        <div className="prefill-note">Pre-filled from the draft: check the numbers, then Save.</div>
      )}
      <ProblemList problems={s.problems} onPick={(p) => setPick({ row: p.row ?? "", field: p.field })} />
      <RowTable rows={shownMats.map((x) => x.row)} orig={origMats} cols={cols} rowId={(r) => r.code} problems={probs}
        onChange={(prev, next) => setRows(rows.map((x) => (x === prev ? next : x)))}
        onRemove={(row) => setRows(rows.filter((x) => x !== row))}
        detail={detail} focus={pick ?? target} empty={ctx.filter.project ? `No materials used by ${ctx.filter.project} match.` : "No materials."} />
      <ChangeHistory section="materials" refresh={props.refresh} />
    </div>
  );
}

// ---------------------------------------------------------------- processes and finishes

const blankFinish = (): Finish => ({
  id: "", name: "", keywords: [], work_center_id: "", supplier: null, lead_days: null, cost_basis: "per_part",
  unit_cost: null, minimum_cost: null, carbon_supplier_process_id: null,
});
const blankProc = (): Process => ({ id: "", name: "", carbon_id: null });
const BASIS: Record<string, string> = { per_part: "per part", per_lot: "per lot", per_kg: "per kg", per_m2: "per m²" };

function normalizeFinishes(list: Finish[] | undefined): Finish[] {
  return (Array.isArray(list) ? list : []).map((f) => ({
    ...f,
    keywords: Array.isArray(f.keywords) ? f.keywords : [],
  }));
}

export function FinishesSection(props: { ctx: SectionCtx; focus: Focus | null; refresh: number }) {
  const { ctx } = props;
  const origFinishes = useMemo(() => normalizeFinishes(ctx.view.shop.finishes), [ctx.view.shop.finishes]);
  const origProcs = useMemo(() => (Array.isArray(ctx.view.shop.processes) ? ctx.view.shop.processes : []), [ctx.view.shop.processes]);
  const f = useSection(ctx, "finishes", origFinishes);
  const p = useSection(ctx, "processes", origProcs);
  const wcs = useMemo(() => normalizeWorkCenters(ctx.view.shop.work_centers), [ctx.view.shop.work_centers]);
  const target = useDeepLink(props.focus, f.value, f.setValue, (r) => r.id, blankFinish, ctx.view.version);
  const [pick, setPick] = useState<{ row: string; field?: string | null } | null>(null);
  const wcKind = (id: string) => wcs.find((w) => w.id === id)?.kind;

  const fcols: Col<Finish>[] = useMemo(() => [
    { key: "id", field: "id", label: "ID", width: 104, kind: "text", get: (r) => r.id, set: (r, v) => ({ ...r, id: String(v).trim() }), render: (r) => <b className="num">{r.id || <span className="faint">new</span>}</b> },
    { key: "name", field: "name", label: "Name", width: 130, kind: "text", get: (r) => r.name, set: (r, v) => ({ ...r, name: String(v) }) },
    { key: "usage", label: "Projects", width: 78, kind: "readonly", get: (r) => usageCount(lookupUsage(ctx.filter.usage?.finishes, [r.id, r.name, ...r.keywords]), ctx.filter.project),
      render: (r) => renderUsage(lookupUsage(ctx.filter.usage?.finishes, [r.id, r.name, ...r.keywords]), ctx.filter.project) },
    { key: "keywords", field: "keywords", label: "Finish text", kind: "list", get: (r) => r.keywords.join(", "), set: (r, v) => ({ ...r, keywords: splitList(String(v)) }),
      placeholder: "words that call for it", render: (r) => r.keywords.length ? <span className="alias-list">{r.keywords.map((a) => <span key={a} className="alias">{a}</span>)}</span> : <span className="faint">name only</span> },
    { key: "wc", field: "work_center_id", label: "Work center", width: 112, kind: "select", get: (r) => r.work_center_id, set: (r, v) => ({ ...r, work_center_id: String(v) }),
      options: (r) => [...(r.work_center_id && !wcs.some((w) => w.id === r.work_center_id) ? [{ value: r.work_center_id, label: `${r.work_center_id} (missing)` }] : []), { value: "", label: "Choose…" },
        ...wcs.filter((w) => ["outside", "finish", "deburr", "weld"].includes(w.kind)).map((w) => ({ value: w.id, label: `${w.id} · ${w.name}` }))],
      render: (r) => <span className="num">{r.work_center_id || <span className="faint">none</span>}</span> },
    { key: "where", label: "Where", width: 78, kind: "readonly", get: (r) => wcKind(r.work_center_id) ?? "",
      render: (r) => wcKind(r.work_center_id) === "outside" ? <span className="chip neutral">Outside</span> : wcKind(r.work_center_id) ? <span className="chip accent">In house</span> : <span className="faint">—</span> },
    { key: "supplier", field: "supplier", label: "Supplier", width: 118, kind: "text", get: (r) => r.supplier ?? "", set: (r, v) => ({ ...r, supplier: String(v).trim() || null }),
      render: (r) => r.supplier ?? (wcKind(r.work_center_id) === "outside" ? <span className="warn-text">not set</span> : <span className="faint">—</span>) },
    { key: "lead", field: "lead_days", label: "Lead", unit: "days", width: 60, right: true, kind: "num", optional: true, get: (r) => r.lead_days ?? null, set: (r, v) => ({ ...r, lead_days: v == null ? null : Number(v) }) },
    { key: "basis", field: "cost_basis", label: "Cost basis", width: 90, kind: "select", get: (r) => r.cost_basis, set: (r, v) => ({ ...r, cost_basis: v as Finish["cost_basis"] }),
      options: () => ctx.view.meta.cost_bases.map((b) => ({ value: b, label: BASIS[b] ?? b })), render: (r) => BASIS[r.cost_basis] ?? r.cost_basis },
    { key: "unit", field: "unit_cost", label: "Cost", unit: "$", width: 64, right: true, kind: "num", optional: true, get: (r) => r.unit_cost ?? null, set: (r, v) => ({ ...r, unit_cost: v == null ? null : Number(v) }), render: (r) => money(r.unit_cost ?? null) },
    { key: "min", field: "minimum_cost", label: "Minimum", unit: "$", width: 70, right: true, kind: "num", optional: true, get: (r) => r.minimum_cost ?? null, set: (r, v) => ({ ...r, minimum_cost: v == null ? null : Number(v) }), render: (r) => money(r.minimum_cost ?? null) },
    { key: "carbon", field: "carbon_supplier_process_id", label: `${ctx.erpLabel} supplier process`, width: 130, kind: "text", get: (r) => r.carbon_supplier_process_id ?? "",
      set: (r, v) => ({ ...r, carbon_supplier_process_id: String(v).trim() || null }), render: (r) => r.carbon_supplier_process_id ? <span className="num">{r.carbon_supplier_process_id}</span> : <span className="faint">mapping file</span> },
  ], [wcs, ctx.view.meta.cost_bases, ctx.erpLabel, ctx.filter.usage, ctx.filter.project]);

  const shownFinishes = useMemo(() => filterShopRows(f.value, {
    project: ctx.filter.project, onlyUsed: ctx.filter.onlyUsed, q: ctx.filter.q, sort: ctx.filter.sort,
    usage: ctx.filter.usage?.finishes,
    getKeys: (r) => [r.id, r.name, ...r.keywords], getName: (r) => r.id || r.name,
    getSearchText: (r) => `${r.id} ${r.name} ${r.keywords.join(" ")} ${r.work_center_id} ${r.supplier ?? ""}`,
  }), [f.value, ctx.filter]);

  const shownProcs = useMemo(() => filterShopRows(p.value, {
    project: ctx.filter.project, onlyUsed: false, q: ctx.filter.q, sort: ctx.filter.sort === "name" ? "name" : "default",
    usage: undefined,
    getKeys: (r) => [r.id], getName: (r) => r.id || r.name,
    getSearchText: (r) => `${r.id} ${r.name} ${wcs.filter((w) => w.process_id === r.id).map((w) => w.id).join(" ")}`,
  }), [p.value, ctx.filter, wcs]);

  const pcols: Col<Process>[] = useMemo(() => [
    { key: "id", field: "id", label: "ID", width: 130, kind: "text", get: (r) => r.id, set: (r, v) => ({ ...r, id: String(v).trim() }), render: (r) => <b className="num">{r.id || <span className="faint">new</span>}</b> },
    { key: "name", field: "name", label: "Name", kind: "text", get: (r) => r.name, set: (r, v) => ({ ...r, name: String(v) }) },
    { key: "used", label: "Run at", kind: "readonly", get: (r) => wcs.filter((w) => w.process_id === r.id).map((w) => w.id).join(", "),
      render: (r) => { const u = wcs.filter((w) => w.process_id === r.id).map((w) => w.id); return u.length ? <span className="num">{u.join(", ")}</span> : <span className="faint">no work center</span>; } },
    { key: "carbon", field: "carbon_id", label: `${ctx.erpLabel} process`, width: 150, kind: "text", get: (r) => r.carbon_id ?? "", set: (r, v) => ({ ...r, carbon_id: String(v).trim() || null }),
      render: (r) => r.carbon_id ? <span className="num">{r.carbon_id}</span> : <span className="faint">mapping file</span> },
  ], [wcs, ctx.erpLabel]);

  return (
    <div className="shop-sec">
      <SectionHead title="Finishes and outside processing" sub={`A finish is routed when the part's finish text names it. Outside rows carry the supplier terms the ${ctx.erpLabel} release sends.`}>
        <button type="button" className="btn small" onClick={() => f.setValue([...f.value, blankFinish()])}>Add finish</button>
      </SectionHead>
      <SaveBar dirty={f.dirty} busy={f.busy} stale={f.stale} what="finishes" onSave={f.save} onDiscard={f.discard} onReload={f.reload} />
      {props.focus?.add && target && !origFinishes.some((x) => x.id === target.row) && f.value.some((x) => x.id === target.row) && (
        <div className="prefill-note">Pre-filled from the draft: pick the work center and the supplier terms, then Save.</div>
      )}
      <ProblemList problems={f.problems} onPick={(x) => setPick({ row: x.row ?? "", field: x.field })} />
      <RowTable rows={shownFinishes.map((x) => x.row)} orig={origFinishes} cols={fcols} rowId={(r) => r.id} problems={problemMap(f.problems)}
        onChange={(prev, next) => f.setValue(f.value.map((x) => (x === prev ? next : x)))}
        onRemove={(row) => f.setValue(f.value.filter((x) => x !== row))}
        focus={pick ?? target} empty={ctx.filter.project ? `No finishes used by ${ctx.filter.project} match.` : "No finishes."} />
      <ChangeHistory section="finishes" refresh={props.refresh} />

      <SectionHead title="Processes" sub="What each work center runs. Work centers of one process must be of one kind.">
        <button type="button" className="btn small" onClick={() => p.setValue([...p.value, blankProc()])}>Add process</button>
      </SectionHead>
      <SaveBar dirty={p.dirty} busy={p.busy} stale={p.stale} what="processes" onSave={p.save} onDiscard={p.discard} onReload={p.reload} />
      <ProblemList problems={p.problems} />
      <RowTable rows={shownProcs.map((x) => x.row)} orig={origProcs} cols={pcols} rowId={(r) => r.id} problems={problemMap(p.problems)}
        onChange={(prev, next) => p.setValue(p.value.map((x) => (x === prev ? next : x)))}
        onRemove={(row) => p.setValue(p.value.filter((x) => x !== row))} />
      <ChangeHistory section="processes" refresh={props.refresh} />
    </div>
  );
}

export type { ShopView };

// ---------------------------------------------------------------- tools

const TOOL_KIND: Record<string, string> = {
  spot: "Spot drill", drill: "Drill", tap: "Tap", cbore: "Counterbore", em: "End mill", rough_em: "Roughing end mill",
  finish_em: "Finishing end mill", face_mill: "Face mill", chamfer_mill: "Chamfer mill", ball_em: "Ball end mill",
  turn_rough: "Turning, rough", turn_finish: "Turning, finish",
};
const SIZED_TOOLS = ["drill", "tap", "cbore", "em"];
const blankTool = (): ShopTool => ({ id: "", name: "", kind: "drill", diameter_mm: null, carbon_item: null });

export function ToolsSection(props: { ctx: SectionCtx; focus: Focus | null; refresh: number }) {
  const { ctx } = props;
  const origTools = useMemo(() => (Array.isArray(ctx.view.shop.tools) ? ctx.view.shop.tools : []), [ctx.view.shop.tools]);
  const t = useSection(ctx, "tools", origTools);
  const target = useDeepLink(props.focus, t.value, t.setValue, (r) => r.id, blankTool, ctx.view.version);
  const [pick, setPick] = useState<{ row: string; field?: string | null } | null>(null);
  const kinds = ctx.view.meta.tool_kinds ?? Object.keys(TOOL_KIND);

  const cols: Col<ShopTool>[] = useMemo(() => [
    { key: "id", field: "id", label: "ID", width: 110, kind: "text", get: (r) => r.id, set: (r, v) => ({ ...r, id: String(v).trim() }), render: (r) => <b className="num">{r.id || <span className="faint">new</span>}</b> },
    { key: "name", field: "name", label: "Name", kind: "text", get: (r) => r.name, set: (r, v) => ({ ...r, name: String(v) }) },
    { key: "kind", field: "kind", label: "Kind", width: 150, kind: "select", get: (r) => r.kind, set: (r, v) => ({ ...r, kind: String(v) }),
      options: () => kinds.map((k) => ({ value: k, label: TOOL_KIND[k] ?? k })), render: (r) => TOOL_KIND[r.kind] ?? r.kind },
    { key: "dia", field: "diameter_mm", label: "Diameter", unit: "mm", width: 76, right: true, kind: "num", optional: true,
      get: (r) => r.diameter_mm ?? null, set: (r, v) => ({ ...r, diameter_mm: v == null ? null : Number(v) }),
      render: (r) => r.diameter_mm != null ? <span className="num">{r.kind === "tap" ? `M${r.diameter_mm}` : r.diameter_mm}</span> : SIZED_TOOLS.includes(r.kind) ? <span className="warn-text">needed</span> : <span className="faint">any</span> },
    { key: "carbon", field: "carbon_item", label: `${ctx.erpLabel} tool item`, width: 150, kind: "text", get: (r) => r.carbon_item ?? "",
      set: (r, v) => ({ ...r, carbon_item: String(v).trim() || null }),
      render: (r) => r.carbon_item ? <span className="num">{r.carbon_item}</span> : <span className="faint">mapping file</span> },
  ], [kinds, ctx.erpLabel]);

  const shownTools = useMemo(() => filterShopRows(t.value, {
    project: ctx.filter.project, onlyUsed: false, q: ctx.filter.q, sort: ctx.filter.sort === "name" ? "name" : "default",
    usage: undefined,
    getKeys: (r) => [r.id], getName: (r) => r.id || r.name,
    getSearchText: (r) => `${r.id} ${r.name} ${r.kind} ${r.carbon_item ?? ""}`,
  }), [t.value, ctx.filter]);

  return (
    <div className="shop-sec">
      <SectionHead title="Tools" sub={`Cutting tools the planner can name. A release lists each operation's tools in ${ctx.erpLabel} by these rows' tool items; a tool with no item is flagged, never invented.`}>
        <button type="button" className="btn small" onClick={() => t.setValue([...t.value, blankTool()])}>Add tool</button>
      </SectionHead>
      <SaveBar dirty={t.dirty} busy={t.busy} stale={t.stale} what="tools" onSave={t.save} onDiscard={t.discard} onReload={t.reload} />
      <ProblemList problems={t.problems} onPick={(x) => setPick({ row: x.row ?? "", field: x.field })} />
      <RowTable rows={shownTools.map((x) => x.row)} orig={origTools} cols={cols} rowId={(r) => r.id} problems={problemMap(t.problems)}
        onChange={(prev, next) => t.setValue(t.value.map((x) => (x === prev ? next : x)))}
        onRemove={(row) => t.setValue(t.value.filter((x) => x !== row))}
        focus={pick ?? target} />
      <ChangeHistory section="tools" refresh={props.refresh} />
    </div>
  );
}
