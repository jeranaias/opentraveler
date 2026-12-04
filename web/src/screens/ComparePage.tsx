import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api";
import type { ComparePartDiff, CompareResult } from "../types";

type ChangeFilter = "all" | "added" | "removed" | "changed";

function fmtSigned(n: number | null | undefined, digits: number, suffix = ""): string {
  if (n == null || Number.isNaN(n)) return "—";
  const sign = n > 0 ? "+" : "";
  return `${sign}${n.toFixed(digits)}${suffix}`;
}

export function ComparePage(props: { initialData?: CompareResult | null }) {
  const [projects, setProjects] = useState<string[]>([]);
  const [baseProject, setBaseProject] = useState("");
  const [targetProject, setTargetProject] = useState("");
  const [baseRev, setBaseRev] = useState("");
  const [targetRev, setTargetRev] = useState("");
  const [changeFilter, setChangeFilter] = useState<ChangeFilter>("all");
  const [data, setData] = useState<CompareResult | null>(props.initialData ?? null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const runCompare = useCallback(async (opts: { base_project?: string; target_project?: string; base_rev?: string; target_rev?: string }) => {
    setBusy(true);
    setErr(null);
    try {
      const res = await (await api()).compare(opts);
      setData(res);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    if (props.initialData) return;
    let off = false;
    void (async () => {
      try {
        const s = await (await api()).summary();
        if (off) return;
        setProjects(s.projects);
        const bp = s.projects[0] ?? "";
        const tp = s.projects[1] ?? s.projects[0] ?? "";
        setBaseProject(bp);
        setTargetProject(tp);
        await runCompare({ base_project: bp || undefined, target_project: tp || undefined });
      } catch {
        if (!off) await runCompare({});
      }
    })();
    return () => { off = true; };
  }, [props.initialData, runCompare]);

  const parts = useMemo<ComparePartDiff[]>(() => {
    if (!data) return [];
    if (changeFilter === "all") return data.parts;
    return data.parts.filter((p) => p.change === changeFilter);
  }, [data, changeFilter]);

  return (
    <div className="page compare-page">
      <div className="page-head">
        <div className="ph-title">
          <h1>Revision Compare</h1>
          <span className="muted">Deterministic part, mass, drawing and assembly gate diff between two projects or revisions.</span>
        </div>
        {data && (
          <div className="stats">
            <div className="stat ok"><span className="v num">+{data.summary.added}</span><span className="l">Added</span></div>
            <div className="stat warn"><span className="v num">{data.summary.changed}</span><span className="l">Changed</span></div>
            <div className="stat"><span className="v num">−{data.summary.removed}</span><span className="l">Removed</span></div>
            <div className="stat accent"><span className="v num">{fmtSigned(data.summary.mass_delta_kg, 3, " kg")}</span><span className="l">Mass delta</span></div>
          </div>
        )}
      </div>

      <form className="toolbar compare-bar" onSubmit={(e) => {
        e.preventDefault();
        void runCompare({
          base_project: baseProject || undefined,
          target_project: targetProject || undefined,
          base_rev: baseRev.trim() || undefined,
          target_rev: targetRev.trim() || undefined,
        });
      }}>
        {projects.length > 0 ? (
          <>
            <label className="cmp-field">
              <span>Base project</span>
              <select className="select" value={baseProject} onChange={(e) => setBaseProject(e.target.value)}>
                <option value="">Any</option>
                {projects.map((p) => <option key={p} value={p}>{p}</option>)}
              </select>
            </label>
            <label className="cmp-field">
              <span>Target project</span>
              <select className="select" value={targetProject} onChange={(e) => setTargetProject(e.target.value)}>
                <option value="">Any</option>
                {projects.map((p) => <option key={p} value={p}>{p}</option>)}
              </select>
            </label>
          </>
        ) : null}
        <label className="cmp-field">
          <span>Base rev</span>
          <input className="reason-in" style={{ width: 96 }} value={baseRev} placeholder="e.g. A" onChange={(e) => setBaseRev(e.target.value)} />
        </label>
        <label className="cmp-field">
          <span>Target rev</span>
          <input className="reason-in" style={{ width: 96 }} value={targetRev} placeholder="e.g. B" onChange={(e) => setTargetRev(e.target.value)} />
        </label>
        <button className="btn primary" type="submit" disabled={busy}>{busy ? "Comparing…" : "Compare"}</button>
        <div className="spacer" />
        <div className="seg small" role="tablist" aria-label="Filter diff changes">
          {(["all", "added", "changed", "removed"] as ChangeFilter[]).map((k) => (
            <button key={k} type="button" role="tab" aria-selected={changeFilter === k}
              className={changeFilter === k ? "on" : ""} onClick={() => setChangeFilter(k)}>
              {k === "all" ? "All" : k[0].toUpperCase() + k.slice(1)}
            </button>
          ))}
        </div>
      </form>

      {err && <div className="err-box">Could not compare revisions: {err}</div>}
      {!data && !err && <div className="empty">Loading comparison…</div>}

      {data?.assembly && (
        <section className="card cmp-asm" aria-label="Assembly delta">
          <div className="cmp-asm-h">
            <b>Assembly delta{data.assembly.root ? `: ${data.assembly.root}` : ""}</b>
            <span className="faint">{data.base_label} → {data.target_label}</span>
          </div>
          <div className="cmp-asm-grid">
            <div><span className="faint">Mass delta</span><b className="num">{fmtSigned(data.assembly.mass_delta_kg, 3, " kg")}</b></div>
            <div><span className="faint">Clash delta (ASM-09)</span><b className="num">{fmtSigned(data.assembly.clash_delta, 0)}</b></div>
            <div><span className="faint">Path delta (ASM-10)</span><b className="num">{fmtSigned(data.assembly.path_delta, 0)}</b></div>
            <div><span className="faint">DFA delta</span><b className="num">{fmtSigned(data.assembly.dfa_delta, 0)}</b></div>
          </div>
          {data.assembly.gates_changed && data.assembly.gates_changed.length > 0 && (
            <div className="cmp-gates">
              {data.assembly.gates_changed.map((g) => (
                <span key={g.gate} className="chip neutral">{g.gate}: {g.base} → {g.target}</span>
              ))}
            </div>
          )}
        </section>
      )}

      {data && (
        parts.length === 0 ? (
          <div className="empty">No part differences between {data.base_label} and {data.target_label}.</div>
        ) : (
          <div className="card ops-table">
            <table className="grid">
              <thead>
                <tr>
                  <th style={{ width: 92 }}>Change</th>
                  <th style={{ width: "22%" }}>Part number</th>
                  <th style={{ width: 130 }}>Revision</th>
                  <th style={{ width: 130 }}>Family</th>
                  <th className="r" style={{ width: 110 }}>Mass delta</th>
                  <th className="r" style={{ width: 110 }}>Cost delta</th>
                  <th style={{ width: 130 }}>Drawing</th>
                  <th>Changed fields</th>
                </tr>
              </thead>
              <tbody>
                {parts.map((p) => (
                  <tr key={`${p.change}-${p.part_number}`}>
                    <td><span className={`chip ${p.change === "added" ? "ok" : p.change === "removed" ? "err" : "warn"}`}>{p.change}</span></td>
                    <td className="num"><b>{p.part_number}</b></td>
                    <td className="num">{p.base_revision ?? "—"} → {p.target_revision ?? "—"}</td>
                    <td>{p.target_family ?? p.base_family ?? "—"}</td>
                    <td className="r num">{fmtSigned(p.mass_delta_kg, 4, " kg")}</td>
                    <td className="r num">{fmtSigned(p.cost_delta, 2)}</td>
                    <td>
                      {p.target_drawing_ok == null ? <span className="faint">—</span>
                        : p.target_drawing_ok ? <span className="chip ok">Pass</span>
                          : <span className="chip err">Fail</span>}
                    </td>
                    <td className="faint">{(p.fields_changed ?? []).join(", ") || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )
      )}
    </div>
  );
}
