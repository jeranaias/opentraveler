"""Static results gallery: one self-contained index.html plus an assets/ folder.

    python -m testbench.report --parts <synth dir> [--run <e2e run dir>] [--golden <dir>] [--out <dir>]

Works with only a synth directory (cards show the part and its ground truth with
"stage not merged" placeholders), and fills in as e2e results exist.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _valid_cached_png(png_p: Path, step_p: Path) -> bool:
    if not png_p.exists() or not step_p.exists():
        return False
    try:
        png_st = png_p.stat()
        step_st = step_p.stat()
        if png_st.st_size <= len(_PNG_MAGIC) or png_st.st_mtime < step_st.st_mtime:
            return False
        with open(png_p, "rb") as f:
            return f.read(len(_PNG_MAGIC)) == _PNG_MAGIC
    except OSError:
        return False


def _thumb(args):
    step, png = args
    step_p, png_p = Path(step), Path(png)
    if _valid_cached_png(png_p, step_p):
        return png, None
    tmp_p: Path | None = None
    try:
        from testbench.report.render import render_step

        png_p.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=png_p.parent, delete=False, prefix=f".{png_p.name}.", suffix=".png.tmp"
        ) as f:
            tmp_p = Path(f.name)
        render_step(step, str(tmp_p))
        os.replace(tmp_p, png_p)
        tmp_p = None
        return png, None
    except Exception as e:  # noqa: BLE001
        return png, f"{type(e).__name__}: {e}"
    finally:
        if tmp_p is not None:
            tmp_p.unlink(missing_ok=True)


def _load(p: Path):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _pick_metric(m: dict, key: str, fields: tuple[str, ...]) -> dict | None:
    sub = m.get(key)
    if not isinstance(sub, dict):
        return None
    return {f: sub.get(f) for f in fields}


def _card_data(t: dict, r: dict | None, assets: Path, out: Path) -> dict:
    pid = t.get("part_id", "?")
    pin = t.get("part_input") or {}
    stock = t.get("stock") or {}
    ops_exp = t.get("operations_expected") or []
    d = {
        "id": pid,
        "family": t.get("family", "?"),
        "desc": pin.get("description", ""),
        "material": pin.get("material"),
        "qty": pin.get("quantity"),
        "finish": pin.get("finish"),
        "thumb": f"assets/thumbs/{pid}.png",
        "truth": {
            "bbox": t.get("bbox_size") or [0, 0, 0],
            "stock": stock.get("kind", "?") if isinstance(stock, dict) else "?",
            "bodies": t.get("bodies", 1),
            "features": t.get("feature_counts") or {},
            "chars": t.get("characteristic_count", 0),
            "drawing_dims": len(t.get("drawing_required_dims") or ()),
            "ops": [
                {"seq": o.get("seq"), "kind": o.get("kind", "?"), "desc": o.get("description", "")}
                for o in ops_exp if isinstance(o, dict)
            ],
            "questions": t.get("expected_questions") or [],
        },
    }
    if r is None:
        d.update(status="not run", stages={}, chips={})
        return d
    v = r.get("verdict") or {}
    m = r.get("metrics") or {}
    raw_stages = r.get("stages") or {}
    raw_flags = r.get("flags") or []
    d.update(
        status=v.get("status", "?"),
        first_pass=v.get("first_pass"),
        chips=v.get("chips") or {},
        stages={
            k: {"status": s.get("status", "?") if isinstance(s, dict) else "?",
                "detail": s.get("detail", "") if isinstance(s, dict) else ""}
            for k, s in raw_stages.items()
        },
        rows=r.get("routing_rows") or [],
        errors=r.get("errors") or [],
        escapes=r.get("escapes") or [],
        flags=len(raw_flags),
        flag_detail=[
            f"{f.get('where', '?')}: {'; '.join(str(x) for x in (f.get('reasons') or ()))}"
            for f in raw_flags if isinstance(f, dict)
        ][:12],
        metrics={
            "features": _pick_metric(m, "features", ("recall", "precision", "missed", "extra")),
            "routing": _pick_metric(m, "routing", ("sequence_match", "sequence_score", "missing_questions")),
            "time": m.get("time"),
            "inspection": _pick_metric(m, "inspection", ("coverage", "covered", "expected", "drafted", "missed")),
            "drawing": _pick_metric(m, "drawing", ("coverage", "missing", "checks")),
        },
    )
    rel = r.get("release")
    if isinstance(rel, dict):
        d["release"] = {k: rel.get(k) for k in ("ok", "error", "calls", "item_id", "readback_diff", "kill",
                                                "carbon_link", "carbon_counts", "second")}
    if r.get("webhooks"):
        d["webhooks"] = r["webhooks"]
    svg = r.get("drawing_svg")
    if svg and Path(svg).exists():
        dst = assets / "drawings" / f"{pid}.svg"
        shutil.copyfile(svg, dst)
        d["drawing_svg"] = f"assets/drawings/{pid}.svg"
    return d


def build(parts_dir, run_dir=None, golden=None, out=None, workers: int = 8) -> str:
    if workers < 1:
        raise ValueError(f"workers must be >= 1, got {workers}")
    parts_dir = Path(parts_dir)
    run_dir = Path(run_dir) if run_dir else None
    out = Path(out) if out else ((run_dir or parts_dir) / "gallery")
    assets = out / "assets"
    (assets / "thumbs").mkdir(parents=True, exist_ok=True)
    (assets / "drawings").mkdir(parents=True, exist_ok=True)
    from testbench.synth import load_truths

    truths = load_truths(parts_dir)
    jobs = [(str(parts_dir / "parts" / t["step_file"]), str(assets / "thumbs" / f"{t['part_id']}.png")) for t in truths]
    errs: dict[str, str] = {}
    from testbench.pool import deadline_from_env, run_all

    for png, err in run_all(_thumb, [(j,) for j in jobs], workers, deadline_from_env()):
        if err:
            errs[Path(png).name] = err
    results: dict[str, dict] = {}
    skipped_results: list[dict[str, str]] = []
    if run_dir and (run_dir / "results").exists():
        for p in sorted((run_dir / "results").glob("*.json")):
            try:
                r = json.loads(p.read_text(encoding="utf-8"))
                if not isinstance(r, dict) or not isinstance(r.get("part_id"), str) or not r["part_id"]:
                    raise ValueError("result JSON missing string part_id")
                results[r["part_id"]] = r
            except (OSError, ValueError, TypeError) as exc:
                skipped_results.append({"file": p.name, "error": f"{type(exc).__name__}: {exc}"})
    cards = [_card_data(t, results.get(t["part_id"]), assets, out) for t in truths]
    summary = _load(run_dir / "e2e_summary.json") if run_dir else None
    synth = _load(parts_dir / "synth_summary.json")
    gold = None
    if golden:
        gold = _load(Path(golden) / "golden_results.json")
    data = {
        "summary": summary,
        "synth": synth and {k: synth.get(k) for k in ("n", "ok", "seed", "validated")},
        "cards": cards,
        "golden": gold,
        "thumb_errors": errs,
        "thumb_error_count": len(errs),
        "skipped_results": skipped_results,
    }
    page = TEMPLATE.replace("/*DATA*/null", json.dumps(data).replace("</", "<\\/"))
    (out / "index.html").write_text(page, encoding="utf-8")
    return str(out / "index.html")


TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Testbench Results</title>
<style>
:root{--bg:#f6f7f9;--card:#fff;--ink:#1b2430;--muted:#5d6b7c;--line:#dde2e8;--ok:#1f7a4d;--okbg:#e3f4ea;
--bad:#b42318;--badbg:#fde8e6;--na:#6b7280;--nabg:#eef0f3;--warn:#8a5a00;--warnbg:#fff3d6;--accent:#2f5d8a}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--bg:#11151a;--card:#1a2028;--ink:#e6ebf1;--muted:#9aa7b6;
--line:#2c3440;--ok:#5cc98e;--okbg:#173326;--bad:#ff8a7a;--badbg:#3a1c1a;--na:#9aa3ad;--nabg:#242b34;--warn:#f0c060;--warnbg:#3a2f14;--accent:#8ab4e0}}
:root[data-theme="dark"]{--bg:#11151a;--card:#1a2028;--ink:#e6ebf1;--muted:#9aa7b6;--line:#2c3440;--ok:#5cc98e;--okbg:#173326;
--bad:#ff8a7a;--badbg:#3a1c1a;--na:#9aa3ad;--nabg:#242b34;--warn:#f0c060;--warnbg:#3a2f14;--accent:#8ab4e0}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
header{padding:24px 16px 8px;max-width:1400px;margin:0 auto}h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 10px}
.sub{color:var(--muted)}main{max-width:1400px;margin:0 auto;padding:0 16px 40px}
.kpis{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:10px;margin:14px 0}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px}
.kpi b{display:block;font-size:22px;font-variant-numeric:tabular-nums}.kpi span{color:var(--muted);font-size:12px}
.kpi.good b{color:var(--ok)}.kpi.badk b{color:var(--bad)}
.panel{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px;margin:10px 0;overflow-x:auto}
.bar{display:flex;flex-wrap:wrap;gap:12px;align-items:center;margin:16px 0;position:sticky;top:0;background:var(--bg);padding:8px 0;z-index:2}
.bar input[type=search]{padding:6px 10px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--ink);min-width:200px}
.bar select{padding:6px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--ink)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(360px,1fr));gap:12px}
@media (max-width:420px){.grid{grid-template-columns:1fr}}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px;display:flex;flex-direction:column;gap:8px;min-width:0}
.card.fail{border-color:var(--bad)}.top{display:flex;gap:10px}.thumb{width:150px;height:112px;flex:none;border-radius:8px;background:var(--nabg);object-fit:contain}
.dwg{width:100%;max-height:180px;object-fit:contain;background:#fff;border-radius:6px;border:1px solid var(--line)}
.pid{font-weight:650;font-family:ui-monospace,Menlo,Consolas,monospace}.meta{color:var(--muted);font-size:12px}
.chips{display:flex;flex-wrap:wrap;gap:4px}.chip{font-size:11px;padding:2px 7px;border-radius:999px;background:var(--nabg);color:var(--na);white-space:nowrap}
.chip.ok{background:var(--okbg);color:var(--ok)}.chip.bad{background:var(--badbg);color:var(--bad)}.chip.warn{background:var(--warnbg);color:var(--warn)}
.status{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.04em}
.status.pass{color:var(--ok)}.status.fail{color:var(--bad)}.status.incomplete,.status.notrun{color:var(--warn)}
table{border-collapse:collapse;width:100%;font-size:12px}th,td{text-align:left;padding:3px 6px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:600}td.num{text-align:right;font-variant-numeric:tabular-nums}
.ph{border:1px dashed var(--line);border-radius:8px;padding:8px;color:var(--muted);font-size:12px}
.err{color:var(--bad);font-size:12px}details summary{cursor:pointer;color:var(--accent);font-size:12px}
.cov{height:6px;border-radius:3px;background:var(--nabg);overflow:hidden}.cov i{display:block;height:100%;background:var(--ok)}
.two{display:grid;grid-template-columns:1fr 1fr;gap:8px}@media (max-width:600px){.two{grid-template-columns:1fr}}
a{color:var(--accent)}.hist rect{fill:var(--accent)}.hist text{fill:var(--muted);font-size:10px}
</style>
</head>
<body>
<header>
<h1>Testbench results</h1>
<div class="sub" id="sub"></div>
</header>
<main>
<section id="summary"></section>
<section id="golden"></section>
<div class="bar">
<label><input type="checkbox" id="failOnly"> Failures only</label>
<select id="fam"><option value="">All families</option></select>
<select id="stat"><option value="">Any status</option><option>pass</option><option>fail</option><option>incomplete</option><option value="not run">not run</option></select>
<input type="search" id="q" placeholder="Part number">
<span class="sub" id="count"></span>
</div>
<div class="grid" id="grid"></div>
</main>
<script id="data" type="application/json">/*DATA*/null</script>
<script>
const D=JSON.parse(document.getElementById('data').textContent);
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const safeUrl=u=>{try{const p=new URL(String(u||''));return(p.protocol==='http:'||p.protocol==='https:')?p.href:null}catch(_){return null}};
const pct=x=>x==null?'n/a':(100*x).toFixed(1)+'%';
const num=(x,d=1)=>x==null?'n/a':Number(x).toFixed(d);
function chip(label,v){const c=v===true?'ok':v===false?'bad':'';return `<span class="chip ${c}" title="${v===null||v===undefined?'stage did not run':''}">${esc(label)}${v===null||v===undefined?': n/a':''}</span>`}
function kpi(label,val,cls){const safeCls=(cls==='good'||cls==='badk')?cls:'';return `<div class="kpi ${safeCls}"><b>${esc(val)}</b><span>${esc(label)}</span></div>`}
function hist(vals){if(!vals||!vals.length)return '<div class="ph">No routing times yet.</div>';
 const lo=-1,hi=2,nb=30,b=new Array(nb).fill(0);vals.forEach(v=>{let i=Math.floor((Math.max(lo,Math.min(hi-1e-9,v))-lo)/(hi-lo)*nb);b[i]++});
 const m=Math.max(...b),W=600,H=110;let s=`<svg class="hist" viewBox="0 0 ${W} ${H+18}" width="100%" style="max-width:${W}px">`;
 b.forEach((c,i)=>{const h=c/m*H;s+=`<rect x="${i*W/nb+1}" y="${H-h}" width="${W/nb-2}" height="${h}"><title>${c} parts</title></rect>`});
 [-1,-0.5,0,0.5,1,1.5,2].forEach(t=>{s+=`<text x="${(t-lo)/(hi-lo)*W}" y="${H+14}" text-anchor="middle">${t>0?'+':''}${t*100}%</text>`});
 return s+'</svg><div class="sub">Relative error of drafted per-part minutes vs the testbench reference model (clipped to -100%..+200%).</div>'}
function renderSummary(){const S=D.summary,el=document.getElementById('summary');const n=D.cards.length;
 const sy=D.synth?`Generator: ${D.synth.ok}/${D.synth.n} parts re-measured against their ground truth (seed ${D.synth.seed}).`:'';
 document.getElementById('sub').textContent=`${n} synthetic parts. ${sy}`;
 if(!S){el.innerHTML=`<div class="panel">No end-to-end run yet: cards show each part and its ground truth.</div>`;return}
 let h='<div class="kpis">';
 h+=kpi('parts',S.n);
 h+=kpi('release reliability',`${S.release_ok}/${S.release_attempted}`,S.release_attempted&&S.release_ok===S.release_attempted?'good':(S.release_attempted?'badk':''));
 h+=kpi('escaped errors (target 0)',S.escaped_errors,S.escaped_errors===0?'good':'badk');
 h+=kpi('first-pass yield',pct(S.first_pass_yield));
 h+=kpi('flag rate (lines needing review)',pct(S.flag_rate));
 h+=kpi('feature recall',pct(S.feature_recall));
 h+=kpi('feature precision',pct(S.feature_precision));
 h+=kpi('routing sequence match',pct(S.sequence_match_rate));
 h+=kpi('characteristic coverage',pct(S.characteristic_coverage));
 h+=kpi('time error, median |rel|',S.time_rel_error&&S.time_rel_error.abs_median!=null?pct(S.time_rel_error.abs_median):'n/a');
 h+=kpi('no duplicates after re-release',`${S.duplicates_clean}/${S.release_attempted}`);
 if(S.config&&S.config.kill_mid_release)h+=kpi('releases killed mid-flight, resumed',S.kills);
 if(S.webhooks_once!=null)h+=kpi('duplicate webhooks handled once',`${S.webhooks_once}/${S.n}`);
 h+='</div>';
 h+=`<div class="panel"><b>Time error distribution</b>${hist(S.time_rel_error&&S.time_rel_error.values)}</div>`;
 const st=S.stages||{};h+='<div class="panel"><b>Stages</b><table><tr><th>stage</th><th>ok</th><th>error</th><th>missing</th><th>skipped</th></tr>';
 ['geometry','routing','inspection','drawing'].forEach(k=>{const v=st[k]||{};h+=`<tr><td>${k}</td><td class="num">${v.ok||0}</td><td class="num">${v.error||0}</td><td class="num">${v.missing||0}</td><td class="num">${v.skipped||0}</td></tr>`});
 h+=`</table><div class="sub">pass ${S.pass} · fail ${S.fail} · incomplete ${S.incomplete} (a stage not merged yet) · ${S.seconds} s · ${esc((S.config||{}).workers??'?')} workers · backend ${esc((S.config||{}).backend||'?')}</div></div>`;
 const te=D.thumb_errors&&typeof D.thumb_errors==='object'?Object.entries(D.thumb_errors):[];
 if(te.length)h+=`<div class="panel err"><b>Thumbnail errors (${te.length})</b><div class="meta">${te.map(([k,v])=>esc(k+': '+v)).join('<br>')}</div></div>`;
 const sk=D.skipped_results||[];
 if(sk.length)h+=`<div class="panel err"><b>Skipped result files (${sk.length})</b><div class="meta">${sk.map(x=>esc(x.file+': '+x.error)).join('<br>')}</div></div>`;
 el.innerHTML=h}
function renderGolden(){const G=D.golden,el=document.getElementById('golden');
 if(!G){el.innerHTML='';return}
 let h='<h2>Real-world golden (NIST)</h2>';
 (G.sections||[]).forEach(s=>{h+=`<div class="panel"><b>${esc(s.title)}</b><div class="sub">${esc(s.note||'')}</div>`;
  if(s.kpis){h+='<div class="kpis">'+s.kpis.map(k=>kpi(k.label,k.value,k.cls)).join('')+'</div>'}
  if(s.table){h+='<table><tr>'+s.table.columns.map(c=>`<th>${esc(c)}</th>`).join('')+'</tr>'+s.table.rows.map(r=>'<tr>'+r.map(c=>`<td>${esc(c)}</td>`).join('')+'</tr>').join('')+'</table>'}
  if(s.table2){h+='<table><tr>'+s.table2.columns.map(c=>`<th>${esc(c)}</th>`).join('')+'</tr>'+s.table2.rows.map(r=>'<tr>'+r.map(c=>`<td>${esc(c)}</td>`).join('')+'</tr>').join('')+'</table>'}
  if(s.missing)h+=`<div class="ph">${esc(s.missing)}</div>`;h+='</div>'});
 el.innerHTML=h}
function stageBox(c,name,inner){const s=(c.stages||{})[name];
 if(!s)return `<div class="ph">${esc(name)}: not run yet</div>`;
 if(s.status==='missing')return `<div class="ph">${esc(name)}: stage not merged yet</div>`;
 if(s.status==='error')return `<div class="ph err">${esc(name)} failed: ${esc(s.detail)}</div>`;
 if(s.status==='skipped')return `<div class="ph">${esc(name)}: skipped (${esc(s.detail)})</div>`;
 return inner()}
function routingTable(c){const exp=c.truth.ops,rows=c.rows||[];const n=Math.max(exp.length,rows.length);
 let h='<table><tr><th>expected</th><th>drafted</th><th>work center</th><th class="num">setup</th><th class="num">run</th><th></th></tr>';
 for(let i=0;i<n;i++){const e=exp[i],r=rows[i];const same=e&&r&&(e.kind===r.kind||(e.kind==='mill_3ax'&&r.kind==='mill_5ax')||(e.kind==='inspect'&&r.kind==='cmm'));
  h+=`<tr><td>${e?esc(e.seq+' '+e.kind):''}</td><td style="color:${r?(same?'var(--ok)':'var(--bad)'):''}">${r?esc(r.seq+' '+r.kind):''}</td><td>${r?esc(r.work_center):''}</td><td class="num">${r?num(r.setup_min):''}</td><td class="num">${r?num(r.run_min,2):''}</td><td>${r?(r.ready?'<span class="chip ok">ready</span>':`<span class="chip warn" title="${esc((r.reasons||[]).join('; '))}">flag</span>`):''}</td></tr>`}
 return h+'</table>'}
function card(c){const t=c.truth,m=c.metrics||{};const fails=c.status==='fail';
 let h=`<div class="card ${fails?'fail':''}"><div class="top"><img class="thumb" loading="lazy" src="${esc(c.thumb)}" alt="${esc(c.id)} isometric view">
 <div style="min-width:0"><div class="pid">${esc(c.id)}</div><div class="meta">${esc(c.family)} · ${esc(c.desc)}</div>
 <div class="meta">${esc(c.material||'no material')} · qty ${esc(c.qty??'?')}${c.finish?' · '+esc(c.finish):''}</div>
 <div class="status ${esc(c.status.replace(' ',''))}">${esc(c.status)}${c.first_pass?' · first pass':''}</div></div></div>`;
 const ch=c.chips||{};h+='<div class="chips">'+Object.keys(ch).map(k=>chip(k.replace(/_/g,' '),ch[k])).join('')+'</div>';
 h+=`<details><summary>Ground truth: ${Object.entries(t.features).map(([k,v])=>v+' '+k.replace(/_/g,' ')).join(', ')}</summary>
 <div class="meta">bbox ${t.bbox.map(x=>num(x,1)).join(' × ')} mm · stock ${esc(t.stock)} · ${t.bodies} bod${t.bodies>1?'ies':'y'} · ${t.chars} characteristics · ${t.drawing_dims} drawing dims${t.questions.length?' · must ask: '+esc(t.questions.join(', ')):''}</div></details>`;
 h+=stageBox(c,'geometry',()=>{const f=m.features;return f?`<div class="meta">Features: recall ${pct(f.recall)} · precision ${pct(f.precision)}</div>`+((f.missed.length||f.extra.length)?`<details><summary>${f.missed.length} missed · ${f.extra.length} extra</summary><div class="meta">${f.missed.map(esc).join('<br>')}${f.extra.length?'<br><i>extra:</i> '+f.extra.map(esc).join('<br>'):''}</div></details>`:''):''});
 h+=stageBox(c,'routing',()=>routingTable(c)+(m.time?`<div class="meta">${num(m.time.routing_min,2)} min/part drafted vs ${num(m.time.reference_min,2)} reference (${m.time.rel_error>0?'+':''}${pct(m.time.rel_error)})</div>`:'')+(m.routing&&m.routing.missing_questions.length?`<div class="err">did not ask about: ${esc(m.routing.missing_questions.join(', '))}</div>`:''));
 h+=stageBox(c,'inspection',()=>{const i=m.inspection;return i?`<div class="meta">Characteristics: ${i.covered}/${i.expected} expected covered · ${i.drafted} drafted</div><div class="cov"><i style="width:${100*i.coverage}%"></i></div>`+(i.missed.length?`<details><summary>${i.missed.length} not covered</summary><div class="meta">${i.missed.map(esc).join('<br>')}</div></details>`:''):''});
 h+=stageBox(c,'drawing',()=>(c.drawing_svg?`<img class="dwg" loading="lazy" src="${esc(c.drawing_svg)}" alt="drawing">`:'')+(m.drawing?`<div class="meta">Drawing dims ${pct(m.drawing.coverage)}${m.drawing.missing.length?' · missing '+esc(m.drawing.missing.slice(0,6).join(', ')):''}</div>`:''));
 const r=c.release;if(r){const cl=safeUrl(r.carbon_link);h+=`<div class="meta">Release: ${r.ok?'ok':'<span class="err">failed</span>'} · ${r.calls??'?'} calls${r.kill?(r.kill.killed?` · killed after response ${r.kill.after_response}, resumed`:' · kill point not reached'):''}${r.item_id?' · item '+esc(r.item_id):''}${cl?` · <a href="${esc(cl)}" target="_blank" rel="noopener">open in Carbon</a>`:''}</div>`;
  if(r.error)h+=`<div class="err">${esc(r.error)}</div>`;if(r.readback_diff&&r.readback_diff.length)h+=`<div class="err">read-back diff: ${esc(r.readback_diff.slice(0,5).join('; '))}</div>`}
 else if(c.status!=='not run')h+='<div class="ph">release: not run</div>';
 if(c.escapes&&c.escapes.length)h+=`<div class="err"><b>Escaped:</b> ${c.escapes.map(esc).join('<br>')}</div>`;
 if(c.errors&&c.errors.length)h+=`<div class="err">${c.errors.map(esc).join('<br>')}</div>`;
 if(c.flags)h+=`<details><summary>${c.flags} flag${c.flags>1?'s':''} for the reviewer</summary><div class="meta">${(c.flag_detail||[]).map(esc).join('<br>')}</div></details>`;
 return h+'</div>'}
const fam=document.getElementById('fam');[...new Set(D.cards.map(c=>c.family))].forEach(f=>{const o=document.createElement('option');o.value=o.textContent=f;fam.appendChild(o)});
function render(){const fo=document.getElementById('failOnly').checked,fv=fam.value,sv=document.getElementById('stat').value,q=document.getElementById('q').value.trim().toUpperCase();
 const cs=D.cards.filter(c=>(!fo||c.status==='fail')&&(!fv||c.family===fv)&&(!sv||c.status===sv)&&(!q||c.id.includes(q)));
 document.getElementById('count').textContent=`${cs.length} of ${D.cards.length} parts`;
 document.getElementById('grid').innerHTML=cs.map(card).join('')}
['failOnly','fam','stat','q'].forEach(id=>document.getElementById(id).addEventListener('input',render));
try{if(localStorage.getItem('tb-failOnly')==='1')document.getElementById('failOnly').checked=true}catch(e){}
document.getElementById('failOnly').addEventListener('change',e=>{try{localStorage.setItem('tb-failOnly',e.target.checked?'1':'0')}catch(_){}});
renderSummary();renderGolden();render();
</script>
</body>
</html>
"""
