"""Shop-floor documents for an assembly: the work-instruction booklet (HTML and PDF, one page
per op with a step picture), kitting sheets (pick lists per op, by partner) and the traveler
packet of a serial (ops, sign-offs, measured values, NCR references).

Step pictures: parts already built are grey, parts added at the step are coloured and drawn
part-way along their explode path (with an arrow to where they go), fixtures are shown
see-through, parts worked on again are amber, and later parts are not drawn.
"""

from __future__ import annotations

import html
from pathlib import Path

import numpy as np

from mfgr.model import ShopConfig

from . import render as R
from . import scene as scene_mod
from .draft import kits as kits_of
from .mesh import Mesh
from .model import AsmItem, AssemblyDraft, OpSignoff, SerialUnit, approval_hash_matches

CARRIED_FIXTURE_LIMIT = 12

GREY = (0.80, 0.81, 0.83)
NEW = [(0.20, 0.47, 0.85), (0.90, 0.49, 0.13), (0.18, 0.62, 0.40), (0.62, 0.32, 0.75), (0.85, 0.25, 0.35),
       (0.10, 0.60, 0.70)]
AMBER = (0.95, 0.70, 0.20)
FIXTURE = (0.40, 0.55, 0.75)

CSS = """
body{font-family:Inter,"Segoe UI",Helvetica,Arial,sans-serif;color:#1b1d21;margin:0;background:#f4f5f7}
.page{background:#fff;max-width:1000px;margin:18px auto;padding:28px 34px;border-radius:10px;
box-shadow:0 1px 3px rgba(0,0,0,.08);page-break-after:always}
h1{font-size:22px;margin:0 0 4px} h2{font-size:18px;margin:0 0 6px} .muted{color:#667085;font-size:13px}
.hdr{display:flex;justify-content:space-between;align-items:baseline;border-bottom:1px solid #e4e7ec;padding-bottom:10px;
margin-bottom:14px} .tag{display:inline-block;padding:2px 8px;border-radius:99px;background:#eef2f7;font-size:12px;
margin-right:6px} table{border-collapse:collapse;width:100%;font-size:13px;margin:8px 0}
th{text-align:left;color:#475467;font-weight:600;border-bottom:1px solid #d0d5dd;padding:6px}
td{border-bottom:1px solid #eaecf0;padding:6px;vertical-align:top} .box{width:16px;height:16px;border:1.5px solid #98a2b3;
border-radius:3px;display:inline-block} .img{border:1px solid #eaecf0;border-radius:8px;background:#fafbfc}
.grid{display:grid;grid-template-columns:1.35fr 1fr;gap:18px} .call{background:#fff8e6;border:1px solid #fde4a6;
border-radius:6px;padding:6px 10px;margin:4px 0;font-size:13px} .waiver{background:#fff1f0;border:1px solid #f5c2be;
border-left:4px solid #b42318;border-radius:6px;padding:7px 11px;margin:6px 0;font-size:13px} .stamp{color:#b42318;font-weight:700}
.sig{height:22px;border-bottom:1px solid #98a2b3;min-width:90px;display:inline-block}
@media print{body{background:#fff}.page{box-shadow:none;margin:0;border-radius:0;max-width:none}}
"""


# ---------------------------------------------------------------- step pictures

def _path_offset_world(path: list[list[float]], fly: float) -> np.ndarray:
    """Interpolate a world-frame staging offset at ``fly`` (0 = seated, 1 = staging start)
    along a v3 path polyline ending at [0, 0, 0]."""
    pts = [np.asarray(p, dtype=float) for p in path]
    if len(pts) < 2:
        return pts[0] * fly if pts else np.zeros(3)
    # Walk backward from final position pts[-1] toward pts[0] by fraction ``fly`` of total length
    rev = list(reversed(pts))
    segs = [float(np.linalg.norm(rev[i + 1] - rev[i])) for i in range(len(rev) - 1)]
    tot = sum(segs)
    if tot <= 1e-9:
        return pts[0] * fly
    want = tot * float(np.clip(fly, 0.0, 1.0))
    done = 0.0
    for i, sl in enumerate(segs):
        if done + sl >= want or i == len(segs) - 1:
            t = (want - done) / max(sl, 1e-9)
            return rev[i] + t * (rev[i + 1] - rev[i])
        done += sl
    return pts[0]


def _active_fixtures_at(d: AssemblyDraft, seq: int) -> list[str]:
    """Carried + listed active fixtures for the sub-assembly context of op ``seq``."""
    from . import support as sup

    owners = sup.op_owners(d)
    active_by_ctx: dict[str, list[str]] = {}
    for o in d.ordered_ops():
        ctx = owners.get(o.seq, d.root)
        if o.fixtures:
            active_by_ctx[ctx] = list(o.fixtures)
        cur = list(active_by_ctx.get(ctx, []))
        if o.fixtures_after_insert:
            cur = list(dict.fromkeys(cur + list(o.fixtures_after_insert)))
            active_by_ctx[ctx] = cur
        if o.seq == seq:
            return cur
    return []


def _root_item(d: AssemblyDraft) -> AsmItem:
    return d.mbom.items.get(d.root) or AsmItem(part_number=d.root, kind="assembly", description=d.root)


def _op_orientation_map(
    d: AssemblyDraft,
    owners: dict[int, str] | None = None,
) -> dict[int, tuple[str, str, np.ndarray]]:
    """Compute ``{seq: (orientation_name, label, 3x3 rotation matrix)}`` for all ops in one pass."""
    from . import support as sup

    own = owners if owners is not None else sup.op_owners(d)
    orient_by_ctx: dict[str, str] = {}
    mats: dict[str, np.ndarray] = {}
    out: dict[int, tuple[str, str, np.ndarray]] = {}
    for o in d.ordered_ops():
        ctx = own.get(o.seq, d.root)
        try:
            cur = sup.normal_orientation(o.orientation) or orient_by_ctx.get(ctx, "upright")
        except ValueError:
            cur = orient_by_ctx.get(ctx, "upright")
        orient_by_ctx[ctx] = cur
        rot = mats.setdefault(cur, sup.orientation_matrix(cur))
        out[o.seq] = (cur, sup.ORIENTATION_LABEL.get(cur, cur), rot)
    return out


def step_bodies(
    d: AssemblyDraft,
    seq: int,
    meshes: dict[str, Mesh],
    fly: float = 0.55,
    *,
    _sc: dict | None = None,
    _at: dict | None = None,
    _owners: dict[int, str] | None = None,
    _orient_map: dict[int, tuple[str, str, np.ndarray]] | None = None,
) -> tuple[list[R.Body], list]:
    """Bodies for the picture of op ``seq`` and the arrows (from, to, line_id) of the parts or
    sub-assemblies it adds.

    Matches StepPlayer semantics:
    * Ancestor sub-assemblies outside the current op's owner prefix are hidden until the op
      that joins/consumes them (``anc_step <= seq``).
    * When an op consumes a completed sub-assembly, all its descendant bodies highlight in the
      sub-assembly's colour and explode along its v3 path / approach.
    * Honors v3 ``op.paths``, ``move_with``, carried fixtures, fixture ``placement`` and ``box_mm``.
    """
    from . import support as sup

    sc = _sc if _sc is not None else scene_mod.scene(d, {pn: m.bounds for pn, m in meshes.items()})
    at = _at if _at is not None else scene_mod.op_of_line(d)
    owners = _owners if _owners is not None else sup.op_owners(d)
    op = d.op(seq)
    works = set(op.works_on) if op else set()
    prefix = _owner_prefix(d, seq, sc["instances"], _owners=owners)
    _, _, rot = _op_orientation(d, seq, _owners=owners, _orient_map=_orient_map)
    bodies: list[R.Body] = []
    arrows: list = []
    colour_of: dict[str, tuple[float, float, float]] = {}
    subasm_added: dict[str, tuple[list[np.ndarray], np.ndarray]] = {}

    for inst in sc["instances"]:
        if prefix and not inst["id"].startswith(prefix):
            continue  # a sub-assembly step shows that sub-assembly (its first occurrence) only
        rel = inst["id"][len(prefix):] if prefix else inst["id"]
        segs = rel.split("/")
        # Require every ancestor sub-assembly line outside prefix to be joined at <= seq
        hidden = False
        join_anc: str | None = None
        for anc in segs[:-1]:
            anc_st = at.get(anc)
            if anc_st is not None and anc_st > seq:
                hidden = True
                break
            if anc_st == seq:
                join_anc = anc
        if hidden:
            continue
        st = inst["step"]
        m = meshes.get(inst["item"])
        if m is None or st is None or st > seq:
            continue
        M = np.asarray(inst["matrix"], dtype=float).reshape(4, 4)
        added_line = join_anc if join_anc is not None else (inst["line"] if st == seq else None)
        if added_line is not None:
            col = colour_of.setdefault(added_line, NEW[len(colour_of) % len(NEW)])
            path = None
            if op is not None:
                lead = op.move_with.get(added_line, added_line)
                path = op.paths.get(added_line) or op.paths.get(lead)
            if path and len(path) >= 2:
                off = rot.T @ _path_offset_world(path, fly)
            elif op is not None and added_line in op.approach:
                off = np.asarray(op.approach[added_line], dtype=float) * fly
            else:
                off = np.asarray(inst["approach"], dtype=float) * fly
            M2 = M.copy()
            M2[:3, 3] += off
            mm = m.transformed(M2.reshape(-1).tolist())
            bodies.append(R.Body(mm, R.Style(rgb=col, edge=(0.1, 0.1, 0.12), edge_w=0.22), key=added_line))
            lo, hi = mm.bounds
            c = (lo + hi) / 2
            if join_anc is not None:
                subasm_added.setdefault(added_line, ([], off))[0].append(c)
            else:
                arrows.append((c, c - off, added_line))
        else:
            hit = inst["line"] in works or any(x in works for x in inst["id"].split("/"))
            bodies.append(R.Body(m.transformed(M.reshape(-1).tolist()),
                                 R.Style(rgb=AMBER if hit else GREY, edge=(0.35, 0.36, 0.40), edge_w=0.15),
                                 key=inst["line"]))

    for added_line, (ctrs, off) in subasm_added.items():
        c = np.mean(ctrs, axis=0)
        arrows.append((c, c - off, added_line))

    for f in _active_fixtures_at(d, seq):
        it = d.mbom.items.get(f)
        fm = meshes.get(f)
        if fm is None and it is not None and it.box_mm:
            fm = sup._box_mesh(it.box_mm)
        if fm is not None:
            if it is not None and it.placement:
                fm = fm.transformed(it.placement)
            bodies.append(R.Body(fm, R.Style(rgb=FIXTURE, edge=(0.3, 0.4, 0.6), edge_w=0.12, alpha=0.35), key=f))
    return bodies, arrows


