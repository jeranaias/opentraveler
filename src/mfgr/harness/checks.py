"""Automated wire harness verification checks (HAR-01..HAR-09)."""

from __future__ import annotations

from collections import deque
import math
from typing import Sequence

from mfgr.drawing.sheet import Circle, Sheet, Text, rect_inflate, rects_overlap, seg_hits_rect

from .model import (
    AWG_TO_CMA,
    HarnessCheck,
    HarnessSpec,
    estimate_mass_kg,
    harness_bom,
    lookup_contact_awg_spec,
)

_NON_CATALOG_COLOR_SUFFIXES = ("-RED", "-GRN", "-BLK", "-YEL", "-ORG", "-BLU", "-NAT")
_COLOR_GUARD_TOKENS = ("43025-", "43020-", "43645-", "43640-", "39-01-", "XHP-", "GHR-", "XT30")
_PCB_RF_JACK_MPNS = ("132289-RP", "132291-RP", "132134", "132136")
_PCB_PIN_HEADERS = ("B2B-XH-A", "B3B-XH-A", "B4B-XH-A", "B5B-XH-A", "B6B-XH-A")
_MINISEAL_CMA: dict[str, tuple[float, float]] = {
    "D-436-36": (304.0, 1510.0),
    "D-436-37": (1058.0, 2680.0),
    "D-436-38": (2375.0, 6755.0),
}


def _seg_seg_dist_2d(a: tuple[float, float], b: tuple[float, float],
                     c: tuple[float, float], d: tuple[float, float]) -> float:
    """Minimum Euclidean distance between 2D segments ab and cd."""
    def _pt_seg(p, u, v):
        dx, dy = v[0] - u[0], v[1] - u[1]
        l2 = dx * dx + dy * dy
        if l2 < 1e-12:
            return math.hypot(p[0] - u[0], p[1] - u[1])
        t = max(0.0, min(1.0, ((p[0] - u[0]) * dx + (p[1] - u[1]) * dy) / l2))
        return math.hypot(p[0] - (u[0] + t * dx), p[1] - (u[1] + t * dy))

    def _orient(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    # Proper crossing test -> distance 0
    o1, o2 = _orient(a, b, c), _orient(a, b, d)
    o3, o4 = _orient(c, d, a), _orient(c, d, b)
    if (o1 * o2 < 0) and (o3 * o4 < 0):
        return 0.0
    return min(_pt_seg(a, c, d), _pt_seg(b, c, d), _pt_seg(c, a, b), _pt_seg(d, a, b))


def _seg_seg_dist_3d(a: tuple[float, float, float], b: tuple[float, float, float],
                     c: tuple[float, float, float], d: tuple[float, float, float]) -> float:
    """Sampled minimum distance between 3D segments ab and cd (accurate to < 0.2%)."""
    best = math.inf
    for i in range(11):
        t = i / 10.0
        p = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)
        vx, vy, vz = d[0] - c[0], d[1] - c[1], d[2] - c[2]
        l2 = vx * vx + vy * vy + vz * vz
        if l2 < 1e-12:
            u = 0.0
        else:
            u = max(0.0, min(1.0, ((p[0] - c[0]) * vx + (p[1] - c[1]) * vy + (p[2] - c[2]) * vz) / l2))
        q = (c[0] + u * vx, c[1] + u * vy, c[2] + u * vz)
        best = min(best, math.dist(p, q))
    return best


def check_connector_pin_capacity(spec: HarnessSpec) -> HarnessCheck:
    """HAR-07 (critical): every connector's terminated conductor/pin count MUST be <= pin_count
    (cavity_count). Catches connector pin-count overflows (e.g. 32 wires -> 20P connector)."""
    f07: list[str] = []
    term_counts: dict[str, list[str]] = {c.id: [] for c in spec.connectors}
    for w in spec.wires:
        if w.from_ref in term_counts:
            term_counts[w.from_ref].append(w.id)
        if w.to_ref in term_counts:
            term_counts[w.to_ref].append(w.id)
    for c in spec.connectors:
        cap = c.effective_pin_count
        if cap <= 0:
            continue
        wires = term_counts.get(c.id, [])
        if len(wires) > cap:
            f07.append(f"connector {c.id} ({c.part_number}): {len(wires)} terminated conductors exceed "
                       f"{cap}-pin capacity (overflow by {len(wires) - cap})")
        if c.cavity_count > 0 and len(c.pins) > c.cavity_count:
            f07.append(f"connector {c.id} ({c.part_number}): pin table defines {len(c.pins)} pins > "
                       f"{c.cavity_count} cavities")
    return HarnessCheck(id="HAR-07", name="Connector pin/cavity capacity",
                        ok=not f07, severity="critical", findings=f07)


