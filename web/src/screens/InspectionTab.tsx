import { useEffect, useMemo, useRef } from "react";
import { lineDecision } from "../decide";
import { mergesFor } from "../flags";
import { MergePanel } from "../components/Review";
import { FlagShopFixes } from "../components/ShopFixLink";
import type { Characteristic, CharacteristicPatch, Draft, Merge } from "../types";
import { ConfidenceChip } from "../components/Chips";
import { ReviewTable, type ColSpec } from "../components/ReviewTable";
import { fmt, fmtSampling, fmtTol } from "../format";
import { KIND_LABEL, kindColor, kindLabel } from "../setups";

export const charKey = (c: Characteristic) => `char:${c.id}`;

/** Which characteristics the table shows. */
export type CharFilter = "all" | "decide" | "general";

const SOURCE_LABEL: Record<string, string> = {
  pmi: "PMI", drawing: "print", engineer: "engineer", general: "general", default: "default",
};

function unitSuffix(u?: string | null): string {
  if (!u || u === "mm") return "";
  if (u === "deg") return "°";
  if (u === "kg" || u === "ea" || u === "in" || u === "min" || u === "hr") return ` ${u}`;
  return ` ${u}`;
}

function fmtTolCell(v: number, unit?: string | null): string {
  if (!Number.isFinite(v)) return "—";
  if (unit === "kg") return fmt(v, 4);
  const raw = fmt(v, 4);
  // keep at least 2 decimal places unless trailing zeros past 2 decimals
  return raw.replace(/(\.\d{2,}?)0+$/, "$1");
}

/** Tolerance zone: band from −minus to +plus around the nominal tick; tighter zones read warmer. */
function TolZone(props: { plus: number; minus: number; unit?: string }) {
  const { unit } = props;
  const pOk = Number.isFinite(props.plus) && props.plus >= 0;
  const mOk = Number.isFinite(props.minus) && props.minus >= 0;
  if (!pOk && !mOk) return <span className="faint">—</span>;
  const plus = pOk ? props.plus : 0;
  const minus = mOk ? props.minus : 0;
  const span = Math.max(plus, minus, 1e-6) * 1.35;
  const W = 64, cx = W / 2;
  const x = (v: number) => cx + (v / span) * (W / 2 - 3);
  const total = plus + minus;
  const tone = total <= 0.03 ? "tight" : total <= 0.1 ? "mid" : "wide";
  const dec = unit === "kg" ? 4 : 3;
  return (
    <span className={`tolzone ${tone}`} title={`${fmtTol(plus, minus, dec, unit)} (zone ${total.toFixed(dec)})`}>
      <svg width={W} height={16} viewBox={`0 0 ${W} 16`} aria-hidden="true">
        <line x1={2} x2={W - 2} y1={8} y2={8} className="ax" />
        <rect x={x(-minus)} y={3.5} width={Math.max(1.5, x(plus) - x(-minus))} height={9} rx={2} className="zb" />
        <line x1={cx} x2={cx} y1={1} y2={15} className="nom" />
      </svg>
    </span>
  );
}

const GAUGES = ["caliper", "micrometer", "depth micrometer", "pin gauge", "bore gauge", "height gauge", "thread gauge", "CMM", "visual"];