def _owner_prefix(d: AssemblyDraft, seq: int | None, insts: list, *, _owners: dict[int, str] | None = None) -> str:
    """Instance-id prefix of the first occurrence of the sub-assembly op ``seq`` builds
    ("" for the top level)."""
    from .rollup import op_owner

    owners = _owners if _owners is not None else op_owner(d)
    owner = owners.get(seq) if seq is not None else None
    if not owner or owner == d.root:
        return ""
    lines = {ln.id for ln in d.mbom.lines if ln.child == owner}
    for inst in insts:
        parts = (inst["id"] if isinstance(inst, dict) else inst.id).split("/")
        for k, lid in enumerate(parts[:-1]):
            if lid in lines:
                return "/".join(parts[:k + 1]) + "/"
    return ""


def finished_bodies(
    d: AssemblyDraft,
    meshes: dict[str, Mesh],
    seq: int | None = None,
    *,
    _insts: list | None = None,
    _owners: dict[int, str] | None = None,
) -> list[R.Body]:
    out = []
    insts = _insts if _insts is not None else scene_mod.instances(d.mbom)
    prefix = _owner_prefix(d, seq, insts, _owners=_owners)
    for inst in insts:
        if prefix and not inst.id.startswith(prefix):
            continue
        m = meshes.get(inst.item)
        if m is not None:
            out.append(R.Body(m.transformed(inst.matrix), R.Style(rgb=GREY), key=inst.line.id))
    return out


def _op_orientation(
    d: AssemblyDraft,
    seq: int,
    *,
    _owners: dict[int, str] | None = None,
    _orient_map: dict[int, tuple[str, str, np.ndarray]] | None = None,
) -> tuple[str, str, np.ndarray]:
    """Return ``(orientation_name, label, 3x3 rotation matrix)`` active at op ``seq``."""
    from . import support as sup

    omap = _orient_map if _orient_map is not None else _op_orientation_map(d, owners=_owners)
    return omap.get(seq, ("upright", sup.ORIENTATION_LABEL.get("upright", "upright"), sup.orientation_matrix("upright")))


def step_view_dir(d: AssemblyDraft, seq: int) -> np.ndarray:
    """Builder's-side camera direction (world frame, from the work toward the eye) for op ``seq``."""
    from . import collide

    op = d.op(seq)
    if op is not None and op.camera:
        side = op.camera.get("side")
        if side and str(side).lower() in collide.SIDES:
            return np.asarray(collide.SIDES[str(side).lower()], dtype=float)
        frm = op.camera.get("from")
        if frm and len(frm) == 3:
            return np.asarray(frm, dtype=float)
    if op is not None and op.paths:
        sx, sy = 0.0, 0.0
        for pts in op.paths.values():
            if pts and len(pts[0]) == 3:
                n = float(np.hypot(pts[0][0], pts[0][1]))
                if n > 1.0:
                    sx += pts[0][0] / n
                    sy += pts[0][1] / n
        hn = float(np.hypot(sx, sy))
        if hn >= 0.5:
            return np.array([sx / hn + 0.35 * (sy / hn), sy / hn - 0.35 * (sx / hn), 0.9], dtype=float)
    return np.array([1.0, -1.25, 0.95], dtype=float)


def _orient_bodies(bodies: list[R.Body], rot: np.ndarray) -> list[R.Body]:
    if np.allclose(rot, np.eye(3)):
        return bodies
    M = np.eye(4)
    M[:3, :3] = rot
    m_list = M.reshape(-1).tolist()
    return [R.Body(b.mesh.transformed(m_list), b.style, key=b.key) for b in bodies]


def step_svg(d: AssemblyDraft, seq: int, meshes: dict[str, Mesh], width: int = 620, height: int = 420) -> str:
    bodies, arrows = step_bodies(d, seq, meshes)
    if not bodies:
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" '
                f'height="{height}"><text x="50%" y="50%" text-anchor="middle" fill="#98a2b3" '
                'font-family="Helvetica" font-size="14">No models for this step</text></svg>')
    _, _, rot = _op_orientation(d, seq)
    vdir = step_view_dir(d, seq)
    obodies = _orient_bodies(bodies, rot)
    ofin = _orient_bodies(finished_bodies(d, meshes, seq), rot)
    anchors: dict[int, tuple[float, float]] = {}
    items = R.render(obodies, max_faces_per_body=1500, resolution=900, anchors=anchors, view_dir=vdir)
    fit_items = R.render(ofin + obodies, max_faces_per_body=200, resolution=200, view_dir=vdir)
    finds = {ln.id: ln.find for ln in d.mbom.lines}
    labels, seen = [], set()
    for bi, b in enumerate(obodies):
        if bi in anchors and b.key in finds and b.key not in seen and any(a[2] == b.key for a in arrows):
            seen.add(b.key)
            labels.append((anchors[bi][0], anchors[bi][1], str(finds[b.key])))
    svg = R.to_svg(items, width, height, pad=16, labels=labels, fit_items=fit_items)
    # arrows from where a new part is drawn to where it goes (in the oriented world frame)
    s, dx, dy = R.fit(fit_items, (0, 0, width, height), 16)
    marks = []
    for a, b, _ in arrows:
        pa, pb = R.project_pts(np.asarray([rot @ np.asarray(a), rot @ np.asarray(b)]), view_dir=vdir)
        x1, y1 = pa[0] * s + dx, height - (pa[1] * s + dy)
        x2, y2 = pb[0] * s + dx, height - (pb[1] * s + dy)
        if abs(x2 - x1) + abs(y2 - y1) < 6:
            continue
        marks.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="#2f6fd6" '
                     'stroke-width="1.4" stroke-dasharray="5 4" marker-end="url(#ah)"/>')
    defs = ('<defs><marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
            'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#2f6fd6"/></marker></defs>')
    i = svg.find(">") + 1
    j = svg.rfind("</svg>")
    return svg[:i] + defs + svg[i:j] + "".join(marks) + svg[j:]


# ---------------------------------------------------------------- shared rows

def op_rows(d: AssemblyDraft, seq: int, *, _kits: list[dict] | None = None) -> list[dict]:
    op = d.op(seq)
    kit_by_line = {}
    for k in (_kits if _kits is not None else kits_of(d)):
        if k["seq"] == seq:
            kit_by_line = {r["line"]: r for r in k["rows"]}
            break
    out = []
    for c in op.consumes if op else []:
        ln = d.mbom.line(c.line)
        if ln is None:
            continue
        it = d.mbom.items.get(ln.child)
        loc = op.locate.get(ln.id)
        kr = kit_by_line.get(ln.id, {})
        if it is None:
            out.append({
                "find": ln.find, "part_number": ln.child,
                "description": f"[missing MBOM item {ln.child}]", "qty": c.qty,
                "unit": ln.unit, "kind": "part", "line": ln.id,
                "location": kr.get("location") or "stores",
                "basis": kr.get("basis"),
                "located": loc.sentence().removeprefix("Located by: ") if loc else "",
            })
            continue
        out.append({"find": ln.find, "part_number": it.part_number, "description": it.description, "qty": c.qty,
                    "unit": ln.unit, "kind": it.kind, "line": ln.id,
                    "location": kr.get("location") or it.location or "stores",
                    "basis": kr.get("basis"),
                    "located": loc.sentence().removeprefix("Located by: ") if loc else ""})
    return out


def _wc_name(shop: ShopConfig | None, wc: str) -> str:
    w = next((x for x in (shop.work_centers if shop else []) if x.id == wc), None)
    return f"{wc} {w.name}" if w else (wc or "no work centre")


def is_approval_valid(d: AssemblyDraft) -> bool:
    """True only when status is approved/released AND approval_sha256 matches current draft content."""
    return bool(
        d.status in ("approved", "released")
        and (d.approved_by or "").strip()
        and (d.approved_at or "").strip()
        and (d.approval_sha256 or "").strip()
        and approval_hash_matches(d, d.approval_sha256)
    )


def _status(d: AssemblyDraft) -> str:
    if d.status in ("approved", "released"):
        if is_approval_valid(d):
            at_str = (d.approved_at or "unset")[:16].replace("T", " ")
            sha_str = (d.approval_sha256 or "unhashed")[:12]
            return f"Approved by {d.approved_by} at {at_str} (content {sha_str})"
        return "APPROVAL STALE: draft changed after approval — not for the floor"
    return "NOT APPROVED: review copy, not for the floor"


def _e(s) -> str:
    return html.escape(str(s if s is not None else ""))


def _waiver_scope(w) -> str:
    eff_op = w.op_seq if w.op_seq is not None else w.op
    part_ref = (getattr(w, "part_ref", "") or "").strip()
    if eff_op is not None and part_ref:
        return f"op {eff_op}:{part_ref}"
    if eff_op is not None:
        return f"op {eff_op}"
    return w.ref or part_ref or "assembly-wide"


def _waiver_html(w) -> str:
    scope = _waiver_scope(w)
    role_s = f" ({_e(w.role)})" if getattr(w, "role", "") else ""
    at_s = (w.at or "")[:10]
    return (f'<div class="waiver"><span class="stamp">WAIVER {_e(w.id)} ({_e(w.gate)})</span> '
            f'[{_e(scope)}]: {_e(w.reason)} &mdash; waived by <b>{_e(w.by)}</b>{role_s} '
            f'<span class="muted">({_e(at_s)})</span></div>')


