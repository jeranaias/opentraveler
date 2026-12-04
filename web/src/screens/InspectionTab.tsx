import { useMemo, useRef } from "react";
import { lineDecision } from "../decide";
import { mergesFor } from "../flags";
import { MergePanel } from "../components/Review";
import { FlagShopFixes } from "../components/ShopFixLink";
import type { Characteristic, CharacteristicPatch, Draft } from "../types";
import { ConfidenceChip } from "../components/Chips";
import { ReviewTable, type ColSpec } from "../components/ReviewTable";
import { fmt, fmtSampling, fmtTol } from "../format";
import { KIND_LABEL, kindColor } from "../setups";

export const charKey = (c: Characteristic) => `char:${c.id}`;

/** Which characteristics the table shows. */
export type CharFilter = "all" | "decide" | "general";

const SOURCE_LABEL: Record<string, string> = {
  pmi: "PMI", drawing: "print", engineer: "engineer", general: "general", default: "default",
};

/** Tolerance zone: band from −minus to +plus around the nominal tick; tighter zones read warmer. */
function TolZone(props: { plus: number; minus: number; unit?: string }) {
  const { plus, minus, unit } = props;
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
  onPatch: (id: string, patch: CharacteristicPatch) => Promise<void>;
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
  act.current = props;
  const all = draft.inspection.characteristics;
  const decide = all.filter((c) => !c.confidence.ready || mergesFor(draft, charKey(c)).length > 0);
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
    const all = new Set([...GAUGES, ...chars.map((c) => c.gauge)]);
    return [...all].map((g) => ({ value: g, label: g }));
  }, [chars]);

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
              {f && <span className="kind" style={{ ["--c" as string]: kindColor(f.kind) }}><i />{f.id} {KIND_LABEL[f.kind]}</span>}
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
            <span className={`src-tag ${c.source}`} title={c.source === "general" ? "Tolerance from the general tolerance block: covered by one draft confirmation" : `Tolerance from ${SOURCE_LABEL[c.source]}`}>
              {SOURCE_LABEL[c.source]}
            </span>
          )}
        </span>
      ),
    },
    {
      id: "nominal", header: "Nominal", unit: "mm", align: "r", width: 92, get: (c) => c.nominal,
      render: (c) => {
        const d = c.unit === "kg" ? 4 : c.unit === "deg" ? 1 : 2;
        const u = c.unit === "deg" ? "°" : c.unit === "kg" ? " kg" : c.unit === "ea" ? " ea" : "";
        return <span className="num">{fmt(c.nominal, d)}{u}</span>;
      },
      edit: locked ? undefined : { type: "number" },
    },
    {
      id: "plus", header: "+", align: "r", width: 64, title: "Upper tolerance", get: (c) => c.plus,
      render: (c) => <span className="num">{c.unit === "kg" ? fmt(c.plus, 4) : fmt(c.plus, 3).replace(/0$/, "")}</span>, edit: locked ? undefined : { type: "number" },
    },
    {
      id: "minus", header: "−", align: "r", width: 64, title: "Lower tolerance (positive number, applied as nominal − minus)", get: (c) => c.minus,
      render: (c) => <span className="num" title={fmtTol(c.plus, c.minus, c.unit === "kg" ? 4 : 3, c.unit)}>{c.unit === "kg" ? fmt(c.minus, 4) : fmt(c.minus, 3).replace(/0$/, "")}</span>,
      edit: locked ? undefined : { type: "number" },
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
  ], [balloons, gaugeOptions, opOptions, expanded, onToggleExpand, locked, features]);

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
          onCommit={(c, patch) => {
            const p = { ...patch } as CharacteristicPatch & Record<string, unknown>;
            if ("operation_seq" in p) p.operation_seq = p.operation_seq == null ? null : Number(p.operation_seq);
            return props.onPatch(c.id, p);
          }}
          flagged={(c) => !c.confidence.ready || mergesFor(draft, charKey(c)).length > 0}
          expanded={expanded}
          hoveredKey={props.hoveredKey}
          onHover={props.onHover}
          empty={filter === "decide" ? "Nothing to decide here." : filter === "general" ? "No lines on the general tolerance block." : "No characteristics."}
          detail={(c) => (
            <div className="detail-grid">
              <MergePanel merges={mergesFor(draft, charKey(c))} locked={locked}
                onResolve={(patch) => props.onResolve(charKey(c), patch)} />
              {!c.confidence.ready && c.confidence.reasons.length > 0 && !mergesFor(draft, charKey(c)).length && (
                <div className="grow flagbox">
                  <div className="dh">Flagged because</div>
                  <ul className="reasons">{c.confidence.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
                  <div className="decide"><span className="dd-k">Decide</span>{lineDecision(c.confidence.reasons)}</div>
                  <FlagShopFixes draft={draft} flagRef={charKey(c)} />
                </div>
              )}
              <div><div className="dh">Id</div><div className="num">{c.id}</div></div>
              <div><div className="dh">Feature</div><div className="num">{c.feature_id ?? "—"}</div></div>
              <div><div className="dh">Limits</div><div className="num">{fmt(c.nominal - c.minus, c.unit === "kg" ? 4 : 3)} – {fmt(c.nominal + c.plus, c.unit === "kg" ? 4 : 3)}{c.unit === "kg" ? " kg" : ""}</div></div>
              <div><div className="dh">Score</div><div className="num">{c.confidence.score.toFixed(2)}</div></div>
              {!c.confidence.ready && !locked && !mergesFor(draft, charKey(c)).length && (
                <div style={{ alignSelf: "center" }}>
                  <button className="btn small" onClick={(e) => { e.stopPropagation(); props.onAccept(charKey(c)); }}>
                    Confirm as drafted <kbd>a</kbd>
                  </button>
                </div>
              )}
            </div>
          )}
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
