import { useEffect, useState } from "react";
import { fmtAgo, fmtTime } from "../../format";
import { shopApi } from "../../shopApi";
import type { SectionDiff, ShopAuditRow } from "../../shopTypes";

const short = (v: unknown): string => {
  if (v == null || v === "") return "—";
  if (Array.isArray(v)) return v.length ? v.map(short).join(", ") : "none";
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
};

export function diffLines(d: SectionDiff | undefined, max = 6): string[] {
  if (!d) return [];
  const out: string[] = [];
  if (d.added.length) out.push(`added ${d.added.join(", ")}`);
  if (d.removed.length) out.push(`removed ${d.removed.join(", ")}`);
  for (const [row, fields] of Object.entries(d.changed)) {
    for (const [f, ch] of Object.entries(fields)) {
      const what = row ? `${row} ${f.replace(/_/g, " ")}` : f.replace(/_/g, " ");
      const o = short(ch.old), n = short(ch.new);
      out.push(o.length + n.length > 90 ? `${what} changed` : `${what}: ${o} → ${n}`);
    }
  }
  if (d.reordered) out.push("rows reordered");
  return out.length > max ? [...out.slice(0, max), `and ${out.length - max} more`] : out;
}

function describe(r: ShopAuditRow): string[] {
  if (r.action === "history_import") {
    const n = r.new ?? {};
    return [`imported ${n.rows ?? 0} history row(s) for ${(n.work_centers ?? []).join(", ") || "no work center"}`
      + (n.skipped ? `; ${n.skipped} skipped` : "")];
  }
  return diffLines(r.new?.diff);
}

/** The audit rows of one section (or all), newest first. */
export function ChangeHistory(props: { section?: string; refresh: number; title?: string; open?: boolean }) {
  const [open, setOpen] = useState(!!props.open);
  const [rows, setRows] = useState<ShopAuditRow[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    if (!open) return;
    let off = false;
    (async () => {
      try { const r = await (await shopApi()).history(props.section); if (!off) setRows(r.slice().reverse()); }
      catch (e) { if (!off) setErr(e instanceof Error ? e.message : String(e)); }
    })();
    return () => { off = true; };
  }, [open, props.section, props.refresh]);
  return (
    <section className={`changes${open ? " open" : ""}`}>
      <button className="changes-head" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M3.5 2l3 3-3 3" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" /></svg>
        {props.title ?? "Change history"}
        {rows && <span className="n">{rows.length}</span>}
      </button>
      {open && (
        <div className="changes-body">
          {err && <div className="faint">{err}</div>}
          {!err && rows == null && <div className="sk-line" style={{ width: "40%" }} />}
          {rows?.length === 0 && <div className="faint">No changes yet. The seeded shop is the starting point.</div>}
          {rows && rows.length > 0 && (
            <ol className="clog">
              {rows.map((r) => (
                <li key={r.seq}>
                  <div className="clog-who">
                    <b>{r.actor}</b>
                    <span className="faint" title={fmtTime(r.at)}>{fmtAgo(r.at)}</span>
                    {!props.section && r.field && <span className="chip neutral">{r.field.replace(/_/g, " ")}</span>}
                    {r.action === "shop_import" && <span className="chip neutral">CSV import</span>}
                  </div>
                  <ul>{describe(r).map((l, i) => <li key={i}>{l}</li>)}</ul>
                  {r.reason && r.action !== "shop_import" && <div className="clog-why">“{r.reason}”</div>}
                </li>
              ))}
            </ol>
          )}
        </div>
      )}
    </section>
  );
}