def _waivers_summary_html(d: AssemblyDraft) -> str:
    if not d.waivers:
        return ""
    rows = []
    for w in d.waivers:
        scope = _waiver_scope(w)
        by_txt = f"{w.by} ({w.role})" if getattr(w, "role", "") else w.by
        at_s = (w.at or "")[:10]
        rows.append(
            f"<tr><td><b>{_e(w.id)}</b></td><td>{_e(w.gate)}</td>"
            f"<td>{_e(scope)}</td>"
            f"<td>{_e(w.reason)}</td><td>{_e(by_txt)}</td><td>{_e(at_s)}</td></tr>"
        )
    return ("<h3>Release gate waivers</h3><table><tr><th>ID</th><th>Gate</th><th>Scope</th>"
            f"<th>Reason</th><th>Waived by</th><th>Date</th></tr>{''.join(rows)}</table>")


def _op_time_label(o, bom) -> str:
    attended = o.setup_min + o.labour_min(bom)
    run_tot = o.setup_min + o.run_min(bom)
    cure = float(o.unattended_cure_min or 0.0) + (float(o.fixed_min) if o.kind == "cure" else 0.0)
    if cure > 0 and attended > 0:
        return f"{attended:.0f} min attended + {cure:.0f} min cure"
    if cure > 0:
        return f"{cure:.0f} min cure (unattended)"
    if abs(run_tot - attended) >= 0.5:
        return f"{attended:.0f} min attended ({run_tot:.0f} min run)"
    return f"{attended:.0f} min attended"


# ---------------------------------------------------------------- work instructions

def _format_carried_fixtures(carried: list[dict], limit: int = CARRIED_FIXTURE_LIMIT, *, html_escape: bool = False) -> str:
    if not carried:
        return ""
    shown_items = [(_e(f["part_number"]) if html_escape else str(f["part_number"])) for f in carried[:limit]]
    extra = f" (+{len(carried) - limit} more)" if len(carried) > limit else ""
    return ", ".join(shown_items) + extra


def _active_kits(d: AssemblyDraft, partner: str | None = None, *, group_by: str = "op") -> list[tuple[str, list[dict]]]:
    ks = [
        k for k in kits_of(d)
        if (partner is None or k["partner"] == partner)
        and (k["rows"] or k.get("fixtures_stage") or k.get("fixtures_return"))
    ]
    if group_by == "partner":
        by: dict[str, list[dict]] = {}
        for k in ks:
            by.setdefault(k["partner"] or "Unassigned", []).append(k)
        return list(by.items())
    return [(f"Op {k['seq']}: {k['title']}", [k]) for k in ks]


def booklet_html(d: AssemblyDraft, meshes: dict[str, Mesh], shop: ShopConfig | None = None,
                 assembly: str | None = None) -> str:
    """The work instructions; ``assembly``: only the ops that build that sub-assembly."""
    from . import support as sup
    from .checks import waivers_for_op
    from .rollup import op_owner

    owner = op_owner(d)
    sup_owners = sup.op_owners(d)
    orient_map = _op_orientation_map(d, owners=sup_owners)
    ops = [o for o in d.ordered_ops() if assembly is None or owner[o.seq] == assembly]
    all_kits = kits_of(d)
    kit_by_seq = {k["seq"]: k for k in all_kits}
    root = _root_item(d)
    approved = is_approval_valid(d)
    if approved:
        stamp = ""
    elif d.status in ("approved", "released"):
        stamp = '<div class="stamp">APPROVAL STALE — NOT APPROVED</div>'
    else:
        stamp = '<div class="stamp">NOT APPROVED</div>'
    pages = [f'<div class="page"><div class="hdr"><div><h1>Work instructions: {_e(root.description or d.root)}</h1>'
             f'<div class="muted">{_e(d.root)} rev {_e(d.revision)} &middot; {len(ops)} ops &middot; '
             f'{_e(_status(d))}</div></div>{stamp}</div>'
             f'<div class="img">{_finished_svg(d, meshes)}</div>'
             + _waivers_summary_html(d)
             + '<table><tr><th>Op</th><th>Step</th><th>Work centre</th><th>Partner</th><th>Parts</th><th>Time</th></tr>'
             + "".join(f"<tr><td>{o.seq}</td><td>{_e(o.title)}</td><td>{_e(_wc_name(shop, o.work_center_id))}</td>"
                       f"<td>{_e(o.partner or '')}</td><td>{len(o.consumes)}</td>"
                       f"<td>{_e(_op_time_label(o, d.mbom))}</td></tr>" for o in ops)
             + "</table></div>"]
    for o in ops:
        rows = op_rows(d, o.seq, _kits=all_kits)
        kinfo = kit_by_seq.get(o.seq, {})
        _, orient_lbl, _ = _op_orientation(d, o.seq, _orient_map=orient_map)
        stage_fx = kinfo.get("fixtures_stage") or []
        return_fx = kinfo.get("fixtures_return") or []
        carried_fx = kinfo.get("fixtures_carried") or []
        fx_rows = "".join(
            f"<tr><td>FX+</td><td>{_e(f['part_number'])}</td><td>{_e(f['description'] or f['part_number'])} "
            "<span class='tag'>stage fixture</span></td><td>1 ea</td><td>tooling (stage)</td><td></td></tr>"
            for f in stage_fx
        ) + "".join(
            f"<tr><td>FX-</td><td>{_e(f['part_number'])}</td><td>{_e(f['description'] or f['part_number'])} "
            "<span class='tag'>return fixture</span></td><td>1 ea</td><td>tooling (return)</td><td></td></tr>"
            for f in return_fx
        )
        parts = "".join(
            f"<tr><td>{_e(r['find'])}</td><td>{_e(r['part_number'])}</td><td>{_e(r['description'])}</td>"
            f"<td>{r['qty']:g} {_e(r['unit'])}"
            + (f" <span class='muted'>by {_e(r['basis'])}</span>" if r.get("basis") and r["basis"] != "each" else "")
            + f"</td><td>{_e(r['location'])}</td><td>{_e(r['located'])}</td></tr>"
            for r in rows
        ) + fx_rows or '<tr><td colspan="6" class="muted">No parts or delta fixtures kitted at this step</td></tr>'
        ips = "".join(f"<tr><td>{_e(ip.id)}</td><td>{_e(ip.characteristic)}</td><td>{_e(ip.method or '')}</td>"
                      f"<td>{_e(ip.limit_label())}</td></tr>" for ip in o.inspection)
        fx_parts = []
        if stage_fx:
            fx_parts.append("Stage: " + ", ".join(_e(f"{f['part_number']} {f['description']}".strip()) for f in stage_fx))
        if carried_fx:
            fx_parts.append(f"Carried ({len(carried_fx)}): " + _format_carried_fixtures(carried_fx, html_escape=True))
        if return_fx:
            fx_parts.append("Return: " + ", ".join(_e(f"{f['part_number']} {f['description']}".strip()) for f in return_fx))
        fx = " &middot; ".join(fx_parts)
        calls = "".join(f'<div class="call">{_e(c)}</div>' for c in o.callouts)
        waivs = "".join(_waiver_html(w) for w in waivers_for_op(d, o.seq))
        meth = "".join(f"<tr><th>{_e(k)}</th><td>{_e(v)}</td></tr>" for k, v in (o.method.rows() if o.method else []))
        pages.append(
            f'<div class="page"><div class="hdr"><div><h2>Op {o.seq} &middot; {_e(o.title)}</h2>'
            f'<span class="tag">{_e(_wc_name(shop, o.work_center_id))}</span>'
            f'<span class="tag">Orientation: {_e(orient_lbl)}</span>'
            + (f'<span class="tag">{_e(o.partner)}</span>' if o.partner else "")
            + f'<span class="tag">{_e(_op_time_label(o, d.mbom))}</span></div>{stamp}</div>'
            f'<div class="grid"><div class="img">{step_svg(d, o.seq, meshes)}</div><div>'
            + (f"<p>{_e(o.text)}</p>" if o.text else "")
            + calls
            + waivs
            + (f"<p><b>Fixtures:</b> {fx}</p>" if fx else ("<p class='muted'>Free-hand (no fixture)</p>"
                                                           if o.freehand else ""))
            + (f"<h3>Method</h3><table class='method'>{meth}</table>" if meth else "")
            + "</div></div>"
            f"<h3>Kit list &amp; parts added</h3><table><tr><th>Find</th><th>Part number</th><th>Description</th>"
            f"<th>Qty</th><th>Location</th><th>Located by</th></tr>{parts}</table>"
            + (f"<h3>Inspection</h3><table><tr><th>Id</th><th>Check</th><th>Method</th><th>Limit</th></tr>{ips}"
               "</table>" if ips else "")
            + "</div>")
    return (f"<!doctype html><html><head><meta charset='utf-8'><title>Work instructions {_e(d.root)}</title>"
            f"<style>{CSS}</style></head><body>{''.join(pages)}</body></html>")


def _finished_svg(d: AssemblyDraft, meshes: dict[str, Mesh]) -> str:
    b = finished_bodies(d, meshes)
    if not b:
        return ""
    return R.to_svg(R.render(b, max_faces_per_body=1500, resolution=900), 900, 380, pad=14)


def _pdf_canvas(path: Path, title: str, shop: ShopConfig | None):
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=landscape(A4))
    c.setTitle(title)
    t = shop.title_block if shop else None
    c.setCreator((t.pdf_creator if t else None) or "mfgr assembly")
    if t and t.pdf_producer:
        c.setProducer(t.pdf_producer)
    if t and t.pdf_author:
        c.setAuthor(t.pdf_author)
    return c, landscape(A4)


def _watermark(c, W, H, text: str) -> None:
    c.saveState()
    c.setFillColorRGB(0.75, 0.0, 0.0, alpha=0.10)
    size = 56 if len(text) > 16 else 84
    c.setFont("Helvetica-Bold", size)
    c.translate(W / 2, H / 2)
    c.rotate(28)
    c.drawCentredString(0, -size * 0.3, text)
    c.restoreState()


