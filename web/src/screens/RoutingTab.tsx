import { useEffect, useMemo, useRef } from "react";
import { mergesFor } from "../flags";
import { lineDecision } from "../decide";
import { MergePanel } from "../components/Review";
import type { Draft, Merge, Operation, OperationPatch } from "../types";
import { Breakdown, ConfidenceChip, Estimates, RangeBar, ScoreRing, estimateSet, physicsBreakdown } from "../components/Chips";
import { ReviewTable, type ColSpec } from "../components/ReviewTable";
import { OpTimeline } from "../components/OpTimeline";
import { FlagShopFixes } from "../components/ShopFixLink";
import { fmtMin } from "../format";
import { KIND_LABEL, kindColor, kindLabel, machiningSetups, setupColor, setupOf } from "../setups";

export const opKey = (o: Operation) => `op:${o.seq}`;

/** The per-part time the run estimates describe: machine time, or labor run for manual ops. */
const perPart = (o: Operation) => (o.machine_min_per_part > 0 ? o.machine_min_per_part : o.run_min_per_part);

export function RoutingTab(props: {
  draft: Draft;
  selectedKey: string | null;
  onSelect: (key: string) => void;
  editingKey: string | null;
  onEditingChange: (key: string | null) => void;
  expanded: Set<string>;
  onToggleExpand: (key: string) => void;
  onPatch: (seq: number, patch: OperationPatch) => Promise<boolean> | Promise<void>;
  onAccept: (key: string) => void;
  onResolve: (key: string, patch: Record<string, unknown>) => void;
  hoveredKey: string | null;
  onHover: (key: string | null) => void;
  onHoverFeature?: (featureId: string | null) => void;
  shopWorkCenters?: string[];
  locked: boolean;
}) {
  const { draft, expanded, onToggleExpand, locked } = props;
  // the pill menu's actions, read at click time so the columns (and the table) stay stable
  const act = useRef(props);
  useEffect(() => { act.current = props; });
  const ops = draft.routing.operations;
  const mergesByOp = useMemo(() => {
    const m = new Map<string, Merge[]>();
    for (const o of ops) {
      const k = opKey(o);
      m.set(k, mergesFor(draft, k));
    }
    return m;
  }, [draft, ops]);
  const wcOptions = useMemo(
    () => [...new Set([...(props.shopWorkCenters ?? []), ...ops.map((o) => o.work_center_id)].filter(Boolean))].sort(),
    [ops, props.shopWorkCenters],
  );
  const features = useMemo(() => new Map(draft.geometry.features.map((f) => [f.id, f])), [draft.geometry.features]);
  const setups = useMemo(() => machiningSetups(draft), [draft]);
  const lot = draft.part.quantity != null && Number.isFinite(draft.part.quantity) && draft.part.quantity > 0 ? draft.part.quantity : null;

  const columns = useMemo<ColSpec<Operation>[]>(() => [
    {
      id: "seq", header: "Op", width: 52, get: (o) => o.seq,
      render: (o) => (
        <span className="seqcell">
          <button className={`exp${expanded.has(opKey(o)) ? " open" : ""}`} tabIndex={-1} aria-label="Details"
            onClick={(e) => { e.stopPropagation(); onToggleExpand(opKey(o)); }}>
            <svg width="8" height="8" viewBox="0 0 8 8" aria-hidden="true"><path d="M2.5 1.5L5.5 4l-3 2.5" stroke="currentColor" strokeWidth="1.4" fill="none" strokeLinecap="round" /></svg>
          </button>
          <span className="num seq">{o.seq}</span>
        </span>
      ),
    },
    {
      id: "description", header: "Operation", get: (o) => o.description,
      render: (o) => {
        const g = setupOf(setups, o.seq);
        return (
          <div className="opcell">
            <div className="op-meta">
              <span className="wc num">{o.work_center_id}</span>
              <span className="proc">{o.process_id.replace(/^PRC-/, "").toLowerCase()}</span>
              {g && <span className="setup-tag" style={{ ["--c" as string]: setupColor(g.idx) }}>Setup {g.idx + 1} · {g.axisLabel}</span>}
              {o.feature_ids.length > 0 && <span className="faint">{o.feature_ids.length} feature{o.feature_ids.length > 1 ? "s" : ""}</span>}
            </div>
            <div className={`op-desc${expanded.has(opKey(o)) ? " full" : ""}`} title={o.description}>{o.description}</div>
          </div>
        );
      },
      edit: locked ? undefined : { type: "text" },
      alsoEdit: [{
        id: "work_center_id", header: "Work center", get: (o) => o.work_center_id, render: () => null,
        edit: locked ? undefined : { type: "select", options: wcOptions.map((w) => ({ value: w, label: w })) },
      }],
    },
    {
      id: "setup_min", header: "Setup", unit: "min", align: "r", width: 62, title: "Setup, min", get: (o) => o.setup_min,
      render: (o) => <span className="num">{fmtMin(o.setup_min)}</span>, edit: locked ? undefined : { type: "number", min: 0 },
    },
    {
      id: "run_min_per_part", header: "Run", unit: "min", align: "r", width: 56, title: "Labor run per part, min", get: (o) => o.run_min_per_part,
      render: (o) => <span className="num">{fmtMin(o.run_min_per_part)}</span>, edit: locked ? undefined : { type: "number", min: 0 },
    },
    {
      id: "machine_min_per_part", header: "Mach", unit: "min", align: "r", width: 62, title: "Machine time per part, min", get: (o) => o.machine_min_per_part,
      render: (o) => <span className="num strong">{fmtMin(o.machine_min_per_part)}</span>, edit: locked ? undefined : { type: "number", min: 0 },
    },
    {
      id: "estimates", header: "Estimates", unit: "min", width: 204, title: "Independent time estimates (physics, shop history, nearest past part) against the drafted value",
      get: (o) => o.confidence.estimates,
      render: (o) => <RangeBar s={estimateSet(o.confidence.estimates, "run")} value={perPart(o)} ready={o.confidence.ready} />,
    },
    {
      id: "conf", header: "Status", width: 112, get: (o) => o.confidence.ready,
      render: (o) => (
        <ConfidenceChip c={o.confidence} expanded={expanded.has(opKey(o))} onToggle={() => onToggleExpand(opKey(o))} locked={locked}
          onConfirm={() => { act.current.onSelect(opKey(o)); act.current.onAccept(opKey(o)); }}
          onEdit={() => { act.current.onSelect(opKey(o)); act.current.onEditingChange(opKey(o)); }} />
      ),
    },
  ], [wcOptions, expanded, onToggleExpand, locked, setups]);

  const totals = ops.reduce((a, o) => ({ setup: a.setup + o.setup_min, run: a.run + o.run_min_per_part, mach: a.mach + o.machine_min_per_part }), { setup: 0, run: 0, mach: 0 });

  return (
    <>
      <div className="tabbody">
        <OpTimeline ops={ops} lot={lot} setups={setups}
          selectedKey={props.selectedKey} hoveredKey={props.hoveredKey} onHover={props.onHover} onSelect={props.onSelect} />
        <ReviewTable
          rows={ops}
          rowKey={opKey}
          columns={columns}
          selectedKey={props.selectedKey}
          onSelect={props.onSelect}
          editingKey={props.editingKey}
          onEditingChange={props.onEditingChange}
          onCommit={async (o, patch) => {
            const p = { ...patch } as Record<string, unknown>;
            for (const k of ["setup_min", "run_min_per_part", "machine_min_per_part"]) {
              if (k in p) {
                const v = p[k];
                if (typeof v !== "number" || !Number.isFinite(v) || v < 0) {
                  throw new Error(`${k} must be a non-negative number`);
                }
              }
            }
            const ok = await props.onPatch(o.seq, p as OperationPatch);
            if (ok === false) throw new Error("Save failed");
          }}
          flagged={(o) => !o.confidence.ready || (mergesByOp.get(opKey(o))?.length ?? 0) > 0}
          expanded={expanded}
          hoveredKey={props.hoveredKey}
          onHover={props.onHover}
          empty="No operations."
          detail={(o) => {
            const rowMerges = mergesByOp.get(opKey(o)) ?? [];
            return (
              <div className="detail-grid">
                <MergePanel merges={rowMerges} locked={locked}
                  onResolve={(patch) => props.onResolve(opKey(o), patch)} />
                {!o.confidence.ready && o.confidence.reasons.length > 0 && !rowMerges.length && (
                  <div className="grow flagbox">
                    <div className="dh">Flagged because</div>
                    <ul className="reasons">{o.confidence.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
                    <div className="decide"><span className="dd-k">Decide</span>{lineDecision(o.confidence.reasons)}</div>
                    <FlagShopFixes draft={draft} flagRef={opKey(o)} />
                  </div>
                )}
                <div className="grow">
                  <div className="dh">Features</div>
                  <div className="featchips">
                    {o.feature_ids.length ? o.feature_ids.map((fid) => {
                      const f = features.get(fid);
                      return (
                        <span key={fid} className="fchip" style={{ ["--c" as string]: f ? kindColor(f.kind) : "var(--text-3)" }}
                          onMouseEnter={() => props.onHoverFeature?.(fid)} onMouseLeave={() => props.onHoverFeature?.(null)}>
                          <i /><b className="num">{fid}</b> {f ? (KIND_LABEL[f.kind] ?? kindLabel(f.kind)) : ""}
                          {f?.params?.diameter != null && <span className="num faint"> Ø{f.params.diameter.toFixed(2)}</span>}
                          {f?.params?.depth != null && <span className="num faint"> ↧{f.params.depth.toFixed(1)}</span>}
                        </span>
                      );
                    }) : <span className="faint">No features (whole part)</span>}
                  </div>
                </div>
                <div>
                  <div className="dh">{o.machine_min_per_part > 0 ? "Cycle estimates" : "Run estimates"} <span className="faint">min/part</span></div>
                  <Estimates s={estimateSet(o.confidence.estimates, "run")} drafted={perPart(o)} />
                </div>
                <div>
                  <div className="dh">Setup estimates <span className="faint">min</span></div>
                  <Estimates s={estimateSet(o.confidence.estimates, "setup")} drafted={o.setup_min} />
                </div>
                {physicsBreakdown(o.confidence.estimates).length > 0 && (
                  <div className="grow">
                    <div className="dh">Physics time by step <span className="faint">min/part</span></div>
                    <Breakdown e={o.confidence.estimates} />
                  </div>
                )}
                <div>
                  <div className="dh">Checks</div>
                  <div className="num">{o.inspection_characteristic_ids.join(", ") || "—"}</div>
                </div>
                <div>
                  <div className="dh">Score</div>
                  <ScoreRing score={o.confidence.score} ready={o.confidence.ready} />
                </div>
                {!o.confidence.ready && !locked && !rowMerges.length && (
                  <div style={{ alignSelf: "center" }}>
                    <button className="btn small" onClick={(e) => { e.stopPropagation(); props.onSelect(opKey(o)); props.onAccept(opKey(o)); }}>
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
        <span><b className="num">{ops.length}</b> operations</span>
        <span>Setup <b className="num">{fmtMin(totals.setup)}</b> min</span>
        <span>Run <b className="num">{fmtMin(totals.run)}</b> min/part</span>
        <span>Machine <b className="num">{fmtMin(totals.mach)}</b> min/part</span>
        <span className="spacer" />
        {lot != null ? (
          <span>At lot {lot}: <b className="num">{fmtMin(totals.setup / lot + totals.run)}</b> labor min/part</span>
        ) : <span className="warn-text">Lot size not set</span>}
      </div>
    </>
  );
}
