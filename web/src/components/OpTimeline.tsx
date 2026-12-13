import type { Operation } from "../types";
import { fmtDuration, opElapsed, setupColor, setupOf, type SetupGroup } from "../setups";

/**
 * Gantt strip of the lot: one block per operation, setup (hatched) then the
 * lot's run time, on a shared time axis. Blocks link to rows by hover and click.
 */
export function OpTimeline(props: {
  ops: Operation[];
  lot: number | null;
  setups: SetupGroup[];
  selectedKey: string | null;
  hoveredKey: string | null;
  onHover: (key: string | null) => void;
  onSelect: (key: string) => void;
}) {
  const hasExplicitLot = props.lot != null && Number.isFinite(props.lot) && props.lot > 0;
  const lot = hasExplicitLot ? props.lot! : 1;
  const blocks = props.ops.map((o) => {
    const el = opElapsed(o, lot);
    const setup = Number.isFinite(el.setup) && el.setup >= 0 ? el.setup : 0;
    const run = Number.isFinite(el.run) && el.run >= 0 ? el.run : 0;
    return { o, setup, run, g: setupOf(props.setups, o.seq) };
  });
  const sum = blocks.reduce((a, b) => a + b.setup + b.run, 0);
  const total = Number.isFinite(sum) && sum > 0 ? sum : 1;
  // tick spacing: about 6 ticks, bounded for safety
  const ticks: number[] = [0];
  if (Number.isFinite(sum) && sum > 0) {
    const raw = total / 6;
    const mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const step = [1, 2, 5, 10].map((m) => m * mag).find((s) => s >= raw) ?? raw;
    if (Number.isFinite(step) && step > 0) {
      for (let i = 1, t = step; i <= 64 && t <= total + 1e-9; i++, t += step) ticks.push(t);
    }
  }
  let acc = 0;
  return (
    <div className="timeline" aria-label="Lot timeline">
      <div className="tl-head">
        <span className="tl-title">Lot timeline</span>
        <span className="faint">{hasExplicitLot ? `lot of ${lot}` : "1 part, lot not set"} · setup + lot × max(run, machine)</span>
        <span className="spacer" />
        <span className="tl-total num">{fmtDuration(Number.isFinite(sum) ? sum : 0)}</span>
      </div>
      <div className="tl-track" role="list" aria-label="Operations sequence">
        {blocks.map((b, i) => {
          const key = `op:${b.o.seq}`;
          const dur = b.setup + b.run;
          const left = (acc / total) * 100;
          const w = (dur / total) * 100;
          const sw = dur > 0 ? (b.setup / dur) * 100 : 0;
          acc += dur;
          const color = b.g ? setupColor(b.g.idx) : "var(--tl-neutral)";
          const cls = ["tl-block", key === props.selectedKey && "sel", key === props.hoveredKey && "hov", !b.o.confidence?.ready && "flag"].filter(Boolean).join(" ");
          return (
            <button key={`op:${i}:${b.o.seq}`} type="button" role="listitem" className={cls}
              style={{ left: `${left}%`, width: `${w}%`, ["--c" as string]: color, animationDelay: `${i * 50}ms` }}
              title={`Op ${b.o.seq} ${b.o.work_center_id}\nsetup ${b.setup.toFixed(1)} min + run ${b.run.toFixed(1)} min\n${b.o.description}`}
              onMouseEnter={() => props.onHover(key)} onMouseLeave={() => props.onHover(null)}
              onFocus={() => props.onHover(key)} onBlur={() => props.onHover(null)}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") { e.preventDefault(); props.onSelect(key); }
              }}
              onClick={() => props.onSelect(key)}>
              <span className="tl-setup" style={{ width: `${sw}%` }} />
              <span className="tl-run" />
              {w > 4.5 && <span className="tl-lbl num">{b.o.seq}</span>}
            </button>
          );
        })}
      </div>
      <div className="tl-axis">
        {ticks.map((t) => (
          <span key={t} style={{ left: `${(t / total) * 100}%` }} className="num">{t === 0 ? "0" : fmtDuration(t)}</span>
        ))}
      </div>
      <div className="tl-legend">
        <span><i className="sw setup" />Setup</span>
        <span><i className="sw run" />Run × lot</span>
        {props.setups.map((g) => <span key={g.idx}><i className="sw" style={{ background: setupColor(g.idx) }} />Setup {g.idx + 1} <span className="faint">{g.axisLabel}</span></span>)}
      </div>
    </div>
  );
}