def _pdf_styles():
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle

    ink = colors.Color(0.11, 0.12, 0.15)
    muted = colors.Color(0.38, 0.42, 0.48)
    red = colors.Color(0.71, 0.14, 0.09)
    amber_ink = colors.Color(0.45, 0.25, 0.02)
    return {
        "h1": ParagraphStyle("ot_h1", fontName="Helvetica-Bold", fontSize=14, leading=18, textColor=ink,
                             spaceAfter=4, splitLongWords=1, keepWithNext=True),
        "h2": ParagraphStyle("ot_h2", fontName="Helvetica-Bold", fontSize=11.5, leading=15, textColor=ink,
                             spaceAfter=3, splitLongWords=1, keepWithNext=True),
        "h3": ParagraphStyle("ot_h3", fontName="Helvetica-Bold", fontSize=9.2, leading=12.5, textColor=ink,
                             spaceBefore=6, spaceAfter=3, splitLongWords=1, keepWithNext=True),
        "sub": ParagraphStyle("ot_sub", fontName="Helvetica", fontSize=8.5, leading=11.5, textColor=muted,
                              spaceAfter=4, splitLongWords=1),
        "body": ParagraphStyle("ot_body", fontName="Helvetica", fontSize=8.5, leading=11.5, textColor=ink,
                               spaceAfter=3, splitLongWords=1),
        "callout": ParagraphStyle("ot_call", fontName="Helvetica-Bold", fontSize=8.2, leading=11.2,
                                  textColor=amber_ink, backColor=colors.Color(1.0, 0.97, 0.90),
                                  borderColor=colors.Color(0.95, 0.84, 0.56), borderWidth=0.6,
                                  borderPadding=3, spaceAfter=3, splitLongWords=1),
        "waiver": ParagraphStyle("ot_waiv", fontName="Helvetica-Bold", fontSize=8.2, leading=11.2,
                                 textColor=red, backColor=colors.Color(1.0, 0.94, 0.94),
                                 borderColor=colors.Color(0.92, 0.65, 0.63), borderWidth=0.6,
                                 borderPadding=3, spaceAfter=3, splitLongWords=1),
        "th": ParagraphStyle("ot_th", fontName="Helvetica-Bold", fontSize=7.8, leading=10.5, textColor=ink,
                             splitLongWords=1),
        "td": ParagraphStyle("ot_td", fontName="Helvetica", fontSize=7.8, leading=10.8, textColor=ink,
                             splitLongWords=1),
        "td_bold": ParagraphStyle("ot_tdb", fontName="Helvetica-Bold", fontSize=7.8, leading=10.8, textColor=ink,
                                  splitLongWords=1),
        "td_red": ParagraphStyle("ot_tdr", fontName="Helvetica-Bold", fontSize=7.8, leading=10.8, textColor=red,
                                 splitLongWords=1),
        "td_muted": ParagraphStyle("ot_tdm", fontName="Helvetica", fontSize=7.5, leading=10.3, textColor=muted,
                                   splitLongWords=1),
    }


def _p(text, style, *, bold: bool = False):
    from reportlab.platypus import Paragraph

    esc = html.escape(str(text if text is not None else "")).replace("\n", "<br/>")
    return Paragraph(f"<b>{esc}</b>" if bold else esc, style)


def _make_render_flowable(items, width: float, height: float, fit_items=None, pad: float = 4.0):
    from reportlab.platypus import Flowable

    class _RenderBox(Flowable):
        def __init__(self):
            super().__init__()
            self.width = width
            self.height = height

        def draw(self):
            self.canv.saveState()
            self.canv.setStrokeColorRGB(0.84, 0.87, 0.90)
            self.canv.setFillColorRGB(0.985, 0.988, 0.992)
            self.canv.setLineWidth(0.5)
            self.canv.roundRect(0, 0, self.width, self.height, 4, stroke=1, fill=1)
            if items:
                R.draw_reportlab(self.canv, items, (0, 0, self.width, self.height), pad=pad, fit_items=fit_items)
            else:
                self.canv.setFillColorRGB(0.52, 0.56, 0.62)
                self.canv.setFont("Helvetica", 9)
                self.canv.drawCentredString(self.width / 2, self.height / 2, "No 3D models for this step")
            self.canv.restoreState()

    return _RenderBox()


def _styled_table(header: list[str], rows: list[list], col_widths: list[float], st: dict):
    from reportlab.lib import colors
    from reportlab.platypus import Table, TableStyle

    data = [[_p(h, st["th"]) for h in header]] + rows
    tbl = Table(data, colWidths=col_widths, repeatRows=1)
    tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.Color(0.94, 0.95, 0.97)),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.Color(0.75, 0.78, 0.82)),
        ("LINEBELOW", (0, 1), (-1, -1), 0.35, colors.Color(0.87, 0.89, 0.91)),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    return tbl


def _apply_pdf_meta(c, shop: ShopConfig | None) -> None:
    t = shop.title_block if shop else None
    c.setCreator((t.pdf_creator if t else None) or "mfgr assembly")
    if t and t.pdf_producer:
        c.setProducer(t.pdf_producer)
    if t and t.pdf_author:
        c.setAuthor(t.pdf_author)


def _waiver_rows_pdf(d: AssemblyDraft, st: dict) -> list[list]:
    out = []
    for w in d.waivers:
        scope = _waiver_scope(w)
        by_txt = f"{w.by} ({w.role})" if getattr(w, "role", "") else w.by
        out.append([_p(w.id, st["td_bold"]), _p(w.gate, st["td"]), _p(scope, st["td"]),
                    _p(w.reason, st["td"]), _p(by_txt, st["td"]), _p((w.at or "")[:10], st["td"])])
    return out


def _fit_items_from_bodies(bodies: list[R.Body], view_dir=None) -> list[R.Item2D]:
    """Compute 2D projected bounding-box corners of ``bodies`` in <1 ms without rasterizing."""
    if not bodies:
        return []
    corners_list = []
    for b in bodies:
        lo, hi = b.mesh.bounds
        xs = (lo[0], hi[0])
        ys = (lo[1], hi[1])
        zs = (lo[2], hi[2])
        corners_list.append(np.array([(x, y, z) for x in xs for y in ys for z in zs], dtype=float))
    pts3 = np.vstack(corners_list)
    pts2 = R.project_pts(pts3, view_dir=view_dir)
    mn = pts2.min(axis=0)
    mx = pts2.max(axis=0)
    return [R.Item2D(kind="edge", pts=[(float(mn[0]), float(mn[1])), (float(mx[0]), float(mx[1]))], rgb=(0.0, 0.0, 0.0), depth=0.0)]