def check_bulkhead_feedthroughs(spec: HarnessSpec) -> HarnessCheck:
    """HAR-08 (critical): any wire crossing a declared bulkhead/partition boundary must pass
    through a named pass-through/feedthrough node along a connected routing graph path."""
    f08: list[str] = []
    if not spec.bulkheads:
        return HarnessCheck(id="HAR-08", name="Bulkhead pass-through routing continuity",
                            ok=True, severity="critical", findings=[])

    # Node -> bay lookup
    node_bay: dict[str, str] = {}
    feedthroughs: set[str] = set()
    for c in spec.connectors:
        if c.bay:
            node_bay[c.id] = c.bay.strip().lower()
        if c.is_feedthrough:
            feedthroughs.add(c.id)
    for sp in spec.splices:
        if sp.bay:
            node_bay[sp.id] = sp.bay.strip().lower()
    for comp in spec.components:
        if comp.bay:
            node_bay[comp.id] = comp.bay.strip().lower()

    # Build undirected physical bundle graph
    adj: dict[str, set[str]] = {}
    wire_branches: dict[str, set[str]] = {}
    for b in spec.bundles:
        for br in b.branches:
            u, v = br.from_node, br.to_node
            adj.setdefault(u, set()).add(v)
            adj.setdefault(v, set()).add(u)
            for wid in br.wire_ids:
                wire_branches.setdefault(wid, set()).update((u, v))

    def _path_uses_any(start: str, goal: str, allowed: set[str]) -> bool:
        if not adj or start not in adj or goal not in adj:
            return False
        # BFS tracking (node, passed_allowed)
        q: deque[tuple[str, bool]] = deque([(start, start in allowed)])
        seen: set[tuple[str, bool]] = {(start, start in allowed)}
        while q:
            cur, hit = q.popleft()
            if cur == goal and hit:
                return True
            for nxt in adj.get(cur, ()):
                nhit = hit or (nxt in allowed)
                st = (nxt, nhit)
                if st not in seen:
                    seen.add(st)
                    q.append(st)
        return False

    for w in spec.wires:
        ba = node_bay.get(w.from_ref, "")
        bb = node_bay.get(w.to_ref, "")
        if not ba or not bb or ba == bb:
            continue
        pair = {ba, bb}
        for bh in spec.bulkheads:
            bh_pair = {bh.from_bay.strip().lower(), bh.to_bay.strip().lower()}
            if pair != bh_pair:
                continue
            # REM-OT-1300: the allow-set must be scoped to the two bays this bulkhead
            # actually crosses. A feedthrough declared in an unrelated bay cannot satisfy
            # the crossing, whether it is cited via via_nodes or sits on the bundle graph.
            scoped_feedthroughs = {
                fid for fid in feedthroughs
                if not node_bay.get(fid) or node_bay[fid] in bh_pair
            }
            allowed = set(bh.pass_through_nodes) | scoped_feedthroughs
            # Valid if wire terminates on an allowed feedthrough, explicitly cites one in via_nodes,
            # or its bundle/graph path traverses an allowed feedthrough node
            if w.from_ref in allowed or w.to_ref in allowed:
                continue
            if set(w.via_nodes) & allowed:
                # Verify via_node is actually reachable on the graph if bundle graph exists
                if not adj or _path_uses_any(w.from_ref, w.to_ref, allowed):
                    continue
            if (wire_branches.get(w.id, set()) & allowed) and _path_uses_any(w.from_ref, w.to_ref, allowed):
                continue
            if adj and _path_uses_any(w.from_ref, w.to_ref, allowed):
                continue
            f08.append(
                f"wire {w.id} ({w.from_ref} [{ba}] -> {w.to_ref} [{bb}]) crosses bulkhead {bh.id} "
                f"({bh.name or bh.from_bay + '/' + bh.to_bay}) without passing through a named "
                f"feedthrough/pass-through node ({', '.join(sorted(allowed)) or 'none declared'})"
            )
    return HarnessCheck(id="HAR-08", name="Bulkhead pass-through routing continuity",
                        ok=not f08, severity="critical", findings=f08)


