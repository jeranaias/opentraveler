"""Declarative wire harness data model (ASME Y14.44).

Models electrical isolation domains, keyed connectors and pin-outs, inline splices, point-to-point
wires (from/to/gauge/colour/spec/length), physical formboard bundles with branch lengths and clamp
points, and deterministic Harness BOM + mass roll-ups. Units: mm, g, kg, V.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import tempfile
import threading
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

#: Approximate cross-sectional area (mm2) by AWG for conductor lookups.
AWG_TO_MM2: dict[int, float] = {
    10: 5.26, 12: 3.31, 14: 2.08, 16: 1.31, 18: 0.82,
    20: 0.52, 22: 0.33, 24: 0.20, 26: 0.13, 28: 0.08,
    29: 0.0647, 30: 0.0509,
}

#: Approximate insulated aircraft/industrial hook-up wire linear mass (g/m) by AWG.
AWG_GRAMS_PER_M: dict[int, float] = {
    10: 54.0, 12: 35.0, 14: 22.5, 16: 14.5, 18: 9.8,
    20: 6.4, 22: 4.3, 24: 2.9, 26: 2.0, 28: 1.4,
    29: 1.0, 30: 0.7,
}

#: Approximate nominal conductor circular-mil area (CMA) by AWG (SAE AS22759/16 & /32 19-strand).
AWG_TO_CMA: dict[int, float] = {
    10: 10380.0, 12: 6530.0, 14: 3831.0, 16: 2426.0, 18: 1900.0,
    20: 1216.0, 22: 754.0, 24: 475.0, 26: 304.0, 28: 190.0, 30: 112.0,
}

#: Catalog crimp-contact wire-gauge envelopes: base_mpn -> (min_awg_thickest, max_awg_thinnest, family_role).
CONTACT_AWG_SPECS: dict[str, tuple[int, int, str]] = {
    # Molex Micro-Fit 3.0 (Series 43030 female sockets / 43031 male pins)
    "43030-0007": (20, 24, "Micro-Fit 3.0 female"),
    "43030-0008": (20, 24, "Micro-Fit 3.0 female"),
    "43030-0009": (20, 24, "Micro-Fit 3.0 female"),
    "43030-0010": (26, 30, "Micro-Fit 3.0 female"),
    "43030-0011": (26, 30, "Micro-Fit 3.0 female"),
    "43030-0012": (26, 30, "Micro-Fit 3.0 female"),
    "43030-0038": (18, 18, "Micro-Fit 3.0 female"),
    "43030-0039": (18, 18, "Micro-Fit 3.0 female"),
    "43030-0040": (18, 18, "Micro-Fit 3.0 female"),
    "43031-0007": (20, 24, "Micro-Fit 3.0 male"),
    "43031-0008": (20, 24, "Micro-Fit 3.0 male"),
    "43031-0009": (20, 24, "Micro-Fit 3.0 male"),
    "43031-0010": (26, 30, "Micro-Fit 3.0 male"),
    "43031-0011": (26, 30, "Micro-Fit 3.0 male"),
    "43031-0012": (26, 30, "Micro-Fit 3.0 male"),
    "43031-0021": (18, 18, "Micro-Fit 3.0 male"),
    "43031-0022": (18, 18, "Micro-Fit 3.0 male"),
    "43031-0023": (18, 18, "Micro-Fit 3.0 male"),
    # Molex Mini-Fit Jr. (Series 5556 female sockets / 5558 male pins)
    "39-00-0038": (18, 24, "Mini-Fit Jr. female"),
    "39-00-0039": (18, 24, "Mini-Fit Jr. female"),
    "39-00-0040": (18, 24, "Mini-Fit Jr. male"),
    "39-00-0041": (18, 24, "Mini-Fit Jr. male"),
    "39-00-0077": (16, 16, "Mini-Fit Jr. female"),
    "39-00-0078": (16, 16, "Mini-Fit Jr. female"),
    "39-00-0079": (16, 16, "Mini-Fit Jr. female"),
    "39-00-0080": (16, 16, "Mini-Fit Jr. female"),
    "39-00-0081": (16, 16, "Mini-Fit Jr. male"),
    "39-00-0082": (16, 16, "Mini-Fit Jr. male"),
    # JST GH (1.25 mm) & XH (2.50 mm)
    "SSHL-002T-P0.2": (26, 30, "JST-GH female"),
    "SXH-001T-P0.6": (22, 28, "JST-XH female"),
    # Deutsch DTM Size 20 stamped & formed
    "1060-20-0122": (16, 22, "Deutsch Size 20 pin"),
    "1062-20-0122": (16, 22, "Deutsch Size 20 socket"),
    # TE AMPMODU Mod IV (2.54 mm)
    "1-87523-9": (20, 24, "TE Mod IV female"),
    "87523-4": (20, 24, "TE Mod IV female"),
    "87666-1": (22, 26, "TE Mod IV female"),
    "87666-2": (22, 26, "TE Mod IV female"),
    "87666-5": (22, 26, "TE Mod IV female"),
}


def lookup_contact_awg_spec(contact_pn: str | None) -> tuple[int, int, str] | None:
    """Return ``(min_awg_thickest, max_awg_thinnest, family_role)`` for a known catalog contact MPN."""
    if not contact_pn:
        return None
    raw = contact_pn.strip().upper()
    if raw in CONTACT_AWG_SPECS:
        return CONTACT_AWG_SPECS[raw]
    parts = raw.split()
    if parts and parts[-1] in CONTACT_AWG_SPECS:
        return CONTACT_AWG_SPECS[parts[-1]]
    return None


#: IEC 60757 two-letter colour abbreviations.
COLOR_NAMES: dict[str, str] = {
    "BK": "Black", "BN": "Brown", "RD": "Red", "OG": "Orange", "YE": "Yellow",
    "GN": "Green", "BU": "Blue", "VT": "Violet", "GY": "Grey", "WH": "White",
    "PK": "Pink", "TQ": "Turquoise", "SR": "Silver", "GD": "Gold",
}


class Domain(BaseModel):
    """Named electrical isolation domain (power bus, isolated logic, actuator bus, etc.)."""

    id: str
    name: str
    nominal_voltage_v: float | None = None
    return_topology: str = "single-point"
    min_separation_mm: float = 0.0
    segregated_from: list[str] = Field(default_factory=list)


class Pin(BaseModel):
    """One cavity / pin of a connector."""

    pin: str  # "1", "2", "A", "B" ...
    signal: str = ""
    contact_pn: str | None = None
    seal_pn: str | None = None
    plugged: bool = False  # True: spare cavity fitted with a cavity plug
    notes: str = ""


class Connector(BaseModel):
    """A connector, bulkhead disconnect, or terminal block on the harness."""

    id: str  # reference designator: "J1", "P2" ...
    name: str = ""
    part_number: str
    mpn: str = ""
    family: str = ""
    gender: Literal["plug", "receptacle", "inline_plug", "inline_receptacle", "terminal", "lug"] = "plug"
    key_code: str | None = None  # keying/polarisation code (e.g. "A", "B", "N")
    cavity_count: int = 0
    pin_count: int | None = None  # optional alias for cavity_count (used by HAR-07)
    is_feedthrough: bool = False  # True: bulkhead feedthrough / pass-through node (HAR-08)
    mating_with: str | None = None
    domain: str | None = None
    bay: str = ""
    station_mm: float | None = None
    coords_mm: tuple[float, float, float] | None = None
    formboard_xy: tuple[float, float] | None = None  # 2D formboard tip coordinates (mm)
    backshell_pn: str | None = None
    wedgelock_pn: str | None = None
    contacts_included: bool = False
    mating_mpn: str = ""
    in_bom: bool = True
    mass_g: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    pins: list[Pin] = Field(default_factory=list)

    def pin_map(self) -> dict[str, Pin]:
        out: dict[str, Pin] = {}
        dups: list[str] = []
        for p in self.pins:
            if p.pin in out:
                dups.append(p.pin)
            else:
                out[p.pin] = p
        if dups:
            raise ValueError(f"connector {self.id} has duplicate pin id(s): {', '.join(sorted(set(dups)))}")
        return out

    @property
    def effective_pin_count(self) -> int:
        """Declared pin/cavity capacity (pin_count if set, else cavity_count, else len(pins))."""
        if self.pin_count is not None and self.pin_count > 0:
            return int(self.pin_count)
        if self.cavity_count > 0:
            return int(self.cavity_count)
        return len(self.pins)


class Splice(BaseModel):
    """An inline butt, ring, ultrasonic, or solder-sleeve splice joining >= 2 wires."""

    id: str  # "SP1"
    name: str = ""
    part_number: str
    mpn: str = ""
    splice_type: Literal["butt", "inline", "ring", "ultrasonic", "solder_sleeve", "crimp_seal"] = "inline"
    domain: str | None = None
    bay: str = ""
    bundle_id: str | None = None
    formboard_xy: tuple[float, float] | None = None
    station_mm: float | None = None
    mass_g: float = Field(default=1.5, ge=0, allow_inf_nan=False)


class Wire(BaseModel):
    """One point-to-point conductor in the harness."""

    id: str  # "W01"
    from_ref: str  # connector or splice id
    from_pin: str = ""  # cavity/pin id (blank for a splice)
    to_ref: str
    to_pin: str = ""
    domain: str = ""
    signal: str = ""
    gauge_awg: int | None = None
    gauge_mm2: float | None = None
    color: str = "WH"  # IEC 60757 code ("RD", "BK", "WH/BU")
    spec: str = "M22759/32"
    length_mm: float = Field(gt=0, allow_inf_nan=False)
    shielded: bool = False
    shield_group: str | None = None
    twisted_group: str | None = None
    bundle_id: str | None = None
    via_nodes: list[str] = Field(default_factory=list)  # explicit pass-through / feedthrough nodes traversed
    part_number: str | None = None

    @property
    def from_label(self) -> str:
        return f"{self.from_ref}:{self.from_pin}" if self.from_pin else self.from_ref

    @property
    def to_label(self) -> str:
        return f"{self.to_ref}:{self.to_pin}" if self.to_pin else self.to_ref

    @property
    def gauge_label(self) -> str:
        if self.gauge_awg is not None:
            return f"{self.gauge_awg} AWG"
        if self.gauge_mm2 is not None:
            return f"{self.gauge_mm2:g} mm2"
        return ""

    @property
    def area_mm2(self) -> float:
        if self.gauge_mm2 is not None:
            return self.gauge_mm2
        if self.gauge_awg is not None:
            if self.gauge_awg not in AWG_TO_MM2:
                raise ValueError(f"Unknown AWG gauge {self.gauge_awg}: not in AWG_TO_MM2 lookup table")
            return AWG_TO_MM2[self.gauge_awg]
        return 0.5

    @property
    def mass_g(self) -> float:
        if self.gauge_awg is not None:
            if self.gauge_awg not in AWG_GRAMS_PER_M:
                raise ValueError(f"Unknown AWG gauge {self.gauge_awg}: not in AWG_GRAMS_PER_M lookup table")
            g_per_m = AWG_GRAMS_PER_M[self.gauge_awg]
        else:
            # Copper ~8.9 g/cm3 + ~40% insulation allowance
            g_per_m = self.area_mm2 * 12.5
        if self.shielded:
            g_per_m *= 1.35
        return g_per_m * (self.length_mm / 1000.0)


class ClampPoint(BaseModel):
    """A P-clamp, cable tie, grommet, or strain-relief mounting point along a bundle."""

    id: str  # "CL1"
    kind: Literal["p_clamp", "cable_tie", "grommet", "saddle", "strain_relief"] = "p_clamp"
    part_number: str = ""
    mpn: str = ""
    description: str = ""
    at_xy: tuple[float, float]  # formboard coordinates (mm)
    station_mm: float | None = None  # distance along trunk from primary datum (mm)
    bundle_id: str = ""
    mass_g: float = Field(default=2.0, ge=0, allow_inf_nan=False)


class BundleBranch(BaseModel):
    """One trunk segment or breakout leg on the 2D formboard."""

    id: str  # "BR1"
    from_node: str  # connector id, splice id, or breakout node name ("BK1")
    to_node: str
    points_xy: list[tuple[float, float]] = Field(default_factory=list)
    length_mm: float | None = None  # if omitted, computed from polyline length
    diameter_mm: float = Field(default=6.0, gt=0, allow_inf_nan=False)
    protection: str = "PET BRAID SLEEVE"
    protection_pn: str | None = None
    wire_ids: list[str] = Field(default_factory=list)

    def computed_length_mm(self) -> float:
        if self.length_mm is not None:
            return self.length_mm
        tot = 0.0
        for a, b in zip(self.points_xy, self.points_xy[1:]):
            tot += math.hypot(b[0] - a[0], b[1] - a[1])
        return round(tot, 1)


class Bundle(BaseModel):
    """A physical harness bundle/trunk with branches, sleeving, clamps, and separation tags."""

    id: str  # "B1"
    name: str = ""
    domain: str = ""
    protection: str = "PET BRAID SLEEVE"
    protection_pn: str | None = None
    diameter_mm: float = Field(default=8.0, gt=0, allow_inf_nan=False)
    branches: list[BundleBranch] = Field(default_factory=list)
    clamps: list[ClampPoint] = Field(default_factory=list)
    polyline_3d_mm: list[tuple[float, float, float]] = Field(default_factory=list)
    min_separation_mm: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    max_clamp_pitch_mm: float | None = None
    clearance_tags: list[str] = Field(default_factory=list)


class ExclusionZone(BaseModel):
    """A keep-out region that no harness bundle may cross (e.g. hot exhaust, fuel cell, moving linkage)."""

    id: str
    name: str
    rect_xy: tuple[float, float, float, float]  # x0, y0, x1, y1 in formboard/planform mm
    reason: str = "KEEP-OUT"


class Bulkhead(BaseModel):
    """A physical bulkhead or compartment partition separating two bays (HAR-08).
    Any wire crossing between `from_bay` and `to_bay` must traverse a named pass-through
    or feedthrough node listed in `pass_through_nodes` (or a connector with `is_feedthrough=True`)."""

    id: str
    name: str = ""
    from_bay: str
    to_bay: str
    pass_through_nodes: list[str] = Field(default_factory=list)


class HarnessComponent(BaseModel):
    """A discrete physical harness BOM device (fuse, relay, breaker, diode, switch, sensor)
    that must appear on the formboard with a BOM balloon (HAR-09)."""

    id: str  # e.g. "F1", "K1"
    name: str = ""
    part_number: str
    mpn: str = ""
    category: Literal["fuse", "relay", "breaker", "diode", "switch", "sensor", "component"] = "component"
    bay: str = ""
    formboard_xy: tuple[float, float] | None = None
    mass_g: float = Field(default=5.0, ge=0, allow_inf_nan=False)


class HarnessAccessory(BaseModel):
    """Additional procurable harness hardware: fuses, fuse holders, relay sockets, glands, tubing, ferrites, markers."""

    id: str
    part_number: str
    description: str
    spec_or_mpn: str = ""
    qty: float = Field(default=1.0, gt=0, allow_inf_nan=False)
    unit: str = "ea"
    category: str = "accessory"  # fuse | fuse_holder | relay | gland | tubing | ferrite | marker | accessory
    bay: str = ""
    station_mm: float | None = None
    mass_g: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    ref_des: str = ""


class BomItem(BaseModel):
    """One rolled-up line of the Harness Bill of Materials."""

    find: int
    part_number: str
    description: str
    spec_or_mpn: str = ""
    qty: float
    unit: str = "ea"
    ref_des: str = ""
    category: str = "component"  # connector | backshell | contact | seal | splice | wire | protection | clamp


class HarnessCheck(BaseModel):
    """Result of one automated harness design/drawing check (HAR-01..HAR-06)."""

    id: str
    name: str
    ok: bool
    severity: Literal["critical", "major", "minor"] = "major"
    findings: list[str] = Field(default_factory=list)


class HarnessSpec(BaseModel):
    """Complete declarative specification for a wire harness assembly."""

    part_number: str
    revision: str = "A"
    description: str = ""
    project: str | None = None
    standard: str = "ASME Y14.44-2008 / IPC/WHMA-A-620 CLASS 2"
    length_tol_mm: float = 5.0
    length_tol_plus_mm: float | None = None
    length_tol_minus_mm: float | None = None
    wire_waste_pct: float = Field(default=10.0, ge=0, allow_inf_nan=False)
    domains: list[Domain] = Field(default_factory=list)
    connectors: list[Connector] = Field(default_factory=list)
    splices: list[Splice] = Field(default_factory=list)
    wires: list[Wire] = Field(default_factory=list)
    bundles: list[Bundle] = Field(default_factory=list)
    exclusion_zones: list[ExclusionZone] = Field(default_factory=list)
    bulkheads: list[Bulkhead] = Field(default_factory=list)
    components: list[HarnessComponent] = Field(default_factory=list)
    accessories: list[HarnessAccessory] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    def connector(self, cid: str) -> Connector | None:
        return next((c for c in self.connectors if c.id == cid), None)

    def splice(self, sid: str) -> Splice | None:
        return next((s for s in self.splices if s.id == sid), None)

    def domain_by_id(self, did: str) -> Domain | None:
        return next((d for d in self.domains if d.id == did), None)


def harness_bom(spec: HarnessSpec) -> list[BomItem]:
    """Build the deterministic Harness BOM: connectors, backshells, contacts, seals, splices,
    bulk wire rolled up by (spec, gauge, color) in metres (+ waste), sleeving and clamps."""
    items: list[BomItem] = []
    find = 0

    def add(pn: str, desc: str, spec_mpn: str, qty: float, unit: str, refs: list[str], cat: str) -> None:
        nonlocal find
        find += 1
        items.append(BomItem(find=find, part_number=pn, description=desc, spec_or_mpn=spec_mpn,
                             qty=round(qty, 3) if unit == "m" else qty, unit=unit,
                             ref_des=", ".join(refs), category=cat))

    # 1. Connectors grouped by (part_number, key_code)
    conn_groups: dict[tuple[str, str], list[Connector]] = {}
    for c in spec.connectors:
        if not c.in_bom:
            continue
        conn_groups.setdefault((c.part_number, c.key_code or ""), []).append(c)
    for (pn, kc), grp in conn_groups.items():
        c0 = grp[0]
        ktxt = f" KEY {kc}" if kc else ""
        incl_txt = " [CONTACTS INCL.]" if c0.contacts_included else ""
        desc = f"{c0.name or c0.family or 'Connector'} ({c0.gender.replace('_', ' ')}){ktxt}{incl_txt}"
        add(pn, desc, c0.mpn or c0.family, float(len(grp)), "ea", [c.id for c in grp], "connector")

    # 2. Backshells & secondary locking wedges (wedgelocks)
    bs_groups: dict[str, list[str]] = {}
    wl_groups: dict[str, list[str]] = {}
    for c in spec.connectors:
        if not c.in_bom:
            continue
        if c.backshell_pn:
            bs_groups.setdefault(c.backshell_pn, []).append(c.id)
        if c.wedgelock_pn:
            wl_groups.setdefault(c.wedgelock_pn, []).append(c.id)
    for pn, refs in bs_groups.items():
        add(pn, "Connector backshell / strain relief", pn, float(len(refs)), "ea", refs, "backshell")
    for pn, refs in wl_groups.items():
        add(pn, "Connector secondary locking wedge", pn, float(len(refs)), "ea", refs, "wedgelock")

    # 3. Contacts & cavity seals/plugs
    contacts: dict[str, tuple[int, list[str]]] = {}
    seals: dict[str, tuple[int, list[str]]] = {}
    for c in spec.connectors:
        if not c.in_bom:
            continue
        for p in c.pins:
            if p.contact_pn and not p.plugged and not c.contacts_included:
                cnt, refs = contacts.get(p.contact_pn, (0, []))
                if c.id not in refs:
                    refs.append(c.id)
                contacts[p.contact_pn] = (cnt + 1, refs)
            if p.seal_pn and (p.plugged or not c.contacts_included):
                cnt, refs = seals.get(p.seal_pn, (0, []))
                if c.id not in refs:
                    refs.append(c.id)
                seals[p.seal_pn] = (cnt + 1, refs)
    for pn, (cnt, refs) in contacts.items():
        spec_info = lookup_contact_awg_spec(pn)
        if spec_info is not None:
            min_a, max_a, role = spec_info
            awg_txt = f"{min_a} AWG" if min_a == max_a else f"{min_a}-{max_a} AWG"
            c_desc = f"Crimp contact — {role} ({awg_txt})"
        else:
            c_desc = "Crimp contact"
        add(pn, c_desc, pn, float(cnt), "ea", refs, "contact")
    for pn, (cnt, refs) in seals.items():
        add(pn, "Cavity seal / plug", pn, float(cnt), "ea", refs, "seal")

    # 4. Splices
    sp_groups: dict[str, list[Splice]] = {}
    for sp in spec.splices:
        sp_groups.setdefault(sp.part_number, []).append(sp)
    for pn, grp in sp_groups.items():
        s0 = grp[0]
        desc = s0.name or f"{s0.splice_type.replace('_', ' ').title()} splice"
        add(pn, desc, s0.mpn or s0.splice_type, float(len(grp)), "ea", [s.id for s in grp], "splice")

    # 5. Bulk wire rolled up by (part_number, gauge, color, shielded, spec)
    wire_groups: dict[tuple[str, str, str, bool, str], tuple[float, list[str]]] = {}
    waste_mult = 1.0 + max(0.0, spec.wire_waste_pct) / 100.0
    for w in spec.wires:
        pn = w.part_number or f"WIRE-{w.gauge_awg or w.gauge_mm2}-{w.color}"
        key = (pn, w.gauge_label, w.color, w.shielded, w.spec)
        tot_mm, refs = wire_groups.get(key, (0.0, []))
        refs.append(w.id)
        wire_groups[key] = (tot_mm + w.length_mm, refs)
    for (pn, glbl, col, shld, spc), (tot_mm, refs) in wire_groups.items():
        sp_u = spc.upper()
        pn_u = pn.upper()
        m_rg = re.search(r"\bRG-?(\d+(?:[A-Z]*(?:/U)?)?)\b", sp_u) or re.search(r"\bRG-?(\d+(?:[A-Z]*(?:/U)?)?)\b", pn_u)
        if m_rg:
            rg_tok = f"RG-{m_rg.group(1)}"
            imp = "50 Ohm " if rg_tok.startswith("RG-316") or "50" in sp_u else ""
            desc = f"RF coaxial cable {imp}{rg_tok} {col}"
        elif "MIL-DTL-17" in sp_u:
            desc = f"RF coaxial cable {spc} {col}"
        else:
            sh_txt = ", shielded" if shld else ""
            desc = f"Hook-up wire {glbl} {col}{sh_txt}"
        qty_m = round((tot_mm / 1000.0) * waste_mult, 2)
        add(pn, desc, spc, qty_m, "m", refs, "wire")

    # 6. Sleeving / loom protection
    prot_groups: dict[tuple[str, str], tuple[float, list[str]]] = {}
    for b in spec.bundles:
        for br in b.branches:
            prot = br.protection or b.protection
            if not prot:
                continue
            pn = br.protection_pn or b.protection_pn or f"SLV-{int(round(br.diameter_mm))}MM"
            tot_mm, refs = prot_groups.get((pn, prot), (0.0, []))
            refs.append(br.id)
            prot_groups[(pn, prot)] = (tot_mm + br.computed_length_mm(), refs)
    for (pn, prot), (tot_mm, refs) in prot_groups.items():
        add(pn, f"Bundle protection: {prot}", prot, round((tot_mm / 1000.0) * waste_mult, 2), "m", refs, "protection")

    # 7. Clamps / cable ties / grommets
    clamp_groups: dict[tuple[str, str, str], list[str]] = {}
    for b in spec.bundles:
        for cl in b.clamps:
            pn = cl.part_number or f"CLAMP-{cl.kind.upper()}"
            desc = cl.description or cl.kind.replace("_", " ").title()
            spec_mpn = cl.mpn or pn
            clamp_groups.setdefault((pn, desc, spec_mpn), []).append(cl.id)
    for (pn, desc, spec_mpn), refs in clamp_groups.items():
        add(pn, desc, spec_mpn, float(len(refs)), "ea", refs, "clamp")

    # 8. Accessories (fuses, fuse holders, relay sockets, glands, tubing, ferrites, markers)
    acc_groups: dict[tuple[str, str, str, str, str], tuple[float, list[str]]] = {}
    for acc in spec.accessories:
        key = (acc.part_number, acc.description, acc.spec_or_mpn or acc.part_number, acc.unit, acc.category)
        tot_q, refs = acc_groups.get(key, (0.0, []))
        r_lbl = acc.ref_des or acc.id
        if r_lbl and r_lbl not in refs:
            refs.append(r_lbl)
        acc_groups[key] = (tot_q + acc.qty, refs)
    for (pn, desc, spec_mpn, unit, cat), (tot_q, refs) in acc_groups.items():
        add(pn, desc, spec_mpn, tot_q, unit, refs, cat)

    # 8. Discrete harness components (fuses, relays, breakers, diodes, etc.)
    comp_groups: dict[tuple[str, str, str], list[HarnessComponent]] = {}
    for comp in spec.components:
        comp_groups.setdefault((comp.part_number, comp.category, comp.name), []).append(comp)
    for (pn, cat, name), grp in comp_groups.items():
        c0 = grp[0]
        desc = name or cat.replace("_", " ").title()
        add(pn, desc, c0.mpn or pn, float(len(grp)), "ea", [c.id for c in grp], cat)

    return items


def bom_find_for_ref(bom: list[BomItem], ref_des: str) -> int | None:
    """Look up the exact BOM Find integer whose ref_des list contains ``ref_des``."""
    target = ref_des.strip()
    if not target:
        return None
    for item in bom:
        tokens = [r.strip() for r in item.ref_des.split(",") if r.strip()]
        if target in tokens:
            return item.find
    return None


def total_wire_length_m(spec: HarnessSpec) -> float:
    return round(sum(w.length_mm for w in spec.wires) / 1000.0, 3)


_PROTECTION_MASS_FACTOR: tuple[tuple[tuple[str, ...], float], ...] = (
    (("HEATSHRINK", "HEAT SHRINK", "HEAT-SHRINK", "RAYCHEM", "DR-25", "POLYOLEFIN"), 2.4),
    (("CONVOLUTED", "CORRUGATED", "LOOM"), 2.0),
    (("SPIRAL",), 1.8),
    (("TAPE", "PTFE", "KAPTON"), 0.9),
    (("BRAID", "PET"), 1.5),
)


def _sleeving_grams_per_m(protection: str, diameter_mm: float) -> float:
    """Linear mass (g/m) for bundle protection keyed off protection family and diameter."""
    pu = (protection or "").upper()
    factor = 1.5
    for tokens, rate in _PROTECTION_MASS_FACTOR:
        if any(tok in pu for tok in tokens):
            factor = rate
            break
    return factor * max(diameter_mm, 3.0)


def _raw_mass_g(spec: HarnessSpec) -> float:
    grams = 0.0
    for w in spec.wires:
        grams += w.mass_g
    for c in spec.connectors:
        if not c.in_bom:
            continue
        grams += c.mass_g if c.mass_g > 0 else max(4.0, 1.5 * max(len(c.pins), c.cavity_count, 1))
        if c.wedgelock_pn:
            grams += 1.0
    for sp in spec.splices:
        grams += sp.mass_g
    for b in spec.bundles:
        for br in b.branches:
            prot = br.protection or b.protection
            grams += (br.computed_length_mm() / 1000.0) * _sleeving_grams_per_m(prot, br.diameter_mm)
        for cl in b.clamps:
            grams += cl.mass_g
    for comp in spec.components:
        grams += comp.mass_g
    for acc in spec.accessories:
        grams += acc.mass_g * acc.qty
    return grams


def estimate_mass_g(spec: HarnessSpec) -> float:
    """Estimated total harness mass in grams.

    Note: ``Connector.mass_g`` represents the connector assembly mass (housing,
    contacts, seals, and backshell unless additional hardware is modeled as
    ``HarnessAccessory`` items). Sleeving mass scales by protection family and
    branch diameter (braid ~1.5 * max(d, 3.0) g/m).
    """
    return round(_raw_mass_g(spec), 2)


def estimate_mass_kg(spec: HarnessSpec) -> float:
    """Estimated total harness mass in kg (wires + connectors + splices + clamps + sleeving)."""
    return round(_raw_mass_g(spec) / 1000.0, 4)


_SAVE_LOCKS_GUARD = threading.Lock()
_SAVE_LOCKS: dict[Path, threading.Lock] = {}


def _path_lock(resolved: Path) -> threading.Lock:
    with _SAVE_LOCKS_GUARD:
        lk = _SAVE_LOCKS.get(resolved)
        if lk is None:
            lk = threading.Lock()
            _SAVE_LOCKS[resolved] = lk
        return lk


def resolve_harness_path(
    path: str | Path,
    *,
    root: str | Path | None = None,
    must_exist: bool = True,
) -> Path:
    """Validate and resolve a harness JSON path, rejecting traversal and root escapes."""
    raw_s = str(path)
    if not raw_s.strip() or "\x00" in raw_s:
        raise ValueError(f"invalid harness path: {path!r}")
    p = Path(raw_s)
    if ".." in p.parts:
        raise ValueError(f"harness path must not contain '..' traversal segments: {path!r}")
    if root is not None:
        base = Path(root).resolve()
        candidate = (base / p) if not p.is_absolute() else p
        resolved = candidate.resolve()
        if not resolved.is_relative_to(base):
            raise ValueError(f"harness path {path!r} escapes allowed root {base}")
    else:
        resolved = p.resolve()
    if must_exist:
        st = resolved.stat()
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"harness path is not a regular file: {resolved}")
    return resolved


def harness_sha256(spec: HarnessSpec) -> str:
    """Deterministic SHA-256 hex digest of a HarnessSpec canonical JSON payload."""
    canonical = json.dumps(spec.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def load_harness(
    path: str | Path,
    *,
    root: str | Path | None = None,
    verify_bom: bool = True,
) -> HarnessSpec:
    p = resolve_harness_path(path, root=root, must_exist=True)
    payload = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"harness JSON must be an object: {p}")
    spec_data = {k: v for k, v in payload.items() if k not in ("bom", "sha256")}
    spec = HarnessSpec.model_validate(spec_data)
    if verify_bom and "bom" in payload:
        raw_bom = payload["bom"]
        if not isinstance(raw_bom, list):
            raise ValueError("harness JSON 'bom' field must be a list")
        loaded_bom = [BomItem.model_validate(item) for item in raw_bom]
        expected_bom = harness_bom(spec)
        if loaded_bom != expected_bom:
            raise ValueError("embedded 'bom' in harness JSON does not match computed harness_bom(spec)")
    if "sha256" in payload:
        expected_sha = harness_sha256(spec)
        if payload["sha256"] != expected_sha:
            raise ValueError(f"harness JSON sha256 mismatch: expected {expected_sha}, got {payload['sha256']!r}")
    return spec


def save_harness(
    spec: HarnessSpec,
    path: str | Path,
    *,
    include_bom: bool = False,
    root: str | Path | None = None,
) -> Path:
    p = resolve_harness_path(path, root=root, must_exist=False)
    p.parent.mkdir(parents=True, exist_ok=True)
    if include_bom:
        payload = spec.model_dump(mode="json")
        payload["bom"] = [b.model_dump(mode="json") for b in harness_bom(spec)]
        payload["sha256"] = harness_sha256(spec)
        text = json.dumps(payload, indent=1) + "\n"
    else:
        text = spec.model_dump_json(indent=1) + "\n"
    lock = _path_lock(p)
    with lock:
        fd, tmp_name = tempfile.mkstemp(prefix=f".{p.name}.", suffix=".tmp", dir=str(p.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fp:
                fp.write(text)
                fp.flush()
                os.fsync(fp.fileno())
            os.replace(tmp_name, p)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
    return p