def booklet_pdf(d: AssemblyDraft, meshes: dict[str, Mesh], path: str | Path, shop: ShopConfig | None = None) -> Path:
    """Landscape A4 PDF work-instruction booklet with dynamic ReportLab Platypus pagination:
    zero hardcoded y-overprints, wrapped Fixtures/Method/Located-by, complete Inspection rows
    and delta fixture kit tables."""
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.platypus import PageBreak, SimpleDocTemplate, Spacer, Table, TableStyle

    from . import support as sup
    from .checks import waivers_for_op

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    W, H = landscape(A4)
    lm, rm, tm, bm = 28.0, 28.0, 32.0, 34.0
    usable_w = W - lm - rm
    st = _pdf_styles()
    approved = is_approval_valid(d)
    root = _root_item(d)
    all_kits = kits_of(d)
    kit_by_seq = {k["seq"]: k for k in all_kits}
    # Pre-compute shared scene, line-op map, owners, orientations and pre-decimated meshes once per booklet
    book_meshes = {k: R._decimate_for_render(m, 180) if len(m.f) > 180 else m for k, m in meshes.items()}
    sc_once = scene_mod.scene(d, {pn: m.bounds for pn, m in book_meshes.items()})
    at_once = scene_mod.op_of_line(d)
    owners_once = sup.op_owners(d)
    orient_once = _op_orientation_map(d, owners=owners_once)
    insts_once = scene_mod.instances(d.mbom)
    fin_all_bodies = finished_bodies(d, book_meshes, _insts=insts_once, _owners=owners_once)
    fit_all = _fit_items_from_bodies(fin_all_bodies)

    def _on_page(c, doc):
        _apply_pdf_meta(c, shop)
        c.saveState()
        c.setFont("Helvetica", 7.5)
        c.setFillColorRGB(0.4, 0.42, 0.47)
        c.drawString(lm, 16, f"{d.root} rev {d.revision} | assembly {d.id} | {_status(d)}")
        c.drawRightString(W - rm, 16, f"page {doc.page}")
        c.restoreState()
        if not approved:
            _watermark(c, W, H, "NOT APPROVED")

    story = []
    # ---- Cover page(s)
    story.append(_p(f"Work instructions: {root.description or d.root}", st["h1"]))
    story.append(_p(f"{d.root} rev {d.revision}  |  {len(d.operations)} ops  |  {_status(d)}", st["sub"]))
    if fit_all:
        cov_items = R.render(fin_all_bodies, max_faces_per_body=450, resolution=540)
        story.append(_make_render_flowable(cov_items, usable_w, 210.0))
        story.append(Spacer(1, 8))
    if d.waivers:
        story.append(_p("Release gate waivers", st["h3"]))
        story.append(_styled_table(
            ["ID", "Gate", "Scope", "Reason", "Waived by", "Date"],
            _waiver_rows_pdf(d, st),
            [44, 54, 88, usable_w - 376, 120, 70],
            st,
        ))
        story.append(Spacer(1, 8))
    op_index_rows = [
        [_p(o.seq, st["td_bold"]), _p(o.title, st["td"]), _p(_wc_name(shop, o.work_center_id), st["td"]),
         _p(o.partner or "", st["td"]), _p(len(o.consumes), st["td"]), _p(_op_time_label(o, d.mbom), st["td"])]
        for o in d.ordered_ops()
    ]
    story.append(_styled_table(
        ["Op", "Step", "Work centre", "Partner", "Parts", "Est. time"],
        op_index_rows,
        [36, usable_w - 436, 155, 105, 40, 100],
        st,
    ))

    # ---- Per-op pages (dynamic flowing layout — NEVER collides or clips!)
    for o in d.ordered_ops():
        story.append(PageBreak())
        _, orient_lbl, rot = _op_orientation(d, o.seq, _orient_map=orient_once)
        vdir = step_view_dir(d, o.seq)
        kinfo = kit_by_seq.get(o.seq, {})
        stage_fx = kinfo.get("fixtures_stage") or []
        return_fx = kinfo.get("fixtures_return") or []
        carried_fx = kinfo.get("fixtures_carried") or []

        story.append(_p(f"Op {o.seq}  —  {o.title}", st["h2"]))
        meta_bits = [_wc_name(shop, o.work_center_id), f"Orientation: {orient_lbl}"]
        if o.partner:
            meta_bits.append(o.partner)
        meta_bits.append(_op_time_label(o, d.mbom))
        story.append(_p("   |   ".join(meta_bits), st["sub"]))

        # Top 2-column block: left = step picture, right = text / callouts / waivers / wrapped fixtures
        pic_w = round(usable_w * 0.54, 1)
        info_w = usable_w - pic_w - 10.0
        bodies, _ = step_bodies(
            d, o.seq, book_meshes,
            _sc=sc_once, _at=at_once, _owners=owners_once, _orient_map=orient_once,
        )
        if bodies:
            obodies = _orient_bodies(bodies, rot)
            ofin = _orient_bodies(finished_bodies(d, book_meshes, o.seq, _insts=insts_once, _owners=owners_once), rot)
            fit_op = _fit_items_from_bodies(ofin + obodies, view_dir=vdir)
            rendered = R.render(obodies, max_faces_per_body=180, resolution=220, view_dir=vdir)
            pic_flow = _make_render_flowable(rendered, pic_w, 215.0, fit_items=fit_op or fit_all or None)
        else:
            pic_flow = _make_render_flowable([], pic_w, 110.0)

        right_flow = []
        if o.text:
            right_flow.append(_p(o.text, st["body"]))
        for cl in o.callouts:
            right_flow.append(_p(f"> {cl}", st["callout"]))
        for w in waivers_for_op(d, o.seq):
            role_s = f" ({w.role})" if getattr(w, "role", "") else ""
            right_flow.append(_p(f"WAIVER {w.id} ({w.gate}): {w.reason} — {w.by}{role_s} ({(w.at or '')[:10]})", st["waiver"]))
        fx_bits = []
        if stage_fx:
            fx_bits.append(f"Stage ({len(stage_fx)}): " + _format_carried_fixtures(stage_fx))
        if carried_fx:
            fx_bits.append(f"Carried ({len(carried_fx)}): " + _format_carried_fixtures(carried_fx))
        if return_fx:
            fx_bits.append(f"Return ({len(return_fx)}): " + _format_carried_fixtures(return_fx))
        if fx_bits:
            right_flow.append(_p("Fixtures: " + " | ".join(fx_bits), st["body"]))
        elif o.freehand:
            right_flow.append(_p("Free-hand (no fixture)", st["td_muted"]))
        if not right_flow:
            right_flow.append(_p("Follow standard shop procedure.", st["td_muted"]))

        top_tbl = Table([[pic_flow, right_flow]], colWidths=[pic_w, info_w + 10.0])
        top_tbl.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (0, 0), 0),
            ("RIGHTPADDING", (0, 0), (0, 0), 8),
            ("LEFTPADDING", (1, 0), (1, 0), 2),
            ("RIGHTPADDING", (1, 0), (1, 0), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ]))
        story.append(top_tbl)
        story.append(Spacer(1, 6))

        # Method table (flows cleanly below the top block)
        if o.method and o.method.rows():
            story.append(_p("Method", st["h3"]))
            m_rows = [[_p(k, st["td_bold"]), _p(v, st["td"])] for k, v in o.method.rows()]
            story.append(_styled_table(["Field", "Instruction"], m_rows, [96.0, usable_w - 96.0], st))
            story.append(Spacer(1, 4))

        # Located by table
        rows_data = op_rows(d, o.seq)
        located = [(r["description"] or r["part_number"], r["located"]) for r in rows_data if r["located"]]
        if located:
            story.append(_p("Located by", st["h3"]))
            loc_rows = [[_p(what, st["td_bold"]), _p(how, st["td"])] for what, how in located]
            story.append(_styled_table(["Part", "Locating method"], loc_rows, [200.0, usable_w - 200.0], st))
            story.append(Spacer(1, 4))

        # Inspection table — EVERY inspection row included with full method/gauge & numeric limits!
        if o.inspection:
            story.append(_p("Inspection", st["h3"]))
            ip_rows = [
                [_p(ip.id, st["td_bold"]), _p(ip.characteristic, st["td"]),
                 _p(ip.method or "-", st["td"]), _p(ip.limit_label() or "-", st["td"])]
                for ip in o.inspection
            ]
            story.append(_styled_table(
                ["Id", "Characteristic", "Method / Gauge", "Limit"],
                ip_rows,
                [70.0, 290.0, 175.0, usable_w - 535.0],
                st,
            ))
            story.append(Spacer(1, 4))

        # Kit list & parts added (delta fixture picks ONLY, zero row truncation!)
        story.append(_p("Kit list & parts added", st["h3"]))
        kit_rows = [
            [_p(r["find"], st["td"]), _p(r["part_number"], st["td_bold"]), _p(r["description"], st["td"]),
             _p(f"{r['qty']:g} {r['unit']}", st["td"]), _p(r["location"], st["td"])]
            for r in rows_data
        ]
        for fx in stage_fx:
            kit_rows.append([
                _p("FX+", st["td_bold"]), _p(fx["part_number"], st["td_bold"]),
                _p(f"{fx['description'] or fx['part_number']} (stage fixture)", st["td"]),
                _p("1 ea", st["td"]), _p("tooling (stage)", st["td"]),
            ])
        for fx in return_fx:
            kit_rows.append([
                _p("FX-", st["td_bold"]), _p(fx["part_number"], st["td_bold"]),
                _p(f"{fx['description'] or fx['part_number']} (return fixture)", st["td"]),
                _p("1 ea", st["td"]), _p("tooling (return)", st["td"]),
            ])
        if not kit_rows:
            kit_rows = [[_p("", st["td"]), _p("", st["td"]),
                         _p("No parts or delta fixtures kitted at this step", st["td_muted"]),
                         _p("", st["td"]), _p("", st["td"])]]
        story.append(_styled_table(
            ["Find", "Part number", "Description", "Qty", "Location"],
            kit_rows,
            [40.0, 132.0, usable_w - 392.0, 72.0, 148.0],
            st,
        ))
        if carried_fx:
            story.append(Spacer(1, 3))
            carried_txt = _format_carried_fixtures(carried_fx)
            story.append(_p(f"Carried fixtures already on bench ({len(carried_fx)}): {carried_txt}", st["td_muted"]))

    doc = SimpleDocTemplate(
        str(path),
        pagesize=landscape(A4),
        leftMargin=lm,
        rightMargin=rm,
        topMargin=tm,
        bottomMargin=bm,
        title=f"Work instructions {d.root}",
        author=(shop.title_block.pdf_author if shop and shop.title_block else None) or "",
    )
    doc.build(story, onFirstPage=_on_page, onLaterPages=_on_page)
    return path


def _wrap(text: str, n: int) -> list[str]:
    out, line = [], ""
    for w in (text or "").split():
        if len(line) + len(w) + 1 > n:
            out.append(line)
            line = w
        else:
            line = f"{line} {w}".strip()
    if line:
        out.append(line)
    return out


# ---------------------------------------------------------------- kitting sheets

def kits_html(
    d: AssemblyDraft,
    shop: ShopConfig | None = None,
    partner: str | None = None,
    *,
    group_by: str = "partner",
) -> str:
    groups = _active_kits(d, partner=partner, group_by=group_by)
    pages = []
    for who, group in groups:
        body = []
        for k in group:
            rows = "".join(
                f"<tr><td><span class='box'></span></td><td>{_e(r['find'])}</td><td>{_e(r['part_number'])}</td>"
                f"<td>{_e(r['description'])}</td><td>{r['qty']:g} {_e(r['unit'])}"
                + (f" <span class='muted'>by {_e(r['basis'])}</span>" if r.get('basis') and r['basis'] != 'each' else "")
                + f"</td><td>{_e(r['location'])}</td></tr>" for r in k["rows"])
            fx_stage = "".join(
                f"<tr><td><span class='box'></span></td><td>FX+</td><td>{_e(f['part_number'])}</td>"
                f"<td>{_e(f['description'])} <span class='tag'>stage fixture</span></td><td>1 ea</td>"
                "<td>tooling (stage)</td></tr>"
                for f in (k.get("fixtures_stage") or []))
            fx_ret = "".join(
                f"<tr><td><span class='box'></span></td><td>FX-</td><td>{_e(f['part_number'])}</td>"
                f"<td>{_e(f['description'])} <span class='tag'>return fixture</span></td><td>1 ea</td>"
                "<td>tooling (return)</td></tr>"
                for f in (k.get("fixtures_return") or []))
            carried = k.get("fixtures_carried") or []
            carried_note = (
                f"<div class='muted'>Carried on bench ({len(carried)}): "
                + _format_carried_fixtures(carried, html_escape=True)
                + "</div>"
            ) if carried else ""
            body.append(f"<h3>Op {_e(k['seq'])} &middot; {_e(k['title'])} <span class='muted'>"
                        f"{_e(_wc_name(shop, k['work_center_id']))}</span></h3>{carried_note}"
                        f"<table><tr><th></th><th>Find</th>"
                        f"<th>Part number</th><th>Description</th><th>Qty</th><th>Location</th></tr>"
                        f"{rows}{fx_stage}{fx_ret}</table>")
        pages.append(f'<div class="page"><div class="hdr"><div><h1>Kitting sheets: {_e(who)}</h1><div class="muted">'
                     f'{_e(d.root)} rev {_e(d.revision)} &middot; {len(group)} kits &middot; {_e(_status(d))}</div>'
                     f'</div></div>{"".join(body)}<p class="muted">Picked by <span class="sig"></span> date '
                     f'<span class="sig"></span> checked by <span class="sig"></span></p></div>')
    return (f"<!doctype html><html><head><meta charset='utf-8'><title>Kits {_e(d.root)}</title><style>{CSS}</style>"
            f"</head><body>{''.join(pages) or '<div class=page>No kits</div>'}</body></html>")