#: Physical harness BOM categories that must carry a matching formboard balloon (HAR-09).
BALLOONED_BOM_CATEGORIES: frozenset[str] = frozenset({
    "connector", "splice", "fuse", "relay", "breaker", "diode", "switch", "sensor", "component",
})


def check_formboard_bom_balloons(
    spec: HarnessSpec,
    sheets: Sequence[Sheet] | None = None,
    *,
    categories: frozenset[str] = BALLOONED_BOM_CATEGORIES,
) -> HarnessCheck:
    """HAR-09 (major): 100% of physical harness BOM items (connectors, splices, fuses, relays,
    etc.) must have a matching formboard balloon (0 unballooned items)."""
    f09: list[str] = []
    bom = harness_bom(spec)
    required_items = [b for b in bom if b.category in categories]
    if not required_items:
        return HarnessCheck(id="HAR-09", name="Formboard BOM balloon completeness",
                            ok=True, severity="major", findings=[])
    if sheets:
        # Sheet 2 is the formboard in the 3-sheet package; fall back to scanning all provided sheets
        scan = [sheets[1]] if len(sheets) >= 2 else list(sheets)
        ballooned_finds: set[int] = set()
        for sh in scan:
            for p in sh.prims:
                if isinstance(p, (Circle, Text)) and p.tag and "balloon" in p.tag:
                    try:
                        ballooned_finds.add(int(str(p.tag["balloon"]).strip()))
                    except ValueError:
                        continue
                elif isinstance(p, Text) and p.kind == "balloon" and p.s.strip().isdigit():
                    ballooned_finds.add(int(p.s.strip()))
        for item in required_items:
            if item.find not in ballooned_finds:
                f09.append(f"BOM find {item.find} ({item.category} {item.ref_des or item.part_number}) "
                           "has no matching balloon on the formboard sheet")
    else:
        # Without rendered sheets, verify every connector/splice/component has formboard placement
        placed_refs = {c.id for c in spec.connectors if c.formboard_xy is not None}
        placed_refs |= {sp.id for sp in spec.splices if sp.formboard_xy is not None}
        placed_refs |= {comp.id for comp in spec.components if comp.formboard_xy is not None}
        for item in required_items:
            refs = [r.strip() for r in item.ref_des.split(",") if r.strip()]
            missing = [r for r in refs if r not in placed_refs]
            if missing:
                f09.append(f"BOM find {item.find} ({item.category} {', '.join(missing)}) lacks "
                           "formboard_xy coordinates for formboard ballooning")
    return HarnessCheck(id="HAR-09", name="Formboard BOM balloon completeness",
                        ok=not f09, severity="major", findings=f09)


