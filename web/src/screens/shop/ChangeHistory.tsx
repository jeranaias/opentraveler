import { useEffect, useMemo, useRef, useState } from "react";
import { fmtAgo, fmtTime } from "../../format";
import { shopApi } from "../../shopApi";
import type { SectionDiff, ShopAuditRow } from "../../shopTypes";

const HISTORY_CAP = 50;

const short = (v: unknown): string => {
  if (v == null || v === "") return "—";
  if (Array.isArray(v)) return v.length ? v.map(short).join(", ") : "none";
  if (typeof v === "object") {
    try { return JSON.stringify(v); } catch { return "[object]"; }
  }
  return String(v);
};

export function diffLines(d: SectionDiff | undefined, max = 6): string[] {
  if (!d) return [];
  const added = Array.isArray(d.added) ? d.added : [];
  const removed = Array.isArray(d.removed) ? d.removed : [];
  const changed = d.changed && typeof d.changed === "object" && !Array.isArray(d.changed) ? d.changed : {};
  const reordered = Boolean(d.reordered);
  const out: string[] = [];
  if (added.length) out.push(`added ${added.join(", ")}`);
  if (removed.length) out.push(`removed ${removed.join(", ")}`);
  for (const [row, fields] of Object.entries(changed)) {
    if (!fields || typeof fields !== "object") continue;
    for (const [f, ch] of Object.entries(fields)) {
      if (!ch || typeof ch !== "object") continue;
      const what = row ? `${row} ${f.replace(/_/g, " ")}` : f.replace(/_/g, " ");
      const o = short(ch.old), n = short(ch.new);
      out.push(o.length + n.length > 90 ? `${what} changed` : `${what}: ${o} → ${n}`);
    }
  }
  if (reordered) out.push("rows reordered");
  return out.length > max ? [...out.slice(0, max), `and ${out.length - max} more`] : out;
}

function describe(r: ShopAuditRow): string[] {
  if (r.action === "history_import") {
    const n = (r.new && typeof r.new === "object" ? r.new : {}) as { rows?: unknown; work_centers?: unknown; skipped?: unknown };
    const wc = Array.isArray(n.work_centers) ? n.work_centers.map(String).filter(Boolean) : [];
    const rows = Number(n.rows ?? 0) || 0;
    const skipped = Number(n.skipped ?? 0) || 0;
    return [`imported ${rows} history row(s) for ${wc.join(", ") || "no work center"}`
      + (skipped ? `; ${skipped} skipped` : "")];
  }
  return diffLines(r.new?.diff);
}

/** The audit rows of one section (or all), newest first. */
export function ChangeHistory(props: { section?: string; refresh: number; title?: string; open?: boolean }) {
  const [open, setOpen] = useState(!!props.open);
  const [state, setState] = useState<{ section?: string; rows: ShopAuditRow[] | null }>({ section: props.section, rows: null });
  const [err, setErr] = useState<string | null>(null);
  const [showAll, setShowAll] = useState(false);
  const reqSeqRef = useRef(0);

  useEffect(() => {
    if (props.open !== undefined) setOpen(!!props.open);
  }, [props.open]);

  useEffect(() => {
    if (!open) return;
    const ac = new AbortController();
    const seq = ++reqSeqRef.current;
    setErr(null);
    setState({ section: props.section, rows: null });
    setShowAll(false);
    (async () => {
      try {
        const r = await (await shopApi()).history(props.section, ac.signal);
        if (ac.signal.aborted || seq !== reqSeqRef.current) return;
        const list = Array.isArray(r) ? [...r] : [];
        list.sort((a, b) => (Number(b.seq) - Number(a.seq)) || String(b.at ?? "").localeCompare(String(a.at ?? "")));
        setState({ section: props.section, rows: list });
      } catch (e) {
        if (ac.signal.aborted || seq !== reqSeqRef.current) return;
        setErr(e instanceof Error ? e.message : String(e));
      }
    })();
    return () => { ac.abort(); };
  }, [open, props.section, props.refresh]);

  const rows = state.section === props.section ? state.rows : null;
  const shownRows = useMemo(
    () => (rows ? (showAll || rows.length <= HISTORY_CAP ? rows : rows.slice(0, HISTORY_CAP)) : null),
    [rows, showAll],
  );
  const described = useMemo(
    () => (shownRows ? shownRows.map((r) => ({ row: r, lines: describe(r) })) : []),
    [shownRows],
  );

  return (
    <section className={`changes${open ? " open" : ""}`}>
      <button type="button" className="changes-head" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M3.5 2l3 3-3 3" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" /></svg>
        {props.title ?? "Change history"}
        {rows && <span className="n">{rows.length}</span>}
      </button>
      {open && (
        <div className="changes-body">
          {err && <div className="shop-problems" role="alert"><div>{err}</div></div>}
          {!err && rows == null && <div className="sk-line" style={{ width: "40%" }} />}
          {!err && rows?.length === 0 && <div className="faint">No changes yet. The seeded shop is the starting point.</div>}
          {rows && rows.length > 0 && (
            <>
              <ol className="clog">
                {described.map(({ row: r, lines }, idx) => (
                  <li key={`${r.seq}-${r.at}-${idx}`}>
                    <div className="clog-who">
                      <b>{r.actor}</b>
                      <span className="faint" title={fmtTime(r.at)}>{fmtAgo(r.at)}</span>
                      {!props.section && r.field && <span className="chip neutral">{r.field.replace(/_/g, " ")}</span>}
                      {r.action === "shop_import" && <span className="chip neutral">CSV import</span>}
                    </div>
                    <ul>{lines.map((l, i) => <li key={i}>{l}</li>)}</ul>
                    {r.reason && r.action !== "shop_import" && <div className="clog-why">“{r.reason}”</div>}
                  </li>
                ))}
              </ol>
              {rows.length > HISTORY_CAP && (
                <button type="button" className="btn small ghost" onClick={() => setShowAll((s) => !s)}>
                  {showAll ? `Show latest ${HISTORY_CAP}` : `Show all ${rows.length} entries`}
                </button>
              )}
            </>
          )}
        </div>
      )}
    </section>
  );
}