def kits_pdf(
    d: AssemblyDraft,
    path: str | Path,
    shop: ShopConfig | None = None,
    partner: str | None = None,
    *,
    group_by: str = "op",
) -> Path:
    """Landscape A4 PDF kitting pick sheets with multi-page table pagination (zero 30-row
    truncation, zero Picked-by footer overprint) and delta fixture picks only."""
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.platypus import PageBreak, SimpleDocTemplate, Spacer

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    W, H = landscape(A4)
    lm, rm, tm, bm = 28.0, 28.0, 32.0, 34.0
    usable_w = W - lm - rm
    st = _pdf_styles()
    approved = is_approval_valid(d)

    def _on_page(c, doc):
        _apply_pdf_meta(c, shop)
        c.saveState()
        c.setFont("Helvetica", 7.5)
        c.setFillColorRGB(0.4, 0.42, 0.47)
        c.drawString(lm, 16, f"{d.root} rev {d.revision} | assembly {d.id} | {_status(d)}")
        c.drawRightString(W - rm, 16, f"page {doc.page}")
        c.restoreState()
        if not approved:
            _watermark(c, W, H, "NOT APPROVED")

    groups = _active_kits(d, partner=partner, group_by=group_by)
    active_kits = [k for _who, grp in groups for k in grp]
    story = []
    if not active_kits:
        story.append(_p(f"Kitting sheets: {d.root} rev {d.revision}", st["h1"]))
        story.append(_p("No parts or delta fixtures to kit.", st["body"]))
    for idx_k, k in enumerate(active_kits):
        if idx_k > 0:
            story.append(PageBreak())
        story.append(_p(f"Kit for op {k['seq']}: {k['title']}", st["h2"]))
        story.append(_p(
            f"{d.root} rev {d.revision}   |   {_wc_name(shop, k['work_center_id'])}   |   "
            f"partner: {k['partner'] or 'unassigned'}",
            st["sub"],
        ))
        carried = k.get("fixtures_carried") or []
        if carried:
            c_txt = _format_carried_fixtures(carried)
            story.append(_p(f"Fixtures already staged on bench ({len(carried)}, not re-picked): {c_txt}", st["td_muted"]))
            story.append(Spacer(1, 3))
        rows = [
            [_p("[  ]", st["td"]), _p(r["find"], st["td"]), _p(r["part_number"], st["td_bold"]),
             _p(r["description"], st["td"]), _p(f"{r['qty']:g} {r['unit']}", st["td"]),
             _p(r["location"], st["td"]), _p("________", st["td_muted"])]
            for r in k["rows"]
        ]
        for fx in k.get("fixtures_stage") or []:
            rows.append([
                _p("[  ]", st["td"]), _p("FX+", st["td_bold"]), _p(fx["part_number"], st["td_bold"]),
                _p(f"{fx['description'] or fx['part_number']} (stage fixture)", st["td"]),
                _p("1 ea", st["td"]), _p("tooling (stage)", st["td"]), _p("________", st["td_muted"]),
            ])
        for fx in k.get("fixtures_return") or []:
            rows.append([
                _p("[  ]", st["td"]), _p("FX-", st["td_bold"]), _p(fx["part_number"], st["td_bold"]),
                _p(f"{fx['description'] or fx['part_number']} (return fixture)", st["td"]),
                _p("1 ea", st["td"]), _p("tooling (return)", st["td"]), _p("________", st["td_muted"]),
            ])
        story.append(_styled_table(
            ["Pick", "Find", "Part number", "Description", "Qty", "Location", "Lot / Serial"],
            rows,
            [34.0, 36.0, 124.0, usable_w - 494.0, 68.0, 142.0, 90.0],
            st,
        ))
        story.append(Spacer(1, 14))
        story.append(_p("Picked by ______________________    Date ______________    Checked by ______________________",
                        st["body"]))

    doc = SimpleDocTemplate(
        str(path),
        pagesize=landscape(A4),
        leftMargin=lm,
        rightMargin=rm,
        topMargin=tm,
        bottomMargin=bm,
        title=f"Kitting sheets {d.root}",
        author=(shop.title_block.pdf_author if shop and shop.title_block else None) or "",
    )
    doc.build(story, onFirstPage=_on_page, onLaterPages=_on_page)
    return path


# ---------------------------------------------------------------- traveler packet

def _fmt_signoff_at(at: str | None) -> str:
    raw = (at or "").strip()
    if not raw:
        return ""
    return raw[:16].replace("T", " ") if len(raw) >= 16 else raw[:10]


def _preview_unit(d: AssemblyDraft, serial_label: str = "DRAFT-PREVIEW") -> SerialUnit:
    return SerialUnit(
        serial=serial_label,
        mbom_sha256=(d.approval_sha256 or ""),
        created_at=d.created_at,
        created_by="preview",
        ops={str(o.seq): OpSignoff() for o in d.ordered_ops()},
    )


def _traceability_summary(so: OpSignoff | None) -> str:
    if so is None:
        return ""
    bits = []
    if so.adhesive_batch:
        exp = f" exp {so.adhesive_expiry}" if so.adhesive_expiry else ""
        bits.append(f"Adh batch: {so.adhesive_batch}{exp}")
    if so.ambient_temp_c is not None or so.ambient_rh_pct is not None:
        t_s = f"{so.ambient_temp_c:g} C" if so.ambient_temp_c is not None else "-"
        rh_s = f"{so.ambient_rh_pct:g}%RH" if so.ambient_rh_pct is not None else "-"
        bits.append(f"Amb: {t_s} / {rh_s}")
    if so.cure_log:
        bits.append(f"Cure log: {so.cure_log}")
    if so.witness_coupon_id:
        bits.append(f"Coupon: {so.witness_coupon_id}")
    if so.calibrated_tool_ids:
        bits.append(f"Tools: {', '.join(so.calibrated_tool_ids)}")
    if so.part_serial_lots:
        lots = ", ".join(f"{k}={v}" for k, v in sorted(so.part_serial_lots.items()))
        bits.append(f"Lots: {lots}")
    return "; ".join(bits)


def _lot_tool_entries(d: AssemblyDraft, u: SerialUnit) -> list[tuple[str, str, str, str, str]]:
    """Shared installed-part lot/serial & calibrated tool rows for HTML and PDF travelers."""
    rows: list[tuple[str, str, str, str, str]] = []
    if u.part_serial_lots or u.calibrated_tool_ids:
        rows.append((
            "UNIT",
            f"Unit {u.serial} baseline",
            ", ".join(f"{k}: {v}" for k, v in sorted((u.part_serial_lots or {}).items())) or "-",
            ", ".join(u.calibrated_tool_ids) or "-",
            u.tech_signoff or "",
        ))
    for o in d.ordered_ops():
        so = u.ops.get(str(o.seq))
        if so and (so.part_serial_lots or so.calibrated_tool_ids):
            tech_who = so.tech_signoff or so.by or ""
            rows.append((
                str(o.seq),
                o.title,
                ", ".join(f"{k}: {v}" for k, v in sorted((so.part_serial_lots or {}).items())) or "-",
                ", ".join(so.calibrated_tool_ids) or "-",
                tech_who,
            ))
    return rows