export function InspectionTab(props: {
  draft: Draft;
  selectedKey: string | null;
  onSelect: (key: string) => void;
  editingKey: string | null;
  onEditingChange: (key: string | null) => void;
  expanded: Set<string>;
  onToggleExpand: (key: string) => void;
  onPatch: (id: string, patch: CharacteristicPatch) => Promise<boolean> | Promise<void>;
  onAccept: (key: string) => void;
  onResolve: (key: string, patch: Record<string, unknown>) => void;
  hoveredKey: string | null;
  onHover: (key: string | null) => void;
  locked: boolean;
  filter?: CharFilter;
  onFilter?: (f: CharFilter) => void;
}) {
  const { draft, expanded, onToggleExpand, locked } = props;
  // the pill menu's actions, read at click time so the columns (and the table) stay stable
  const act = useRef(props);
  useEffect(() => { act.current = props; });
  const all = draft.inspection.characteristics;
  const mergesByChar = useMemo(() => {
    const m = new Map<string, Merge[]>();
    for (const c of all) {
      const k = charKey(c);
      m.set(k, mergesFor(draft, k));
    }
    return m;
  }, [draft, all]);
  const decide = all.filter((c) => !c.confidence.ready || (mergesByChar.get(charKey(c))?.length ?? 0) > 0);
  const general = all.filter((c) => c.source === "general");
  const filter = props.filter ?? "all";
  const chars = filter === "decide" ? decide : filter === "general" ? general : all;
  const balloons = useMemo(() => {
    const m = new Map<string, number>();
    for (const d of draft.drawing.dimensions) if (d.characteristic_id && d.balloon != null) m.set(d.characteristic_id, d.balloon);
    return m;
  }, [draft.drawing.dimensions]);
  const opOptions = useMemo(
    () => [{ value: "", label: "—" }, ...draft.routing.operations.map((o) => ({ value: String(o.seq), label: `${o.seq} ${o.work_center_id}` }))],
    [draft.routing.operations],
  );
  const features = useMemo(() => new Map(draft.geometry.features.map((f) => [f.id, f])), [draft.geometry.features]);
  const gaugeOptions = useMemo(() => {
    const seen = new Set([...GAUGES, ...all.map((c) => c.gauge)]);
    return [...seen].map((g) => ({ value: g, label: g }));
  }, [all]);
  const commonUnit = useMemo(() => {
    const units = new Set(all.map((c) => c.unit || "mm"));
    return units.size === 1 ? [...units][0] : undefined;
  }, [all]);

  const columns = useMemo<ColSpec<Characteristic>[]>(() => [
    {
      id: "balloon", header: "#", width: 44, get: (c) => balloons.get(c.id),
      render: (c) => <span className={`balloon-badge${c.critical ? " cc" : ""}`} title={c.id}>{balloons.get(c.id) ?? "—"}</span>,
    },
    {
      id: "description", header: "Characteristic", get: (c) => c.description,
      render: (c) => {
        const f = c.feature_id ? features.get(c.feature_id) : null;
        return (
          <div className="opcell">
            <div className="op-desc one">{c.label ?? c.description}{c.critical && <span className="cc-tag" title="Critical characteristic">CC</span>}</div>
            <div className="op-meta">
              <span className="num faint">{c.id}</span>
              {f && <span className="kind" style={{ ["--c" as string]: kindColor(f.kind) }}><i />{f.id} {KIND_LABEL[f.kind] ?? kindLabel(f.kind)}</span>}
              {!f && <span className="faint">whole part</span>}

            </div>
          </div>
        );
      },
      edit: locked ? undefined : { type: "text" },
    },
    {
      id: "zone", header: "Zone", width: 74, title: "Tolerance zone around nominal (scaled per row)", get: () => null,
      render: (c) => (
        <span className="zonecell">
          <TolZone plus={c.plus} minus={c.minus} unit={c.unit} />
          {c.source && c.source !== "default" && (
            <span className={`src-tag ${c.source}`} title={c.source === "general" ? "Tolerance from the general tolerance block: covered by one draft confirmation" : `Tolerance from ${SOURCE_LABEL[c.source] ?? c.source}`}>
              {SOURCE_LABEL[c.source] ?? c.source}
            </span>
          )}
        </span>
      ),
    },
    {
      id: "nominal", header: "Nominal", unit: commonUnit, align: "r", width: 92, get: (c) => c.nominal,
      render: (c) => {
        const d = c.unit === "kg" ? 4 : c.unit === "deg" ? 1 : c.unit === "in" ? 3 : 2;
        return <span className="num">{fmt(c.nominal, d)}{commonUnit ? unitSuffix(c.unit) : ` ${c.unit || "mm"}`.replace(" deg", "°")}</span>;
      },
      edit: locked ? undefined : { type: "number" },
    },
    {
      id: "plus", header: "+", align: "r", width: 64, title: "Upper tolerance", get: (c) => c.plus,
      render: (c) => <span className="num" title={fmtTol(c.plus, c.minus, c.unit === "kg" ? 4 : 3, c.unit)}>{fmtTolCell(c.plus, c.unit)}</span>,
      edit: locked ? undefined : { type: "number", min: 0 },
    },
    {
      id: "minus", header: "−", align: "r", width: 64, title: "Lower tolerance (positive number, applied as nominal − minus)", get: (c) => c.minus,
      render: (c) => <span className="num" title={fmtTol(c.plus, c.minus, c.unit === "kg" ? 4 : 3, c.unit)}>{fmtTolCell(c.minus, c.unit)}</span>,
      edit: locked ? undefined : { type: "number", min: 0 },
    },
    {
      id: "gauge", header: "Gauge", width: 100, get: (c) => c.gauge, render: (c) => c.gauge,
      edit: locked ? undefined : { type: "select", options: gaugeOptions },
    },
    {
      id: "sampling", header: "Sampling", width: 96, get: (c) => c.sampling, render: (c) => fmtSampling(c.sampling),
      edit: locked ? undefined : { type: "sampling" },
    },
    {
      id: "operation_seq", header: "Op", width: 58, get: (c) => (c.operation_seq == null ? "" : String(c.operation_seq)),
      render: (c) => <span className="num">{c.operation_seq ?? "—"}</span>,
      edit: locked ? undefined : { type: "select", options: opOptions, numeric: true },
    },
    {
      id: "conf", header: "Status", width: 114, get: (c) => c.confidence.ready,
      render: (c) => (
        <ConfidenceChip c={c.confidence} expanded={expanded.has(charKey(c))} onToggle={() => onToggleExpand(charKey(c))} locked={locked}
          onConfirm={() => { act.current.onSelect(charKey(c)); act.current.onAccept(charKey(c)); }}
          onEdit={() => { act.current.onSelect(charKey(c)); act.current.onEditingChange(charKey(c)); }} />
      ),
    },
  ], [balloons, gaugeOptions, opOptions, expanded, onToggleExpand, locked, features, commonUnit]);

  const showSeg = !!props.onFilter && (decide.length > 0 || general.length > 0);

  return (
    <>
      <div className="tabbody">
        {showSeg && (
          <div className="filterbar">
            <div className="seg small" role="group" aria-label="Show characteristics">
              <button className={filter === "all" ? "on" : ""} onClick={() => props.onFilter!("all")}>All <span className="n">{all.length}</span></button>
              <button className={filter === "decide" ? "on" : ""} disabled={!decide.length} onClick={() => props.onFilter!("decide")}>Need a decision <span className="n">{decide.length}</span></button>
              {general.length > 0 && (
                <button className={filter === "general" ? "on" : ""} onClick={() => props.onFilter!("general")}>General tolerance <span className="n">{general.length}</span></button>
              )}
            </div>
            {filter === "general" && <span className="faint">General tolerance block applies to {general.length} line{general.length > 1 ? "s" : ""}: one confirmation at approval covers them.</span>}
          </div>
        )}
        <ReviewTable
          rows={chars}
          rowKey={charKey}
          columns={columns}
          selectedKey={props.selectedKey}
          onSelect={props.onSelect}
          editingKey={props.editingKey}
          onEditingChange={props.onEditingChange}
          onCommit={async (c, patch) => {
            const p = { ...patch } as CharacteristicPatch & Record<string, unknown>;
            if ("operation_seq" in p) {
              const raw = p.operation_seq;
              const s = raw == null ? "" : String(raw).trim();
              if (s === "") {
                p.operation_seq = null;
              } else {
                const n = Number(s);
                if (!Number.isFinite(n)) throw new Error("Invalid operation sequence");
                p.operation_seq = n;
              }
            }
            const ok = await props.onPatch(c.id, p);
            if (ok === false) throw new Error("Save failed");
          }}
          flagged={(c) => !c.confidence.ready || (mergesByChar.get(charKey(c))?.length ?? 0) > 0}
          expanded={expanded}
          hoveredKey={props.hoveredKey}
          onHover={props.onHover}
          empty={filter === "decide" ? "Nothing to decide here." : filter === "general" ? "No lines on the general tolerance block." : "No characteristics."}
          detail={(c) => {
            const rowMerges = mergesByChar.get(charKey(c)) ?? [];
            const limDec = c.unit === "kg" ? 4 : 3;
            const limUnit = c.unit === "deg" ? "°" : ` ${c.unit || "mm"}`;
            return (
              <div className="detail-grid">
                <MergePanel merges={rowMerges} locked={locked}
                  onResolve={(patch) => props.onResolve(charKey(c), patch)} />
                {!c.confidence.ready && c.confidence.reasons.length > 0 && !rowMerges.length && (
                  <div className="grow flagbox">
                    <div className="dh">Flagged because</div>
                    <ul className="reasons">{c.confidence.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
                    <div className="decide"><span className="dd-k">Decide</span>{lineDecision(c.confidence.reasons)}</div>
                    <FlagShopFixes draft={draft} flagRef={charKey(c)} />
                  </div>
                )}
                <div><div className="dh">Id</div><div className="num">{c.id}</div></div>
                <div><div className="dh">Feature</div><div className="num">{c.feature_id ?? "—"}</div></div>
                <div><div className="dh">Limits</div><div className="num">{fmt(c.nominal - c.minus, limDec)} – {fmt(c.nominal + c.plus, limDec)}{limUnit}</div></div>
                <div><div className="dh">Score</div><div className="num">{c.confidence.score.toFixed(2)}</div></div>
                {!c.confidence.ready && !locked && !rowMerges.length && (
                  <div style={{ alignSelf: "center" }}>
                    <button className="btn small" onClick={(e) => { e.stopPropagation(); props.onAccept(charKey(c)); }}>
                      Confirm as drafted <kbd>a</kbd>
                    </button>
                  </div>
                )}
              </div>
            );
          }}
        />
      </div>
      <div className="tabfoot">
        <span><b className="num">{all.length}</b> characteristics</span>
        <span><b className="num">{all.filter((c) => c.critical).length}</b> critical</span>
        <span>{draft.geometry.has_pmi ? "Tolerances from PMI where present" : "No PMI in model; tolerances from the print or the general tolerance block"}</span>
      </div>
    </>
  );
}
