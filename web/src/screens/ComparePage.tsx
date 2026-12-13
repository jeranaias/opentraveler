import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import { fmtCost } from "../format";
import { readProjectFromUrl } from "../projects";
import type { ComparePartDiff, CompareResult } from "../types";

type ChangeFilter = "all" | "added" | "removed" | "changed";

function fmtSigned(n: number | null | undefined, digits: number, suffix = ""): string {
  if (n == null || !Number.isFinite(n)) return "—";
  const sign = n > 0 ? "+" : "";
  return `${sign}${n.toFixed(digits)}${suffix}`;
}

export function ComparePage(props: { initialData?: CompareResult | null; project?: string }) {
  const [projects, setProjects] = useState<string[]>([]);
  const [baseProject, setBaseProject] = useState("");
  const [targetProject, setTargetProject] = useState("");
  const [baseRev, setBaseRev] = useState("");
  const [targetRev, setTargetRev] = useState("");
  const [changeFilter, setChangeFilter] = useState<ChangeFilter>("all");
  const [data, setData] = useState<CompareResult | null>(props.initialData ?? null);
  const [stale, setStale] = useState(false);
  const [unscopedWarning, setUnscopedWarning] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const reqSeqRef = useRef(0);

  const persistCompareScope = useCallback((bp: string, tp: string) => {
    if (typeof window === "undefined") return;
    const rawHash = location.hash || "#/compare";
    const [path, qStr = ""] = rawHash.split("?");
    const params = new URLSearchParams(qStr);
    if (bp) params.set("base", bp); else params.delete("base");
    if (tp) params.set("target", tp); else params.delete("target");
    const next = params.toString() ? `${path}?${params.toString()}` : path;
    if (location.hash !== next) history.replaceState(null, "", next);
  }, []);

  const runCompare = useCallback(async (opts: { base_project?: string; target_project?: string; base_rev?: string; target_rev?: string }) => {
    const seq = ++reqSeqRef.current;
    setBusy(true);
    setErr(null);
    try {
      const res = await (await api()).compare(opts);
      if (seq !== reqSeqRef.current) return;
      setData(res);
      setStale(false);
    } catch (e) {
      if (seq !== reqSeqRef.current) return;
      setErr(e instanceof Error ? e.message : String(e));
      setStale(true);
    } finally {
      if (seq === reqSeqRef.current) setBusy(false);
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
        setUnscopedWarning(null);
        const rawHash = typeof location !== "undefined" ? location.hash : "";
        const qParams = new URLSearchParams(rawHash.includes("?") ? rawHash.split("?")[1] : "");
        const hashBase = qParams.get("base") ?? "";
        const hashTarget = qParams.get("target") ?? "";
        const scoped = props.project || (typeof location !== "undefined" ? readProjectFromUrl(location.hash, location.search) : "");
        const bp = hashBase && s.projects.includes(hashBase) ? hashBase : (scoped && s.projects.includes(scoped) ? scoped : (s.projects[0] ?? ""));
        const fallbackTarget = s.projects.find((p) => p !== bp) ?? "";
        const tp = hashTarget && s.projects.includes(hashTarget) ? hashTarget : fallbackTarget;
        setBaseProject(bp);
        setTargetProject(tp);
        await runCompare({ base_project: bp || undefined, target_project: tp || undefined });
      } catch (e) {
        if (!off) {
          setUnscopedWarning(`Could not load project list (${e instanceof Error ? e.message : String(e)}); showing unscoped compare.`);
          await runCompare({});
        }
      }
    })();
    return () => { off = true; };
  }, [props.initialData, props.project, runCompare]);

  const rawParts = data?.parts ?? [];
  const parts = useMemo<ComparePartDiff[]>(() => {
    if (changeFilter === "all") return rawParts;
    return rawParts.filter((p) => p.change === changeFilter);
  }, [rawParts, changeFilter]);
  const summary = data?.summary ?? { added: 0, changed: 0, removed: 0, mass_delta_kg: null };

  return (
    <div className="page compare-page">
      <div className="page-head">
        <div className="ph-title">
          <h1>Revision Compare</h1>
          <span className="muted">Deterministic part, mass, drawing and assembly gate diff between two projects or revisions.</span>
        </div>
        {data && (
          <div className="stats">
            <div className="stat ok"><span className="v num">+{summary.added ?? 0}</span><span className="l">Added</span></div>
            <div className="stat warn"><span className="v num">{summary.changed ?? 0}</span><span className="l">Changed</span></div>
            <div className="stat"><span className="v num">−{summary.removed ?? 0}</span><span className="l">Removed</span></div>
            <div className="stat accent"><span className="v num">{fmtSigned(summary.mass_delta_kg, 3, " kg")}</span><span className="l">Mass delta</span></div>
          </div>
        )}
      </div>

      <form className="toolbar compare-bar" onSubmit={(e) => {
        e.preventDefault();
        persistCompareScope(baseProject, targetProject);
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
              <select className="select" value={baseProject} onChange={(e) => { setBaseProject(e.target.value); persistCompareScope(e.target.value, targetProject); }}>
                <option value="">Any</option>
                {projects.map((p) => <option key={p} value={p}>{p}</option>)}
              </select>
            </label>
            <label className="cmp-field">
              <span>Target project</span>
              <select className="select" value={targetProject} onChange={(e) => { setTargetProject(e.target.value); persistCompareScope(baseProject, e.target.value); }}>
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

      {unscopedWarning && <div className="warn-box" role="status">{unscopedWarning}</div>}
      {projects.length === 1 && !baseRev.trim() && !targetRev.trim() && (
        <div className="warn-box" role="status">Only one project ({projects[0]}) available — enter revisions or add a second project to compare.</div>
      )}
      {err && (
        <div className="err-box" role="alert">
          Could not compare revisions: {err}
          {stale && data ? " (below shows the previous successful diff)" : ""}
        </div>
      )}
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
        rawParts.length === 0 ? (
          <div className="empty">No part differences between {data.base_label} and {data.target_label}.</div>
        ) : parts.length === 0 ? (
          <div className="empty">No {changeFilter} part changes between {data.base_label} and {data.target_label}.</div>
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
                {parts.map((p) => {
                  const cd = p.cost_delta;
                  const costTxt = cd == null || !Number.isFinite(cd)
                    ? "—"
                    : `${cd > 0 ? "+" : cd < 0 ? "−" : ""}${fmtCost(Math.abs(cd), (p as unknown as { currency?: string }).currency)}`;
                  return (
                    <tr key={`${p.change}-${p.part_number}`}>
                      <td><span className={`chip ${p.change === "added" ? "ok" : p.change === "removed" ? "err" : "warn"}`}>{p.change}</span></td>
                      <td className="num"><b>{p.part_number}</b></td>
                      <td className="num">{p.base_revision ?? "—"} → {p.target_revision ?? "—"}</td>
                      <td>{p.target_family ?? p.base_family ?? "—"}</td>
                      <td className="r num">{fmtSigned(p.mass_delta_kg, 3, " kg")}</td>
                      <td className="r num">{costTxt}</td>
                      <td>
                        {p.target_drawing_ok == null ? <span className="faint">—</span>
                          : p.target_drawing_ok ? <span className="chip ok">Pass</span>
                            : <span className="chip err">Fail</span>}
                      </td>
                      <td className="faint">{(p.fields_changed ?? []).join(", ") || "—"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )
      )}
    </div>
  );
}