def traveler_html(
    d: AssemblyDraft,
    unit: SerialUnit | None,
    shop: ShopConfig | None = None,
    *,
    draft_preview: bool = False,
) -> str:
    from .checks import waivers_for_op
    from .support import op_cure_min

    u = unit or _preview_unit(d)
    is_draft = draft_preview or not is_approval_valid(d)
    root = _root_item(d)
    stale = bool(u.mbom_sha256 and d.approval_sha256 and u.mbom_sha256 != d.approval_sha256)
    ordered_ops = d.ordered_ops()
    ordered_seqs = {str(o.seq) for o in ordered_ops}
    orphan_ops = [k for k in sorted(u.ops) if k not in ordered_seqs]
    rows = []
    bond_rows = []
    tot_plan_att = 0.0
    tot_plan_cure = 0.0
    tot_act = 0.0
    any_act = False
    for o in ordered_ops:
        so = u.ops.get(str(o.seq))
        st = so.status if so else "open"
        att_plan = o.setup_min + o.labour_min(d.mbom)
        cure_plan = float(o.unattended_cure_min or 0.0) + (float(o.fixed_min) if o.kind == "cure" else 0.0)
        tot_plan_att += att_plan
        tot_plan_cure += cure_plan
        plan_lbl = f"{att_plan:.0f}m" + (f" +{cure_plan:.0f}m cure" if cure_plan > 0 else "")
        if so and so.actual_min is not None:
            tot_act += so.actual_min
            any_act = True
            time_cell = f"<b>{so.actual_min:g}</b> <span class='muted'>/ {plan_lbl}</span>"
        else:
            time_cell = f"<span class='sig' style='min-width:44px'></span> <span class='muted'>/ {plan_lbl}</span>"
        ip_divs = []
        for ip in o.inspection:
            raw_val = so.values.get(ip.id) if so else None
            has_val = raw_val is not None and str(raw_val) != ""
            val_txt = _e(raw_val) if has_val else ""
            sig_html = "" if has_val else " <span class='sig'></span>"
            out_html = " <span class=stamp>OUT</span>" if (so and ip.id in so.out_of_limit) else ""
            ip_divs.append(
                f"<div>{_e(ip.id)} {_e(ip.characteristic)} "
                f"<span class='muted'>({_e(ip.method or '')}) [{_e(ip.limit_label())}]</span> "
                f"= <b>{val_txt}</b>{out_html}{sig_html}</div>"
            )
        ips = "".join(ip_divs)
        wops = "".join(_waiver_html(w) for w in waivers_for_op(d, o.seq))
        tr_txt = _traceability_summary(so)
        tr_div = f"<div class='muted'>{_e(tr_txt)}</div>" if tr_txt else ""
        tech_who = (so.tech_signoff or so.by) if so else None
        tech_at = _fmt_signoff_at(so.at) if so else ""
        tech_sig = f"{_e(tech_who)}<br><span class='muted'>{_e(tech_at)}</span>" \
            if tech_who else "<span class='sig'></span>"
        qa_sig = _e(so.qa_signoff) if (so and so.qa_signoff) else "<span class='sig'></span>"
        rows.append(f"<tr><td>{o.seq}</td><td><b>{_e(o.title)}</b><br><span class='muted'>"
                    f"{_e(_wc_name(shop, o.work_center_id))}</span>{wops}{tr_div}{ips}</td><td>{time_cell}</td>"
                    f"<td>{_e(st)}</td><td>{tech_sig}</td><td>{qa_sig}</td><td>{_e(so.ncr if so and so.ncr else '')}</td></tr>")
        if o.kind in ("bond", "cure") or op_cure_min(o) > 0:
            bond_rows.append(
                f"<tr><td>{o.seq}</td><td>{_e(o.title)}</td><td>{_e(so.adhesive_batch if so else '')}</td>"
                f"<td>{_e(so.adhesive_expiry if so else '')}</td>"
                f"<td>{_e(f'{so.ambient_temp_c:g} C' if so and so.ambient_temp_c is not None else '')} / "
                f"{_e(f'{so.ambient_rh_pct:g}%' if so and so.ambient_rh_pct is not None else '')}</td>"
                f"<td>{_e(so.cure_log if so else '')}</td><td>{_e(so.witness_coupon_id if so else '')}</td>"
                f"<td>{_e(tech_who or '')}</td><td>{_e(so.qa_signoff if so else '')}</td></tr>"
            )
    badges = []
    if is_draft:
        badges.append("<div class='stamp'>DRAFT &mdash; NOT FOR PRODUCTION</div>")
    if stale:
        badges.append("<div class='stamp'>SUPERSEDED: built to an earlier approval</div>")
    warn = "".join(badges)
    orphan_note = (
        f"<div class='call'>Unaccounted sign-off sequence(s) excluded from routing total: "
        f"{_e(', '.join(orphan_ops))}</div>"
    ) if orphan_ops else ""
    act_summary = (f" &middot; actual {tot_act:g} / {tot_plan_att:.0f} min attended"
                   if any_act else f" &middot; planned {tot_plan_att:.0f} min attended")
    if tot_plan_cure > 0:
        act_summary += f" + {tot_plan_cure:.0f} min cure"
    bond_tbl = (
        "<h3>Bond, cure &amp; witness-coupon traceability</h3>"
        "<table><tr><th>Op</th><th>Step</th><th>Adhesive batch</th><th>Expiry</th>"
        "<th>Temp / %RH</th><th>Cure log</th><th>Witness coupon</th><th>Tech</th><th>QA</th></tr>"
        f"{''.join(bond_rows)}</table>"
    ) if bond_rows else ""
    lt_entries = _lot_tool_entries(d, u)
    if lt_entries:
        lt_rows_html = "".join(
            f"<tr><td><b>{_e(op_s)}</b></td><td>{_e(step_s)}</td><td>{_e(lots_s)}</td>"
            f"<td>{_e(tools_s)}</td><td>{_e(ver_s) if ver_s else '<span class=sig></span>'}</td></tr>"
            for op_s, step_s, lots_s, tools_s, ver_s in lt_entries
        )
    else:
        lt_rows_html = "".join(
            "<tr><td class='muted'>____</td><td><span class='sig'></span></td>"
            "<td><span class='sig'></span></td><td><span class='sig'></span></td>"
            "<td><span class='sig'></span></td></tr>"
            for _ in range(3)
        )
    lot_tool_tbl = (
        "<h3>Installed part serial / lot &amp; calibrated tool traceability</h3>"
        "<table><tr><th>Op</th><th>Step / Item</th><th>Part serial / lot / batch</th>"
        f"<th>Calibrated tool ID(s) / due</th><th>Verified by</th></tr>{lt_rows_html}</table>"
    )
    release_signoff_tbl = (
        "<h3>Final traveler release sign-off (Dual Tech + QA / MIP)</h3>"
        "<table><tr><th>Role</th><th>Name / Stamp</th><th>Signature</th><th>Date</th></tr>"
        f"<tr><td><b>Lead Technician</b></td><td>{_e(u.tech_signoff) if u.tech_signoff else '<span class=sig></span>'}</td>"
        "<td><span class='sig'></span></td><td><span class='sig'></span></td></tr>"
        f"<tr><td><b>QA Inspector / MIP</b></td><td>{_e(u.qa_signoff) if u.qa_signoff else '<span class=sig></span>'}</td>"
        "<td><span class='sig'></span></td><td><span class='sig'></span></td></tr></table>"
    )
    appr_lbl = (u.mbom_sha256[:12] if len(u.mbom_sha256) >= 12 else u.mbom_sha256) or "PREVIEW"
    return (f"<!doctype html><html><head><meta charset='utf-8'><title>Traveler {_e(d.root)} SN {_e(u.serial)}"
            f"</title><style>{CSS}</style></head><body><div class='page'><div class='hdr'><div><h1>Traveler: "
            f"{_e(root.description or d.root)}</h1><div class='muted'>{_e(d.root)} rev {_e(d.revision)} &middot; "
            f"serial <b>{_e(u.serial)}</b> &middot; built to approval {_e(appr_lbl)} &middot; "
            f"{u.done()}/{len(ordered_ops)} ops signed{act_summary}</div></div><div>{warn}</div></div>"
            f"{orphan_note}{_waivers_summary_html(d)}<table><tr><th>Op</th><th>Step and "
            f"checks</th><th>Actual / Plan</th><th>Status</th><th>Tech sign-off</th><th>QA / MIP</th><th>NCR</th></tr>"
            f"{''.join(rows)}</table>{bond_tbl}{lot_tool_tbl}{release_signoff_tbl}</div></body></html>")