def check_harness(
    spec: HarnessSpec,
    sheets: Sequence[Sheet] | None = None,
    *,
    parent_mass_budget_kg: float | None = None,
    mass_tol_pct: float = 15.0,
    include_extended: bool = True,
) -> list[HarnessCheck]:
    """Run all automated wire harness checks HAR-01..HAR-09."""
    results: list[HarnessCheck] = []

    # ---- HAR-01: Zero wire-label / text collisions and zero ellipsis truncation on rendered sheets
    f01: list[str] = []
    if sheets:
        for si, sh in enumerate(sheets, start=1):
            for t in sh.texts():
                if "…" in t.s or "..." in t.s:
                    f01.append(f"sheet {si}: truncated text '{t.s}'")
            ts = [t for t in sh.texts() if t.kind not in ("title", "balloon") and (t.owner or "") != "title"]
            boxes = [(t, rect_inflate(t.bbox(), -0.15)) for t in ts]
            for i, (a, ba) in enumerate(boxes):
                for b, bb in boxes[i + 1:]:
                    if rects_overlap(ba, bb):
                        f01.append(f"sheet {si}: '{a.s}' overlaps '{b.s}'")
    results.append(HarnessCheck(id="HAR-01", name="Zero wire-label and text collisions",
                                ok=not f01, severity="major", findings=f01[:20]))

    # ---- HAR-02: Connector, splice, wire, and BOM referential integrity
    f02: list[str] = []
    conn_ids = {c.id for c in spec.connectors}
    splice_ids = {s.id for s in spec.splices}
    pin_usage: dict[tuple[str, str], list[str]] = {}
    splice_wires: dict[str, list[str]] = {s.id: [] for s in spec.splices}
    seen_wires: set[str] = set()
    for w in spec.wires:
        if w.id in seen_wires:
            f02.append(f"duplicate wire id '{w.id}'")
        seen_wires.add(w.id)
        for end_name, ref, pin in (("from", w.from_ref, w.from_pin), ("to", w.to_ref, w.to_pin)):
            if ref in conn_ids:
                c = spec.connector(ref)
                assert c is not None
                if not pin:
                    f02.append(f"{w.id} {end_name} connector {ref} has no pin number")
                elif c.pins and pin not in c.pin_map():
                    f02.append(f"{w.id} {end_name} {ref}:{pin} is not in connector {ref}'s pin table")
                else:
                    pin_usage.setdefault((ref, pin), []).append(w.id)
            elif ref in splice_ids:
                splice_wires[ref].append(w.id)
            else:
                f02.append(f"{w.id} {end_name} references unknown node '{ref}'")
    for (cid, pin), wids in sorted(pin_usage.items()):
        if len(wids) > 1:
            f02.append(f"connector pin {cid}:{pin} has {len(wids)} wires ({', '.join(wids)}); use a splice")
    plug_seal_families: dict[str, set[str]] = {}
    for c in spec.connectors:
        used_on_c = {pin for (cid, pin) in pin_usage if cid == c.id}
        mpn_u = (c.mpn or "").upper()
        # Reject non-catalog color suffixes / '+CAP' appended to distributor base MPNs
        for field_lbl, raw_mpn in (("mpn", c.mpn or ""), ("mating_mpn", c.mating_mpn or "")):
            ru = raw_mpn.strip().upper()
            if ru and any(tok in ru for tok in _COLOR_GUARD_TOKENS):
                if any(ru.endswith(sfx) for sfx in _NON_CATALOG_COLOR_SUFFIXES) or "+CAP" in ru:
                    f02.append(
                        f"connector {c.id} {field_lbl} '{raw_mpn}' appends a non-catalog color/cap suffix; "
                        "use distributor-orderable base MPN and place color/cap in description"
                    )
        # Reject PCB-mount RF jacks specified as cable-mount coax connectors
        if any(pcb_rf in mpn_u for pcb_rf in _PCB_RF_JACK_MPNS):
            f02.append(
                f"connector {c.id} specifies PCB-mount RF female jack '{c.mpn}'; "
                "use a cable-mount RG-316 crimp plug or bulkhead crimp jack"
            )
        # Reject PCB through-hole pin headers that also specify loose crimp contacts
        if any(hdr in mpn_u for hdr in _PCB_PIN_HEADERS) and not c.contacts_included:
            if any(p_obj.contact_pn and not p_obj.plugged for p_obj in c.pins):
                f02.append(
                    f"connector {c.id} specifies solid-pin PCB header '{c.mpn}' with loose crimp contacts; "
                    "set contacts_included=True and contact_pn=None (or switch to a wire-to-wire housing)"
                )
        # Molex Micro-Fit 3.0 catalog parity: 43025/43645 = Receptacle (socket), 43020/43640 = Plug (pin)
        if ("43025-" in mpn_u or "43645-" in mpn_u) and "plug" in c.gender:
            f02.append(
                f"connector {c.id} is marked '{c.gender}' but specifies Molex Receptacle Housing '{c.mpn}' "
                "(43025/43645 is receptacle; use gender='receptacle'/'inline_receptacle' or MPN 43020/43640)"
            )
        if ("43020-" in mpn_u or "43640-" in mpn_u) and "receptacle" in c.gender:
            f02.append(
                f"connector {c.id} is marked '{c.gender}' but specifies Molex Plug Housing '{c.mpn}' "
                "(43020/43640 is plug; use gender='plug'/'inline_plug' or MPN 43025/43645)"
            )
        # Molex Mini-Fit Jr. catalog parity: 39-01-2020/2040 = Receptacle (female), 39-01-2021/3023/3043 = Plug (male)
        if ("39-01-2020" in mpn_u or "39-01-2040" in mpn_u) and "plug" in c.gender:
            f02.append(
                f"connector {c.id} is marked '{c.gender}' but specifies Molex Mini-Fit Jr. Receptacle '{c.mpn}'"
            )
        if ("39-01-2021" in mpn_u or "39-01-3023" in mpn_u or "39-01-3043" in mpn_u) and "receptacle" in c.gender:
            f02.append(
                f"connector {c.id} is marked '{c.gender}' but specifies Molex Mini-Fit Jr. Plug '{c.mpn}'"
            )
        # Deutsch DT / DTM catalog parity: DT04-/DTM04- = Receptacle (pins), DT06-/DTM06- = Plug (sockets)
        if ("DTM04-" in mpn_u or "DT04-" in mpn_u) and "plug" in c.gender:
            f02.append(
                f"connector {c.id} is marked '{c.gender}' but specifies Deutsch Receptacle '{c.mpn}' "
                "(DT04/DTM04 is receptacle; use gender='receptacle'/'inline_receptacle')"
            )
        if ("DTM06-" in mpn_u or "DT06-" in mpn_u) and "receptacle" in c.gender:
            f02.append(
                f"connector {c.id} is marked '{c.gender}' but specifies Deutsch Plug '{c.mpn}' "
                "(DT06/DTM06 is plug; use gender='plug'/'inline_plug')"
            )
        # Deutsch DTM housings require separate secondary locking wedgelocks (WM-xxP / WM-xxS)
        if "DTM04-" in mpn_u or "DTM06-" in mpn_u:
            wl_u = (c.wedgelock_pn or "").upper()
            if not wl_u:
                f02.append(
                    f"connector {c.id} ({c.mpn}) omits mandatory Deutsch DTM secondary locking wedge (wedgelock_pn)"
                )
            elif "DTM04-" in mpn_u and "WM-" in wl_u and wl_u.endswith("S"):
                f02.append(f"connector {c.id} ({c.mpn}) receptacle paired with socket wedgelock '{c.wedgelock_pn}' (use WM-*P)")
            elif "DTM06-" in mpn_u and "WM-" in wl_u and wl_u.endswith("P"):
                f02.append(f"connector {c.id} ({c.mpn}) plug paired with pin wedgelock '{c.wedgelock_pn}' (use WM-*S)")
        if c.cavity_count > 0:
            if len(c.pins) > c.cavity_count:
                f02.append(
                    f"connector {c.id} pin table has {len(c.pins)} pins exceeding physical cavity_count={c.cavity_count}"
                )
            if len(used_on_c) > c.cavity_count:
                f02.append(
                    f"connector {c.id} has {len(used_on_c)} wired pins exceeding physical cavity_count={c.cavity_count}"
                )
            for p_str in sorted(used_on_c):
                if p_str.isdigit() and int(p_str) > c.cavity_count:
                    f02.append(f"connector {c.id}:{p_str} exceeds physical cavity_count={c.cavity_count}")
        pmap = c.pin_map()
        fam_root = (c.family or c.part_number or c.id).upper().split("-")[0]
        for p_obj in c.pins:
            if p_obj.contact_pn and not p_obj.plugged and not c.contacts_included:
                cpn_u = p_obj.contact_pn.strip().upper()
                # Contact-to-housing gender parity
                if ("43025-" in mpn_u or "43645-" in mpn_u) and "43031-" in cpn_u:
                    f02.append(f"connector {c.id}:{p_obj.pin} receptacle '{c.mpn}' paired with male pin '{p_obj.contact_pn}'")
                if ("43020-" in mpn_u or "43640-" in mpn_u) and "43030-" in cpn_u:
                    f02.append(f"connector {c.id}:{p_obj.pin} plug '{c.mpn}' paired with female socket '{p_obj.contact_pn}'")
                if ("39-01-2020" in mpn_u or "39-01-2040" in mpn_u) and any(
                    tok in cpn_u for tok in ("39-00-0040", "39-00-0041", "39-00-0081", "39-00-0082")
                ):
                    f02.append(f"connector {c.id}:{p_obj.pin} Mini-Fit Jr. receptacle paired with male contact '{p_obj.contact_pn}'")
                if ("39-01-2021" in mpn_u or "39-01-3023" in mpn_u or "39-01-3043" in mpn_u) and any(
                    tok in cpn_u for tok in ("39-00-0038", "39-00-0039", "39-00-0077", "39-00-0078", "39-00-0079", "39-00-0080")
                ):
                    f02.append(f"connector {c.id}:{p_obj.pin} Mini-Fit Jr. plug paired with female contact '{p_obj.contact_pn}'")
                if ("DTM04-" in mpn_u or "DT04-" in mpn_u) and "1062-" in cpn_u:
                    f02.append(f"connector {c.id}:{p_obj.pin} Deutsch receptacle paired with socket '{p_obj.contact_pn}'")
                if ("DTM06-" in mpn_u or "DT06-" in mpn_u) and "1060-" in cpn_u:
                    f02.append(f"connector {c.id}:{p_obj.pin} Deutsch plug paired with pin '{p_obj.contact_pn}'")
            if p_obj.seal_pn:
                spn_u = p_obj.seal_pn.strip().upper()
                if spn_u == "43030-0000":
                    f02.append(
                        f"connector {c.id}:{p_obj.pin} specifies non-existent cavity plug MPN '43030-0000'"
                    )
                if p_obj.plugged:
                    plug_seal_families.setdefault(spn_u, set()).add(fam_root)
        for p_str in sorted(used_on_c):
            p_obj = pmap.get(p_str)
            if p_obj is not None and p_obj.plugged:
                f02.append(
                    f"connector pin {c.id}:{p_str} is plugged/spare but terminated by {', '.join(pin_usage[(c.id, p_str)])}"
                )
    for spn_u, fams in sorted(plug_seal_families.items()):
        if len(fams) > 1:
            f02.append(
                f"cavity plug MPN '{spn_u}' is bundled across incompatible connector families ({', '.join(sorted(fams))})"
            )
    wire_by_id = {w.id: w for w in spec.wires}
    # Wire-gauge vs crimp-contact datasheet compatibility check across all wire terminations
    for w in spec.wires:
        if w.gauge_awg is None:
            continue
        for ref, pin in ((w.from_ref, w.from_pin), (w.to_ref, w.to_pin)):
            if ref not in conn_ids or not pin:
                continue
            c = spec.connector(ref)
            if c is None or c.contacts_included:
                continue
            p_obj = c.pin_map().get(pin)
            if p_obj is None or not p_obj.contact_pn or p_obj.plugged:
                continue
            spec_info = lookup_contact_awg_spec(p_obj.contact_pn)
            if spec_info is not None:
                min_awg, max_awg, role = spec_info
                if not (min_awg <= w.gauge_awg <= max_awg):
                    f02.append(
                        f"{w.id} ({w.gauge_awg} AWG) incompatible with {ref}:{pin} contact "
                        f"'{p_obj.contact_pn}' ({role}, rated {min_awg}-{max_awg} AWG)"
                    )
    for sid, wids in sorted(splice_wires.items()):
        sp_obj = spec.splice(sid)
        if len(wids) < 2:
            f02.append(f"splice {sid} joins {len(wids)} wire(s); a splice must join at least 2")
        elif len(wids) == 2:
            w0, w1 = wire_by_id[wids[0]], wire_by_id[wids[1]]
            same_wire = (
                w0.gauge_awg == w1.gauge_awg
                and w0.gauge_mm2 == w1.gauge_mm2
                and w0.color.upper() == w1.color.upper()
                and w0.spec.upper() == w1.spec.upper()
            )
            if sp_obj is not None and sp_obj.splice_type != "butt" and same_wire:
                f02.append(
                    f"splice {sid} joins only 2 identical-spec conductors ({w0.id}, {w1.id}) with zero branch leg; "
                    "replace with an unbroken wire or model the inline device"
                )
        # TE MiniSeal environmental crimp splice (D-436-36/-37/-38) CMA barrel capacity guard
        if sp_obj is not None and sp_obj.mpn:
            sp_mpn_u = sp_obj.mpn.upper()
            for ms_code, (cma_min, cma_max) in _MINISEAL_CMA.items():
                if ms_code in sp_mpn_u:
                    in_ws = [wire_by_id[wid] for wid in wids if wire_by_id[wid].to_ref == sid]
                    out_ws = [wire_by_id[wid] for wid in wids if wire_by_id[wid].from_ref == sid]
                    sides = [(lbl, ws) for lbl, ws in (("in", in_ws), ("out", out_ws)) if ws]
                    for side_lbl, ws in sides:
                        cma_tot = sum(AWG_TO_CMA.get(w.gauge_awg, 0.0) for w in ws if w.gauge_awg is not None)
                        if cma_tot > 0 and (cma_tot < cma_min or cma_tot > cma_max):
                            f02.append(
                                f"splice {sid} ({sp_obj.mpn}) {side_lbl}-side combined CMA {cma_tot:.0f} "
                                f"is outside rated range {cma_min:.0f}-{cma_max:.0f} CMA"
                            )
    # Relay coil voltage sanity guard (catch 12 VDC automotive relay on <9 V FTS/2S LiFe domain)
    low_v_fts = any(
        d.nominal_voltage_v is not None
        and d.nominal_voltage_v < 9.0
        and ("D4" in d.id.upper() or "FTS" in d.name.upper())
        for d in spec.domains
    )
    if low_v_fts:
        for acc in spec.accessories:
            if acc.category == "relay" and "V23074-A1001" in (acc.spec_or_mpn or "").upper():
                f02.append(
                    f"relay accessory {acc.id} specifies 12 VDC coil '{acc.spec_or_mpn}' (must-operate <=7.2 V) "
                    "on a <9 V FTS/2S LiFe domain; use a 5 VDC or 6 VDC coil relay"
                )
    bom = harness_bom(spec)
    bom_refs = {r.strip() for b in bom for r in b.ref_des.split(",") if r.strip()}
    bom_conn_ids = {c.id for c in spec.connectors if c.in_bom}
    for cid in sorted(bom_conn_ids - bom_refs):
        f02.append(f"connector {cid} missing from harness BOM")
    for sid in sorted(splice_ids - bom_refs):
        f02.append(f"splice {sid} missing from harness BOM")
    results.append(HarnessCheck(id="HAR-02", name="Connector, splice and BOM integrity",
                                ok=not f02, severity="critical", findings=f02))

    # ---- HAR-03: Keyed connector pairs have distinct key codes
    f03: list[str] = []
    by_family_key: dict[tuple[str, str], list[str]] = {}
    for c in spec.connectors:
        if not c.key_code:
            continue
        fam = c.family or c.part_number
        by_family_key.setdefault((fam, c.key_code.upper()), []).append(c.id)
    for (fam, kc), ids in sorted(by_family_key.items()):
        if len(ids) > 1:
            # Allow a plug+receptacle explicitly declared as mating_with each other
            non_mating = []
            for cid in ids:
                c = spec.connector(cid)
                if not any(c and c.mating_with == other for other in ids if other != cid):
                    non_mating.append(cid)
            if len(non_mating) > 1:
                f03.append(f"connectors {', '.join(non_mating)} ({fam}) share key code '{kc}'; "
                           "assign distinct keys to prevent mis-mating")
    results.append(HarnessCheck(id="HAR-03", name="Distinct connector keying",
                                ok=not f03, severity="critical", findings=f03))

    # ---- HAR-04: Domain physical separation and exclusion zone clearance
    f04: list[str] = []
    # Check exclusion zones against all 2D bundle branches
    for ez in spec.exclusion_zones:
        for b in spec.bundles:
            for br in b.branches:
                for p, q in zip(br.points_xy, br.points_xy[1:]):
                    if seg_hits_rect(p[0], p[1], q[0], q[1], ez.rect_xy):
                        f04.append(f"bundle {b.id} branch {br.id} intersects exclusion zone {ez.id} ({ez.name})")
                        break
    # Check segregated domain pairs
    domain_map = {d.id: d for d in spec.domains}
    for i, b1 in enumerate(spec.bundles):
        d1 = domain_map.get(b1.domain)
        for b2 in spec.bundles[i + 1:]:
            d2 = domain_map.get(b2.domain)
            segregated = (
                (d1 is not None and b2.domain in d1.segregated_from)
                or (d2 is not None and b1.domain in d2.segregated_from)
            )
            if not segregated:
                continue
            req = max(b1.min_separation_mm, b2.min_separation_mm,
                      d1.min_separation_mm if d1 else 0.0, d2.min_separation_mm if d2 else 0.0)
            if req <= 0:
                continue
            segs3d_1 = list(zip(b1.polyline_3d_mm, b1.polyline_3d_mm[1:]))
            segs3d_2 = list(zip(b2.polyline_3d_mm, b2.polyline_3d_mm[1:]))
            if b1.polyline_3d_mm or b2.polyline_3d_mm:
                # REM-OT-1299: a single-point 3D polyline yields zero segments; skip the
                # comparison instead of raising ValueError from min() over an empty
                # generator (mirrors the empty-segment guard in the 2D branch below).
                if not segs3d_1 or not segs3d_2:
                    continue
                dmin = min(_seg_seg_dist_3d(a, b, c, d) for a, b in segs3d_1 for c, d in segs3d_2)
            else:
                segs1 = [(p, q) for br in b1.branches for p, q in zip(br.points_xy, br.points_xy[1:])]
                segs2 = [(p, q) for br in b2.branches for p, q in zip(br.points_xy, br.points_xy[1:])]
                if not segs1 or not segs2:
                    continue
                dmin = min(_seg_seg_dist_2d(p1, q1, p2, q2) for p1, q1 in segs1 for p2, q2 in segs2)
            if dmin < req - 1e-6:
                f04.append(f"bundles {b1.id} ({b1.domain}) and {b2.id} ({b2.domain}) come within "
                           f"{dmin:.1f} mm (required >= {req:g} mm)")
    # Check maximum clamp spacing along bundles that declare max_clamp_pitch_mm
    for b in spec.bundles:
        if b.max_clamp_pitch_mm is None or b.max_clamp_pitch_mm <= 0:
            continue
        stations = sorted(
            cl.station_mm if cl.station_mm is not None else cl.at_xy[0]
            for cl in b.clamps
        )
        if not stations:
            f04.append(f"bundle {b.id} declares max_clamp_pitch_mm={b.max_clamp_pitch_mm:g} but has 0 clamps")
            continue
        for s0, s1 in zip(stations, stations[1:]):
            span = abs(s1 - s0)
            if span > b.max_clamp_pitch_mm + 1e-6:
                f04.append(
                    f"bundle {b.id} unsupported clamp span {span:.1f} mm "
                    f"(STA {s0:g}..{s1:g}) exceeds max_clamp_pitch_mm={b.max_clamp_pitch_mm:g}"
                )
        # Also verify bundle branch endpoints aren't left unsupported beyond max_clamp_pitch_mm
        br_xs = [pt[0] for br in b.branches for pt in br.points_xy]
        if br_xs:
            if min(stations) - min(br_xs) > b.max_clamp_pitch_mm + 1e-6:
                f04.append(
                    f"bundle {b.id} leading unsupported span {min(stations) - min(br_xs):.1f} mm "
                    f"exceeds max_clamp_pitch_mm={b.max_clamp_pitch_mm:g}"
                )
            if max(br_xs) - max(stations) > b.max_clamp_pitch_mm + 1e-6:
                f04.append(
                    f"bundle {b.id} trailing unsupported span {max(br_xs) - max(stations):.1f} mm "
                    f"exceeds max_clamp_pitch_mm={b.max_clamp_pitch_mm:g}"
                )
    results.append(HarnessCheck(id="HAR-04", name="Domain separation and exclusion zones",
                                ok=not f04, severity="critical", findings=f04))

    # ---- HAR-05: Wire gauge/colour/spec/length completeness
    f05: list[str] = []
    for w in spec.wires:
        if w.length_mm <= 0:
            f05.append(f"{w.id}: non-positive wire length {w.length_mm}")
        if w.gauge_awg is None and w.gauge_mm2 is None:
            f05.append(f"{w.id}: wire gauge not specified")
        if not w.color.strip():
            f05.append(f"{w.id}: wire colour not specified")
        if not w.spec.strip():
            f05.append(f"{w.id}: wire specification not specified")
    results.append(HarnessCheck(id="HAR-05", name="Wire specification completeness",
                                ok=not f05, severity="major", findings=f05))

    # ---- HAR-06: Estimated mass roll-up
    f06: list[str] = []
    mass_kg = estimate_mass_kg(spec)
    if mass_kg <= 0:
        f06.append("estimated harness mass is 0 kg")
    if parent_mass_budget_kg is not None and parent_mass_budget_kg > 0:
        diff_pct = abs(mass_kg - parent_mass_budget_kg) / parent_mass_budget_kg * 100.0
        if diff_pct > mass_tol_pct:
            f06.append(f"estimated harness mass {mass_kg:.3f} kg differs from assembly budget "
                       f"{parent_mass_budget_kg:.3f} kg by {diff_pct:.1f}% (limit {mass_tol_pct:g}%)")
    results.append(HarnessCheck(id="HAR-06", name="Harness mass roll-up",
                                ok=not f06, severity="minor", findings=f06))

    if include_extended:
        results.append(check_connector_pin_capacity(spec))
        results.append(check_bulkhead_feedthroughs(spec))
        results.append(check_formboard_bom_balloons(spec, sheets))

    return results