def traveler_pdf(
    d: AssemblyDraft,
    unit: SerialUnit | None,
    path: str | Path,
    shop: ShopConfig | None = None,
    *,
    draft_preview: bool = False,
) -> Path:
    """Landscape A4 PDF Serial Traveler with Platypus wrapped cells (zero ch[:46] slicing),
    repeated headers on every page, structured bond/cure/material/tool traceability tables,
    dual Tech + QA/MIP sign-offs, and DRAFT — NOT FOR PRODUCTION preview watermark mode."""
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    from .checks import waivers_for_op
    from .support import op_cure_min

    u = unit or _preview_unit(d)
    is_draft = draft_preview or not is_approval_valid(d)
    stale = bool(u.mbom_sha256 and d.approval_sha256 and u.mbom_sha256 != d.approval_sha256)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    W, H = landscape(A4)
    lm, rm, tm, bm = 24.0, 24.0, 62.0, 32.0
    usable_w = W - lm - rm
    st = _pdf_styles()
    root = _root_item(d)
    ordered_ops = d.ordered_ops()
    ordered_seqs = {str(o.seq) for o in ordered_ops}
    orphan_ops = [k for k in sorted(u.ops) if k not in ordered_seqs]
    tot_att = sum(o.setup_min + o.labour_min(d.mbom) for o in ordered_ops)
    tot_cure = sum(float(o.unattended_cure_min or 0.0) + (float(o.fixed_min) if o.kind == "cure" else 0.0)
                   for o in ordered_ops)
    tot_act = sum(
        u.ops[str(o.seq)].actual_min
        for o in ordered_ops
        if str(o.seq) in u.ops and u.ops[str(o.seq)].actual_min is not None
    )
    has_act = any(
        str(o.seq) in u.ops and u.ops[str(o.seq)].actual_min is not None
        for o in ordered_ops
    )

    def _on_page(c, doc):
        _apply_pdf_meta(c, shop)
        c.saveState()
        badge = "DRAFT — NOT FOR PRODUCTION" if is_draft else ("SUPERSEDED" if stale else "APPROVED")
        c.setFont("Helvetica-Bold", 8.5)
        badge_w = c.stringWidth(badge, "Helvetica-Bold", 8.5)
        max_title_w = (W - lm - rm) - badge_w - 16.0
        title_txt = f"Assembly Serial Traveler: {root.description or d.root}"
        title_fs = 12.0
        while title_fs > 8.5 and c.stringWidth(title_txt, "Helvetica-Bold", title_fs) > max_title_w:
            title_fs -= 0.5
        if c.stringWidth(title_txt, "Helvetica-Bold", title_fs) > max_title_w:
            while len(title_txt) > 12 and c.stringWidth(title_txt + "...", "Helvetica-Bold", title_fs) > max_title_w:
                title_txt = title_txt[:-1].rstrip()
            title_txt = title_txt + "..."
        c.setFont("Helvetica-Bold", title_fs)
        c.setFillColorRGB(0.11, 0.12, 0.15)
        c.drawString(lm, H - 28, title_txt)
        c.setFont("Helvetica", 8.2)
        c.setFillColorRGB(0.32, 0.36, 0.42)
        t_str = f"actual {tot_act:g} / {tot_att:.0f} min att." if has_act else f"planned {tot_att:.0f} min att."
        if tot_cure > 0:
            t_str += f" + {tot_cure:.0f} min cure"
        appr_lbl = (u.mbom_sha256[:12] if len(u.mbom_sha256) >= 12 else u.mbom_sha256) or "PREVIEW"
        c.drawString(
            lm, H - 43,
            f"PN: {d.root}   Rev: {d.revision}   SN: {u.serial}   Approval: {appr_lbl}   "
            f"Signed: {u.done()}/{len(d.operations)} ops   |   {t_str}",
        )
        c.setFont("Helvetica-Bold", 8.5)
        if is_draft or stale:
            c.setFillColorRGB(0.71, 0.14, 0.09)
        else:
            c.setFillColorRGB(0.08, 0.45, 0.24)
        c.drawRightString(W - rm, H - 28, badge)
        c.setFont("Helvetica", 7.8)
        c.setFillColorRGB(0.4, 0.42, 0.47)
        c.drawRightString(W - rm, H - 43, f"page {doc.page}")
        c.setStrokeColorRGB(0.78, 0.81, 0.85)
        c.setLineWidth(0.7)
        c.line(lm, H - 51, W - rm, H - 51)
        c.setFont("Helvetica", 7.5)
        c.drawString(lm, 15, f"{d.root} rev {d.revision} | SN {u.serial} | assembly {d.id} | {_status(d)}")
        c.drawRightString(W - rm, 15, f"page {doc.page}")
        c.restoreState()
        if is_draft:
            _watermark(c, W, H, "DRAFT — NOT FOR PRODUCTION")
        elif stale:
            _watermark(c, W, H, "SUPERSEDED")

    story = []
    if orphan_ops:
        story.append(_p(f"Note: Unaccounted sign-off sequence(s) excluded from routing total: {', '.join(orphan_ops)}", st["callout"]))
        story.append(Spacer(1, 6))
    if d.waivers:
        story.append(_p("Release gate waivers", st["h3"]))
        story.append(_styled_table(
            ["ID", "Gate", "Scope", "Reason", "Waived by", "Date"],
            _waiver_rows_pdf(d, st),
            [44, 54, 88, usable_w - 376, 120, 70],
            st,
        ))
        story.append(Spacer(1, 8))

    # ---- Main Operations & Inspection Sign-Off Table (zero character slicing!)
    op_rows_tbl = []
    bond_trace_rows = []
    lot_tool_rows = []
    for o in d.ordered_ops():
        so = u.ops.get(str(o.seq))
        att_plan = o.setup_min + o.labour_min(d.mbom)
        cure_plan = float(o.unattended_cure_min or 0.0) + (float(o.fixed_min) if o.kind == "cure" else 0.0)
        plan_txt = f"{att_plan:.0f}m" + (f"\n+{cure_plan:.0f}m cure" if cure_plan > 0 else "")
        time_txt = f"{so.actual_min:g} / {plan_txt}" if (so and so.actual_min is not None) else f"___ / {plan_txt}"

        # Step cell: full wrapped title, WC, waivers, traceability summary
        step_parts = [f"<b>{html.escape(o.title)}</b>",
                      f"<font color='#5c6675'>{html.escape(_wc_name(shop, o.work_center_id))}</font>"]
        for w in waivers_for_op(d, o.seq):
            role_s = f" ({w.role})" if getattr(w, "role", "") else ""
            step_parts.append(
                f"<font color='#b42318'><b>WAIVER {html.escape(w.id)} ({html.escape(w.gate)}):</b> "
                f"{html.escape(w.reason)} — {html.escape(w.by)}{html.escape(role_s)}</font>"
            )
        tr_txt = _traceability_summary(so)
        if tr_txt:
            step_parts.append(f"<font color='#3b4a5e'>{html.escape(tr_txt)}</font>")
        step_cell = Paragraph("<br/>".join(step_parts), st["td"])

        # Checks cell & Measured cell — NEVER sliced! Full characteristic, method, and numeric limit!
        if o.inspection:
            chk_lines = []
            meas_lines = []
            for ip in o.inspection:
                lim = ip.limit_label()
                mth = f" ({ip.method})" if ip.method else ""
                chk_lines.append(
                    f"<b>{html.escape(ip.id)}</b> {html.escape(ip.characteristic)}"
                    f"{html.escape(mth)}"
                    + (f" [{html.escape(lim)}]" if lim else "")
                )
                raw_val = so.values.get(ip.id) if so else None
                has_val = raw_val is not None and str(raw_val) != ""
                if has_val:
                    out_flag = " <font color='#b42318'><b>OUT</b></font>" if (so and ip.id in so.out_of_limit) else ""
                    meas_lines.append(f"<b>{html.escape(ip.id)}:</b> {html.escape(str(raw_val))}{out_flag}")
                else:
                    meas_lines.append(f"<b>{html.escape(ip.id)}:</b> ________")
            chk_cell = Paragraph("<br/>".join(chk_lines), st["td"])
            meas_cell = Paragraph("<br/>".join(meas_lines), st["td"])
        else:
            chk_cell = _p("-", st["td_muted"])
            meas_cell = _p("-", st["td_muted"])

        status_parts = [html.escape(so.status if so else "open")]
        if so and so.ncr:
            status_parts.append(f"<font color='#b42318'><b>NCR:</b> {html.escape(so.ncr)}</font>")
        status_cell = Paragraph("<br/>".join(status_parts), st["td"])

        tech_who = (so.tech_signoff or so.by) if so else None
        tech_at = _fmt_signoff_at(so.at) if so else ""
        tech_txt = f"{tech_who}\n{tech_at}" if tech_who else "__________\nDate: _____"
        qa_txt = so.qa_signoff if (so and so.qa_signoff) else "__________\nDate: _____"

        op_rows_tbl.append([
            _p(o.seq, st["td_bold"]),
            step_cell,
            chk_cell,
            meas_cell,
            _p(time_txt, st["td"]),
            status_cell,
            _p(tech_txt, st["td"]),
            _p(qa_txt, st["td"]),
        ])

        if o.kind in ("bond", "cure") or op_cure_min(o) > 0:
            temp_rh = (f"{so.ambient_temp_c:g} C" if (so and so.ambient_temp_c is not None) else "___ C") + " / " + (
                f"{so.ambient_rh_pct:g}%" if (so and so.ambient_rh_pct is not None) else "___%"
            )
            bond_trace_rows.append([
                _p(o.seq, st["td_bold"]),
                _p(o.title, st["td"]),
                _p((so.adhesive_batch if so else None) or "__________", st["td"]),
                _p((so.adhesive_expiry if so else None) or "____-__-__", st["td"]),
                _p(temp_rh, st["td"]),
                _p((so.cure_log if so else None) or "________________", st["td"]),
                _p((so.witness_coupon_id if so else None) or "__________", st["td"]),
                _p(tech_who or "________", st["td"]),
                _p((so.qa_signoff if so else None) or "________", st["td"]),
            ])

        if so and (so.part_serial_lots or so.calibrated_tool_ids):
            lots_str = ", ".join(f"{k}: {v}" for k, v in sorted(so.part_serial_lots.items())) or "-"
            tools_str = ", ".join(so.calibrated_tool_ids) or "-"
            lot_tool_rows.append([
                _p(o.seq, st["td_bold"]),
                _p(o.title, st["td"]),
                _p(lots_str, st["td"]),
                _p(tools_str, st["td"]),
                _p(tech_who or "________", st["td"]),
            ])

    story.append(_styled_table(
        ["Op", "Step & Work Centre", "Inspection Checks & Limits", "Measured", "Act / Plan",
         "Status & NCR", "Tech Sign-off", "QA / MIP"],
        op_rows_tbl,
        [28.0, 178.0, usable_w - 570.0, 88.0, 62.0, 74.0, 70.0, 70.0],
        st,
    ))

    # ---- Structured Composite / Bond / Witness Coupon Traceability Table
    if bond_trace_rows:
        story.append(Spacer(1, 10))
        story.append(_p("Bond, Cure & Witness-Coupon Traceability Log", st["h3"]))
        story.append(_styled_table(
            ["Op", "Operation", "Adhesive Batch", "Expiry", "Temp / %RH", "Cure Log", "Witness Coupon", "Tech", "QA"],
            bond_trace_rows,
            [28.0, usable_w - 578.0, 82.0, 62.0, 74.0, 120.0, 84.0, 64.0, 64.0],
            st,
        ))

    # ---- Installed Part Serial / Lot & Calibrated Tool Traceability Table
    story.append(Spacer(1, 10))
    story.append(_p("Installed Part Serial / Lot & Calibrated Tool Traceability", st["h3"]))
    if u.part_serial_lots or u.calibrated_tool_ids:
        lot_tool_rows.insert(0, [
            _p("UNIT", st["td_bold"]),
            _p(f"Unit {u.serial} baseline", st["td"]),
            _p(", ".join(f"{k}: {v}" for k, v in sorted(u.part_serial_lots.items())) or "-", st["td"]),
            _p(", ".join(u.calibrated_tool_ids) or "-", st["td"]),
            _p(u.tech_signoff or "________", st["td"]),
        ])
    if not lot_tool_rows:
        # Blank record lines for serialized / critical parts & calibrated inspection tools
        for _ in range(3):
            lot_tool_rows.append([
                _p("____", st["td_muted"]),
                _p("____________________________", st["td_muted"]),
                _p("____________________________", st["td_muted"]),
                _p("________________________", st["td_muted"]),
                _p("__________", st["td_muted"]),
            ])
    story.append(_styled_table(
        ["Op", "Step / Item", "Part Serial / Lot / Batch", "Calibrated Tool ID(s) / Due", "Verified By"],
        lot_tool_rows,
        [42.0, 180.0, usable_w - 492.0, 180.0, 90.0],
        st,
    ))

    # ---- Final Dual Release Sign-off Block
    story.append(Spacer(1, 10))
    story.append(_p("Final Traveler Release Sign-Off (Dual Tech + QA / MIP)", st["h3"]))
    story.append(_styled_table(
        ["Role", "Name / Stamp", "Signature", "Date"],
        [
            [_p("Lead Technician", st["td_bold"]), _p(u.tech_signoff or "________________________", st["td"]),
             _p("________________________", st["td"]), _p("____-__-__", st["td"])],
            [_p("QA Inspector / MIP", st["td_bold"]), _p(u.qa_signoff or "________________________", st["td"]),
             _p("________________________", st["td"]), _p("____-__-__", st["td"])],
        ],
        [150.0, usable_w - 470.0, 220.0, 100.0],
        st,
    ))

    doc = SimpleDocTemplate(
        str(path),
        pagesize=landscape(A4),
        leftMargin=lm,
        rightMargin=rm,
        topMargin=tm,
        bottomMargin=bm,
        title=f"Traveler {d.root} SN {u.serial}",
        author=(shop.title_block.pdf_author if shop and shop.title_block else None) or "",
    )
    doc.build(story, onFirstPage=_on_page, onLaterPages=_on_page)
    return path
