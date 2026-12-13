"""Production tooling & fixture assembly drawing engine (ASME Y14.24 / Y14.34 / Y14.3).

Provides reusable, zero-decimation STEP loading, painter-safe planar mesh subdivision,
controlled CAM-master cross-referencing (CNC nests & FDM print STLs), automated upstream
manufacturability / stock-thickness parity auditing, and ASME-compliant InstallationSpec
construction for production tooling assemblies (boards, cradles, gantries, drill templates,
and transport racks).
"""

from __future__ import annotations

import csv
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

import numpy as np

from . import mesh as M
from .installation import (
    ComponentBody,
    InstallationSpec,
    PartsListRow,
    ViewDatum,
    ViewDim,
)

COL_MDF = (0.94, 0.94, 0.92)
COL_PLY = (0.95, 0.93, 0.88)
COL_PRINT = (0.87, 0.92, 0.97)
COL_METAL = (0.83, 0.85, 0.89)
COL_ACCENT = (0.86, 0.93, 0.97)
COL_REF = (0.93, 0.93, 0.94)

ISO_SCALES: tuple[float, ...] = (1.0, 0.5, 0.4, 0.25, 0.2, 0.1, 0.05, 0.04, 0.025, 0.02, 0.01)
SCALE_LABELS: dict[float, str] = {
    1.0: "1:1",
    0.5: "1:2",
    0.4: "1:2.5",
    0.25: "1:4",
    0.2: "1:5",
    0.1: "1:10",
    0.05: "1:20",
    0.04: "1:25",
    0.025: "1:40",
    0.02: "1:50",
    0.01: "1:100",
}

# Caller-supplied nest filename prefix -> controlled nest drawing PN (empty default in public library)
_NEST_FILE_PREFIX_MAP: dict[str, str] = {}

# Optional caller-supplied supplemental tooling nests (empty default in public library)
DEFAULT_SUPPLEMENT_NEST_MAP: dict[str, tuple[str, str]] = {}


# ---------------------------------------------------------------- STEP loading & mesh hygiene


def load_tooling_step_solids(
    step_path: str | Path,
    *,
    small_deflection: float = 0.05,
    default_deflection: float = 0.25,
    small_feature_threshold_mm: float = 45.0,
) -> tuple[list[M.Mesh], tuple[float, float, float]]:
    """Tessellate every solid in a tooling STEP assembly via OCCT with ZERO destructive decimation.

    Automatically selects fine ``small_deflection`` when the assembly contains small precision
    bodies (e.g. drill bushings, guide pockets) so circular bores project smoothly without
    faceting or stray triangulation chords. Returns ``(solids, (env_x, env_y, env_z))`` where
    the envelope is measured directly from the un-decimated B-rep tessellation.
    """
    p = Path(step_path)
    solids = M.read_step_solids(p, deflection=default_deflection)
    if not solids:
        return [], (0.0, 0.0, 0.0)
    needs_fine = False
    for s in solids:
        lo, hi = s.bounds
        sz = np.sort(hi - lo)
        # Small precision cylinders/bushings (two dims <= threshold, e.g. 10x10x8 mm) or compact templates
        if float(sz[1]) <= small_feature_threshold_mm:
            needs_fine = True
            break
    if needs_fine and small_deflection < default_deflection:
        solids = M.read_step_solids(p, deflection=small_deflection)
    all_lo = np.min([s.bounds[0] for s in solids], axis=0)
    all_hi = np.max([s.bounds[1] for s in solids], axis=0)
    env = (float(all_hi[0] - all_lo[0]), float(all_hi[1] - all_lo[1]), float(all_hi[2] - all_lo[2]))
    return solids, env


def subdivide_mesh_edges(mesh: M.Mesh, max_edge_mm: float = 35.0, max_faces: int = 8000) -> M.Mesh:
    """Watertight uniform 1-to-4 midpoint subdivision until max edge <= ``max_edge_mm``.

    Splits every triangle uniformly into 4 sub-triangles per pass so shared edges match
    vertex-for-vertex with ZERO T-junctions and ZERO spurious open boundary edges.
    """
    if len(mesh.f) == 0 or max_edge_mm <= 0.0:
        return mesh
    tri = mesh.v[mesh.f].copy()
    for _ in range(4):
        el = np.linalg.norm(tri - np.roll(tri, -1, axis=1), axis=2)
        if float(el.max()) <= max_edge_mm or len(tri) * 4 > max_faces:
            break
        a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
        ab = 0.5 * (a + b)
        bc = 0.5 * (b + c)
        ca = 0.5 * (c + a)
        tri = np.concatenate(
            [
                np.stack([a, ab, ca], axis=1),
                np.stack([ab, b, bc], axis=1),
                np.stack([ca, bc, c], axis=1),
                np.stack([ab, bc, ca], axis=1),
            ],
            axis=0,
        )
    flat = tri.reshape(-1, 3)
    key = np.round(flat, 5)
    uniq, inv = np.unique(key, axis=0, return_inverse=True)
    return M.Mesh(uniq.astype(float), inv.reshape(-1, 3).astype(np.int64))


def rotate_meshes_base_horizontal(
    meshes: Sequence[M.Mesh],
) -> tuple[list[M.Mesh], Callable[[tuple[float, float, float]], tuple[float, float, float]]]:
    """Rotate a fixture modelled with its base in the vertical YZ plane (thickness along +X)
    by 90 deg about Y so the base rests horizontal at Z = 0..thk and uprights stand along +Z.

    Mapping: ``(x, y, z) -> (z_max - z, y - y_min, x - x_min)`` (right-handed rigid rotation +
    origin shift with det = +1, preserving outward face winding).
    """
    non_empty = [m.v for m in meshes if len(m.v)]
    if not non_empty:
        return [M.Mesh(m.v.copy(), m.f.copy()) for m in meshes], (lambda pt: pt)

    all_v = np.vstack(non_empty)
    x0, y0 = float(all_v[:, 0].min()), float(all_v[:, 1].min())
    z_max = float(all_v[:, 2].max())

    def _map_arr(v: np.ndarray) -> np.ndarray:
        return np.column_stack([z_max - v[:, 2], v[:, 1] - y0, v[:, 0] - x0])

    def map_pt(pt: tuple[float, float, float]) -> tuple[float, float, float]:
        return (z_max - pt[2], pt[1] - y0, pt[0] - x0)

    out = [
        M.Mesh(_map_arr(m.v), m.f.copy()) if len(m.v) else M.Mesh(m.v.copy(), m.f.copy())
        for m in meshes
    ]
    return out, map_pt


def match_solids_to_components(
    solids: Sequence[M.Mesh],
    components: Sequence[dict],
    *,
    tol_mm: float = 95.0,
) -> list[int | None]:
    """Match tessellated STEP solids to fixture component entries by scaled 6D bbox proximity."""
    sbounds = [np.concatenate(s.bounds) for s in solids]
    used: set[int] = set()
    matched: list[int | None] = []
    for comp in components:
        cb = comp.get("bbox_mm")
        pick: int | None = None
        if cb and len(cb) == 6 and sbounds:
            cb_arr = np.asarray(cb, dtype=float)
            diag = float(np.linalg.norm(cb_arr[3:] - cb_arr[:3]))
            eff_tol = min(tol_mm, max(15.0, 0.25 * diag))
            best_j, best_d, runner_d = None, math.inf, math.inf
            for j, sb in enumerate(sbounds):
                if j in used:
                    continue
                d = float(np.linalg.norm(cb_arr - sb))
                if d < best_d:
                    runner_d = best_d
                    best_d, best_j = d, j
                elif d < runner_d:
                    runner_d = d
            if best_j is not None and best_d < eff_tol and (runner_d >= eff_tol or (runner_d - best_d) >= 5.0):
                pick = best_j
        if pick is not None:
            used.add(pick)
        matched.append(pick)
    return matched


def choose_ortho_scale(
    bodies: Sequence[ComponentBody],
    *,
    target_w: float = 245.0,
    target_h: float = 132.0,
    max_sum_xy: float = 355.0,
) -> tuple[float, str]:
    """Select the largest ISO 5455 scale fitting Side, Top, and End views cleanly on A2."""
    pts_list = [b.mesh.v for b in bodies if len(b.mesh.v) > 0]
    if not pts_list:
        return 0.02, "1:50"
    pts = np.vstack(pts_list)
    dx = max(1.0, float(pts[:, 0].max() - pts[:, 0].min()))
    dy = max(1.0, float(pts[:, 1].max() - pts[:, 1].min()))
    dz = max(1.0, float(pts[:, 2].max() - pts[:, 2].min()))
    for sc in ISO_SCALES:
        if dx * sc <= target_w and dy * sc <= target_h and dz * sc <= target_h and (dx + dy) * sc <= max_sum_xy:
            return sc, SCALE_LABELS[sc]
    return 0.02, "1:50"


# ---------------------------------------------------------------- Live Tooling Catalog & Parity Audits


@dataclass
class ToolingCatalog:
    """Read-only index of controlled tooling metadata, CAM nests, print STLs, and BOM."""

    tooling_dir: Path
    fixtures_by_id: dict[str, dict] = field(default_factory=dict)
    comp_by_pn: dict[str, dict] = field(default_factory=dict)
    bom_by_pn: dict[str, dict[str, str]] = field(default_factory=dict)
    part_to_nest: dict[str, tuple[str, str]] = field(default_factory=dict)  # pn -> (nest_id, dxf_name)
    part_to_stl: dict[str, str] = field(default_factory=dict)  # pn -> exact .stl filename

    @classmethod
    def from_tooling_dir(
        cls,
        tooling_dir: str | Path,
        *,
        supplement_nest_map: dict[str, tuple[str, str]] | None = None,
        nest_file_prefix_map: dict[str, str] | None = None,
    ) -> "ToolingCatalog":
        root = Path(tooling_dir)
        cat = cls(tooling_dir=root)
        fx_path = root / "fixtures.json"
        if fx_path.is_file():
            data = json.loads(fx_path.read_text(encoding="utf-8"))
            for fx in data.get("fixtures", []):
                cat.fixtures_by_id[fx["id"]] = fx
                for c in fx.get("components") or []:
                    pn = (c.get("pn") or "").strip()
                    if pn:
                        cat.comp_by_pn[pn] = c
        bom_path = root / "tooling_BOM.csv"
        if bom_path.is_file():
            with bom_path.open(encoding="utf-8", newline="") as f:
                for row in csv.DictReader(f):
                    pn = (row.get("part_number") or "").strip()
                    if pn:
                        cat.bom_by_pn[pn] = row
        # Scan controlled nest DXFs for exact PN -> (nest_id, dxf_name)
        nests_dir = root / "nests"
        pfx_map = dict(_NEST_FILE_PREFIX_MAP)
        if nest_file_prefix_map:
            pfx_map.update(nest_file_prefix_map)
        if nests_dir.is_dir():
            import ezdxf

            for dp in sorted(nests_dir.glob("*.dxf")):
                nest_pn = ""
                for pfx, npn in pfx_map.items():
                    if dp.name.startswith(pfx):
                        nest_pn = npn
                        break
                if not nest_pn:
                    nest_pn = dp.stem
                doc = ezdxf.readfile(str(dp))
                for e in doc.modelspace():
                    if e.dxftype() in ("TEXT", "MTEXT"):
                        txt = (e.dxf.text if e.dxftype() == "TEXT" else e.text).strip()
                        if txt:
                            tok = txt.split()[0]
                            if tok in cat.comp_by_pn or re.match(r"^[A-Z0-9]+-[A-Z0-9]+-\d+-\d+$", tok):
                                cat.part_to_nest[tok] = (nest_pn, dp.name)
        for pn, pair in (supplement_nest_map if supplement_nest_map is not None else DEFAULT_SUPPLEMENT_NEST_MAP).items():
            cat.part_to_nest.setdefault(pn, pair)
        # Scan controlled printed STL masters (support both printed/ and stl/ archive layouts)
        for sub in ("printed", "stl"):
            printed_dir = root / sub
            if printed_dir.is_dir():
                for sp in sorted(printed_dir.glob("*.stl")):
                    m = re.match(r"^([A-Z0-9]+-[A-Z0-9]+-\d+-\d+)_", sp.name)
                    if m:
                        cat.part_to_stl.setdefault(m.group(1), sp.name)
        return cat

    def step_path_for(self, fid: str) -> Path | None:
        root = self.tooling_dir.resolve()
        fx = self.fixtures_by_id.get(fid)
        if fx and isinstance(fx.get("files"), dict) and fx["files"].get("step"):
            p_rel = (self.tooling_dir / fx["files"]["step"]).resolve()
            if p_rel.is_relative_to(root) and p_rel.is_file():
                return p_rel
        # Reject fixture IDs containing path separators, '..', or any glob metacharacter
        if not re.fullmatch(r"[A-Za-z0-9_-]+", fid or ""):
            return None
        for sub in ("models", "step"):
            models_dir = self.tooling_dir / sub
            if models_dir.is_dir():
                matches = sorted(models_dir.glob(f"{fid}_*.step"))
                if matches:
                    return matches[0]
        return None

    def description_for(self, pn: str) -> str:
        c = self.comp_by_pn.get(pn)
        if c and c.get("name"):
            return str(c["name"]).strip()
        b = self.bom_by_pn.get(pn)
        if b and b.get("description"):
            return str(b["description"]).strip()
        return pn


def detect_nest_thickness_mismatches(
    raw_parts: Sequence[dict],
    catalog: ToolingCatalog,
    stock_thickness_mm: float,
    *,
    density_kg_m3: float = 750.0,
    ratio_threshold: float = 1.4,
) -> dict[str, float]:
    """Detect nested parts whose live solid thickness significantly exceeds ``stock_thickness_mm``.

    Uses live ``fixtures.json`` component mass and DXF 2D polygon net area to compute implied
    solid thickness ``t = mass / (density * area)`` (catching laminated 36 mm = 2x18 mm MDF
    bridges nested Qty 1 on an 18 mm sheet). Returns ``{part_number: nominal_thickness_mm}``.
    """
    if stock_thickness_mm <= 0:
        raise ValueError(f"stock_thickness_mm must be > 0, got {stock_thickness_mm!r}")
    if density_kg_m3 <= 0:
        raise ValueError(f"density_kg_m3 must be > 0, got {density_kg_m3!r}")
    if ratio_threshold <= 0:
        raise ValueError(f"ratio_threshold must be > 0, got {ratio_threshold!r}")
    from mfgr.drawing.nest import _poly_area

    mismatches: dict[str, float] = {}
    for p in raw_parts:
        pn = (p.get("part_number") or p.get("nest_id") or "").strip()
        comp = catalog.comp_by_pn.get(pn)
        if not comp:
            continue
        mass_kg = comp.get("mass_kg")
        if mass_kg is None or float(mass_kg) <= 0.0:
            continue
        area_mm2 = _poly_area(p["outer"]) - sum(_poly_area(h) for h in p.get("holes", []))
        if area_mm2 <= 100.0:
            continue
        area_m2 = area_mm2 * 1e-6
        implied_mm = (float(mass_kg) / (density_kg_m3 * area_m2)) * 1000.0
        if implied_mm >= stock_thickness_mm * ratio_threshold:
            # Snap cleanly to nearest multiple of stock_thickness_mm when within 12%
            mult = max(2, round(implied_mm / stock_thickness_mm))
            nom = mult * stock_thickness_mm if abs(implied_mm - mult * stock_thickness_mm) <= 0.15 * mult * stock_thickness_mm else round(implied_mm, 1)
            mismatches[pn] = float(nom)
    return mismatches


def audit_fixture_holds(
    fx: dict,
    solids: Sequence[M.Mesh],
    matched: Sequence[int | None],
    *,
    printer_bed_mm: float = 256.0,
) -> list[str]:
    """Detect undisclosed upstream CAD / manufacturability holds directly from live fixture data."""
    holds: list[str] = []
    comps = fx.get("components") or []
    fid = fx.get("id", "")

    # 1. FDM printer-bed envelope check
    over_bed: list[tuple[str, float]] = []
    for comp, mi in zip(comps, matched):
        kind_s = (comp.get("kind") or "").lower()
        if any(w in kind_s for w in ("print", "petg", "asa", "pa12")):
            if mi is not None:
                lo, hi = solids[mi].bounds
                max_d = float(np.max(hi - lo))
            elif comp.get("bbox_mm") and len(comp["bbox_mm"]) == 6:
                bb = comp["bbox_mm"]
                max_d = max(bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2])
            else:
                max_d = 0.0
            if max_d > printer_bed_mm + 0.5:
                over_bed.append((comp.get("pn", ""), max_d))
    if over_bed:
        pns = ", ".join(p for p, _ in over_bed)
        max_len = max(L for _, L in over_bed)
        holds.append(
            f"UPSTREAM MANUFACTURABILITY HOLD (BED ENVELOPE): FDM PRINTED COMPONENTS ({pns}) MEASURE "
            f"{max_len:.1f} mm LONG, EXCEEDING {printer_bed_mm:g} mm SHOP PRINTER BED WITH NO SPLIT "
            f"PLANES OR DOWEL JOINTS DEFINED — HOLD PRINT PENDING CAD SPLIT ECO."
        )

    # 2. STEP vs BOM dimension & unmodelled structural component check
    dim_re = re.compile(r"(\d{3,4})\s*x\s*(\d{3,4})", re.I)
    for comp, mi in zip(comps, matched):
        if mi is None:
            continue
        m_dim = dim_re.search(comp.get("name") or "")
        if not m_dim:
            continue
        bom_pair = sorted([float(m_dim.group(1)), float(m_dim.group(2))])
        lo, hi = solids[mi].bounds
        cad_dims = sorted([float(hi[0] - lo[0]), float(hi[1] - lo[1]), float(hi[2] - lo[2])])
        cad_pair = cad_dims[1:]  # two largest dimensions of planar plate
        if abs(bom_pair[0] - cad_pair[0]) > 20.0 or abs(bom_pair[1] - cad_pair[1]) > 20.0:
            holds.append(
                f"UPSTREAM CAD HOLD (CAD/BOM MISMATCH): {comp.get('pn')} STEP SOLID MEASURES "
                f"{cad_pair[1]:.0f} x {cad_pair[0]:.0f} mm, CONTRADICTING BOM/NEST DESCRIPTION "
                f"{bom_pair[1]:.0f} x {bom_pair[0]:.0f} mm — HOLD CUT PENDING CAD/NEST ECO."
            )

    unmodelled_struct = [
        c for c, mi in zip(comps, matched)
        if mi is None and (c.get("kind") or "").lower() in ("mdf", "ply", "print", "alu", "steel")
    ]
    if unmodelled_struct:
        pns = ", ".join(str(c.get("pn", "")) for c in unmodelled_struct)
        fx_m = float(fx.get("mass_kg") or 0.0)
        holds.append(
            f"UPSTREAM MASS & MODEL HOLD (UNMODELLED COMPONENT): STRUCTURAL LINE(S) {pns} ARE NOT MODELLED IN "
            f"STEP AND ARE EXCLUDED FROM THE {fx_m:.2f} kg (EST) PARTIAL MASS TOTAL — RECONCILE VIA ECO."
        )

    return holds


def build_tooling_nest_notes(
    present_pns: Sequence[str],
    thick_mismatches: dict[str, float],
    catalog: ToolingCatalog,
    *,
    stock_thickness_mm: float = 18.0,
    source_archive: str = "CONTROLLED TOOLING NEST PACKAGE",
    extra_notes: Sequence[str] = (),
) -> list[str]:
    """Build grammatically accurate, live-verified tooling nest hold & provenance notes.

    Derives singular/plural agreement for stock-thickness mismatches and appends caller-supplied
    notes plus archive/status provenance.
    """
    notes: list[str] = []
    if thick_mismatches:
        if stock_thickness_mm <= 0:
            raise ValueError(f"stock_thickness_mm must be > 0, got {stock_thickness_mm!r}")
        groups: dict[tuple[float, int], list[str]] = {}
        for pn in sorted(thick_mismatches):
            nom_thk = float(thick_mismatches[pn])
            mult = max(2, round(nom_thk / stock_thickness_mm))
            groups.setdefault((round(nom_thk, 1), mult), []).append(pn)
        for (nom_thk, mult), pns_sorted in groups.items():
            pns_s = ", ".join(pns_sorted)
            if len(pns_sorted) == 1:
                notes.append(
                    f"UPSTREAM NEST HOLD (THICKNESS PARITY): {pns_s} MEASURES {nom_thk:.1f} mm THICK "
                    f"({mult}x{stock_thickness_mm:g} mm LAMINATED MDF) IN LIVE STEP CAD BUT IS NESTED QTY 1 ON THIS "
                    f"{stock_thickness_mm:g} mm SHEET — CUT QTY {mult} & LAMINATE TO {nom_thk:.1f} mm "
                    f"(OR RE-NEST PER TOOLING ECO) PRIOR TO PRODUCTION."
                )
            else:
                notes.append(
                    f"UPSTREAM NEST HOLD (THICKNESS PARITY): {pns_s} MEASURE {nom_thk:.1f} mm THICK "
                    f"({mult}x{stock_thickness_mm:g} mm LAMINATED MDF) IN LIVE STEP CAD BUT ARE NESTED QTY 1 ON THIS "
                    f"{stock_thickness_mm:g} mm SHEET — CUT QTY {mult} EACH & LAMINATE TO {nom_thk:.1f} mm "
                    f"(OR RE-NEST PER TOOLING ECO) PRIOR TO PRODUCTION."
                )

    notes.extend(extra_notes)
    notes.append(
        f"SOURCE ARCHIVE: {source_archive}. "
        f"RELEASE STATUS: PRE-RELEASE CHECK PRINT PENDING HUMAN CHECKED & APPROVED SIGN-OFF."
    )
    return notes


# ---------------------------------------------------------------- Truthful finish & Parts List formatting


def tooling_finish_string(components: Sequence[dict]) -> str:
    """Return a truthful finish string matching only materials actually present in the fixture."""
    kinds = {(c.get("kind") or "").lower() for c in components}
    names_l = " ".join((c.get("name") or "").lower() for c in components)
    has_mdf = any("mdf" in k for k in kinds)
    has_ply = any("ply" in k for k in kinds)
    has_print = any(w in k for k in kinds for w in ("petg", "print", "asa", "pa12"))
    has_metal = any(w in k for k in kinds for w in ("bought", "alu", "steel", "metal")) or "bush" in names_l
    has_bushings = "bush" in names_l

    parts: list[str] = []
    if has_mdf:
        parts.append("SEAL 18 mm MDF EDGES")
    if has_ply:
        parts.append("SEAL 18 mm BIRCH PLY")
    if has_print and has_bushings:
        parts.append("FDM DEBURR / PRESS-FIT STEEL BUSHINGS")
    elif has_print:
        parts.append("FDM AS-PRINTED, DEBURR CLEAN")
    if has_metal and not has_bushings:
        parts.append("DEBURR METAL HARDWARE")
    return " / ".join(parts) if parts else "DEBURR & PROTECT PER SPEC"


def _scrub(s: str) -> str:
    """Basic client-hygiene sanitizer for tooling descriptions."""
    out = s or ""
    out = re.sub(r"\bengineering\b", "design", out, flags=re.I)
    return out


def format_tooling_parts_list(
    fx: dict,
    matched: Sequence[int | None],
    catalog: ToolingCatalog,
    *,
    ballooned_finds: set[int] | None = None,
    hold_notes_by_pn: dict[str, str] | None = None,
) -> tuple[list[PartsListRow], bool]:
    """Build complete ASME Y14.34 PartsListRow entries with numeric masses, full material specs,
    procurable bought MPNs, and exact CAM nest / print STL references.

    Returns ``(rows, has_non_solid_kit_ref)``.
    """
    comps = fx.get("components") or []
    hmap = hold_notes_by_pn or {}
    rows: list[PartsListRow] = []
    has_kit_ref = False

    for ci, (comp, mi) in enumerate(zip(comps, matched), start=1):
        cpn = (comp.get("pn") or f"{fx['id']}-{ci:02d}").strip()
        cname = _scrub(comp.get("name") or f"Component {ci}")
        cqty = float(comp.get("qty", 1))
        kind_s = (comp.get("kind") or "mdf").lower()
        bom_row = catalog.bom_by_pn.get(cpn, {})
        has_solid = mi is not None
        if ballooned_finds is not None:
            is_bal = ci in ballooned_finds
        else:
            is_bal = has_solid

        # Numeric component mass from live fixtures.json (NEVER bare "EST")
        m_val = _parse_mass_kg(comp.get("mass_kg"))
        if m_val is not None:
            mass_txt = f"{m_val:.3f} EST"
        elif comp.get("mass_kg") is not None:
            mass_txt = "SEE WEIGHT NOTE (EST)"
        elif not has_solid and kind_s in ("mdf", "ply", "print"):
            mass_txt = "EXCL. (HOLD)"
        else:
            mass_txt = "REF (KIT)"

        # Rich material / spec / CAM master reference
        name_l = cname.lower()
        nest_info = catalog.part_to_nest.get(cpn)
        stl_name = catalog.part_to_stl.get(cpn)
        src_note = (bom_row.get("source") or "").strip()

        if kind_s == "mdf":
            lam_tag = ""
            bb = comp.get("bbox_mm")
            if bb and len(bb) == 6:
                min_d = min(abs(bb[3] - bb[0]), abs(bb[4] - bb[1]), abs(bb[5] - bb[2]))
                if min_d > 25.0:
                    n_pl = math.ceil(min_d / 18.0)
                    lam_tag = f" (LAMINATE {n_pl}x18 MM & MILL TO {min_d:.1f} MM)"
            if nest_info:
                mat_spec = f"18 mm MDF; CAM NEST {nest_info[0]}{lam_tag}"
            else:
                mat_spec = f"18 mm MDF (CNC ROUTED PER STEP){lam_tag}"
        elif kind_s == "ply":
            if nest_info:
                mat_spec = f"18 mm Birch Plywood; CAM NEST {nest_info[0]}"
            else:
                mat_spec = "18 mm Birch Plywood (CNC ROUTED PER STEP)"
        elif any(w in kind_s for w in ("print", "petg", "asa", "pa12")):
            print_spec = "PETG FDM (4 walls, >=40% infill, 0.2 mm layer)"
            if stl_name:
                mat_spec = f"{print_spec}; PRINT MASTER: {stl_name}"
            else:
                mat_spec = f"{print_spec}; PRINT PER STEP"
        elif kind_s == "bought":
            if "toggle clamp" in name_l:
                # Read directly from tooling_BOM.csv source if available, stripping any trailing unit price
                mpn = re.sub(r"\s+(?:[A-Z]{0,3}\$|USD|EUR|GBP|AUD)\s*\d[\d.,]*\s*$", "", src_note).strip() if src_note else ""
                if not mpn:
                    mpn = "Medium horizontal toggle clamp (COTS)"
                mat_spec = f"Bought COTS: {mpn}"
            elif "drill bush" in name_l:
                if "6.6" in name_l:
                    mat_spec = "Hardened Steel DIN 179-A Ø6.6 ID x Ø10.0 OD x 8 mm (60-64 HRC; epoxy/press fit)"
                elif "6.3" in name_l:
                    mat_spec = "Hardened Steel DIN 179-A Ø6.30 F7 ID x Ø10.0 OD x 10 mm (60-64 HRC; epoxy/press fit)"
                else:
                    mat_spec = "Hardened Steel DIN 179-A Ø6.0 ID x Ø10.0 OD x 10 mm (60-64 HRC; epoxy/press fit)"
            elif "drill 6.3" in name_l or ("long series" in name_l and "6.3" in name_l):
                mat_spec = "HSS Long-Series Twist Drill DIN 1869 Ø6.3 x 350 mm OAL"
            elif "drill 6.0" in name_l or "long series" in name_l:
                mat_spec = "HSS Long-Series Twist Drill DIN 1869 Ø6.0 x 350 mm OAL"
            elif "5052" in name_l or ("shell" in name_l and "1.0" in name_l):
                mat_spec = "Aluminium 5052-H32 Sheet 1.0 mm (rolled & matched split shells)"
            elif "4040" in name_l or "extrusion" in name_l:
                mat_spec = "Aluminium 6063-T5 4040 T-Slot Extrusion (cut to length per Notes)"
            elif "aluminium" in name_l or "aluminum" in name_l or "6061" in name_l or "6063" in name_l:
                mat_spec = "Aluminium 6061-T6 / 6063-T5 Structural Section (cut to length per Notes)"
            elif "screw jack" in name_l or "tail prop" in name_l:
                mat_spec = "Steel M12 Threaded Screw Jack / Adjustable Tail Prop (see Notes)"
            elif "levelling foot" in name_l:
                mat_spec = "Steel Swivel Levelling Foot M10x50 stem, Ø50 mm base, >=100 kg/ea"
            elif "castor" in name_l:
                mat_spec = "Swivel-Lock Plate Castor Ø75 mm wheel, 90 mm H, >=50 kg/ea, 4x M6 bolts"
            elif "ratchet strap" in name_l:
                if "eva" in name_l:
                    mat_spec = "25 mm Webbing Ratchet Straps + 5 mm Closed-Cell EVA Foam (contact adhesive)"
                else:
                    mat_spec = "25 mm Webbing Ratchet Straps (2x, >=250 kg lashing capacity)"
            elif "inclinometer" in name_l or "chord block" in name_l:
                mat_spec = "COTS Digital Inclinometer (0.1 deg) + FDM PETG Printed Chord Blocks"
            elif "fastener kit" in name_l:
                mat_spec = "M8 T-Nuts, Corner Gussets, Ø8.0 H7 Dowels, M10 Bolts / Wood Screws (COTS Steel)"
            else:
                mat_spec = f"Bought COTS ({bom_row.get('material', 'steel').upper()})"
        else:
            mat_spec = f"{kind_s.upper()} (PER SPEC)"

        if cpn in hmap:
            mat_spec = f"{mat_spec} [{hmap[cpn]}]"

        if not has_solid:
            mat_spec = f"{mat_spec} [KIT/HW REF]"
            has_kit_ref = True

        rows.append(
            PartsListRow(
                find=ci,
                qty=int(cqty) if abs(cqty - round(cqty)) < 1e-6 else cqty,
                unit="EA",
                part_number=cpn,
                description=cname,
                mass_text=mass_txt,
                material_spec=_scrub(mat_spec),
                ballooned=is_bal,
                row_tint=(0.99, 0.96, 0.92) if cpn in hmap else None,
            )
        )
    return rows, has_kit_ref


# ---------------------------------------------------------------- Complete Tooling Spec Builder


def _component_color(kind: str, name: str) -> tuple[float, float, float]:
    k = (kind or "").lower()
    if "mdf" in k:
        return COL_MDF
    if "ply" in k:
        return COL_PLY
    if any(w in k for w in ("print", "petg", "asa", "pa12")):
        return COL_PRINT
    if "bought" in k or "bush" in (name or "").lower():
        return COL_METAL
    return COL_MDF


class FixtureNotFoundError(KeyError):
    """Raised when a requested fixture id is absent from a ToolingCatalog."""

    def __init__(self, fid: str) -> None:
        super().__init__(f"Unknown fixture id: {fid!r}")
        self.fid = fid


def _parse_mass_kg(raw: object) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, str) and not raw.strip():
        return None
    try:
        val = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def build_tooling_installation_spec(
    fid: str,
    catalog: ToolingCatalog,
    *,
    owner: str = "",
    project: str = "",
    date: str = "",
    revision: str = "A",
    release_status: str = "CHECK PRINT",
    rotate_base_horizontal: bool = False,
    subdivide_edges: bool = False,
    extra_notes: Sequence[str] = (),
    extra_holds: Sequence[str] = (),
    hold_notes_by_pn: dict[str, str] | None = None,
) -> InstallationSpec:
    """Build a complete, ASME Y14.24/Y14.34 compliant InstallationSpec for a tooling fixture.

    Provides exact un-decimated OCCT STEP geometry & bounds, optional planar edge subdivision
    and display rotation, automatic overall envelope dimensions, truthful finish & Parts List
    material/CAM master references, and live upstream hold auditing.
    """
    fx = catalog.fixtures_by_id.get(fid)
    if fx is None:
        raise FixtureNotFoundError(fid)
    fname = _scrub(str(fx.get("name") or fid))
    stp = catalog.step_path_for(fid)
    solids, raw_env = load_tooling_step_solids(stp) if stp else ([], (0.0, 0.0, 0.0))
    comps = fx.get("components") or []
    matched = match_solids_to_components(solids, comps)
    holds = list(audit_fixture_holds(fx, solids, matched)) + list(extra_holds)

    orient_note: str | None = None
    pt_map = None
    if rotate_base_horizontal and solids:
        solids, pt_map = rotate_meshes_base_horizontal(solids)
        orient_note = (
            "DISPLAY ORIENTATION: STEP RE-ORIENTED 90 DEG TO REST BASE HORIZONTAL AT Z = 0."
        )

    if subdivide_edges and solids:
        solids = [subdivide_mesh_edges(s, max_edge_mm=45.0, max_faces=3600) for s in solids]

    comp_bodies: dict[int, ComponentBody] = {}
    used_solids: set[int] = set()
    for ci, (comp, mi) in enumerate(zip(comps, matched), start=1):
        if mi is not None:
            used_solids.add(mi)
            cpn = comp.get("pn") or f"{fid}-{ci:02d}"
            col = _component_color(comp.get("kind", ""), comp.get("name", ""))
            comp_bodies[ci] = ComponentBody(solids[mi], f"c{ci}_{cpn}", find=ci, rgb=col)

    bg_bodies = [
        ComponentBody(solids[j], f"bg{j}", find=None, rgb=COL_REF, is_reference=True)
        for j in range(len(solids))
        if j not in used_solids
    ]

    env_x, env_y, env_z = raw_env
    overall_bodies = list(comp_bodies.values()) + bg_bodies
    overall_iso_finds: list[int] | None = sorted(comp_bodies.keys()) if comp_bodies else None
    ballooned_finds = set(comp_bodies.keys())

    side_datums: list[ViewDatum] = []
    top_datums: list[ViewDatum] = []
    side_dims: list[ViewDim] = []
    top_dims: list[ViewDim] = []
    front_dims: list[ViewDim] = []

    iso_view_title = "ISOMETRIC VIEW (NTS)"
    hmap = dict(hold_notes_by_pn or {})

    env_pts = [b.mesh.v for b in overall_bodies if len(b.mesh.v)]
    if env_pts:
        pts = np.vstack(env_pts)
        lo, hi = pts.min(axis=0), pts.max(axis=0)
        dx, dy, dz = float(hi[0] - lo[0]), float(hi[1] - lo[1]), float(hi[2] - lo[2])
        # Recompute the envelope from the bodies actually drawn so post-rotation
        # geometry is never reported with stale pre-rotation STEP bounds.
        env_x, env_y, env_z = dx, dy, dz
        xm, ym, zm = 0.5 * (lo[0] + hi[0]), 0.5 * (lo[1] + hi[1]), 0.5 * (lo[2] + hi[2])
        side_dims.append(
            ViewDim("h", (float(lo[0]), ym, float(lo[2])), (float(hi[0]), ym, float(lo[2])),
                    offset_mm=-10.0, label=f"{dx:.1f}")
        )
        side_dims.append(
            ViewDim("v", (float(lo[0]), ym, float(lo[2])), (float(lo[0]), ym, float(hi[2])),
                    offset_mm=-11.0, label=f"{dz:.1f}")
        )
        top_dims.append(
            ViewDim("v", (float(hi[0]), float(lo[1]), zm), (float(hi[0]), float(hi[1]), zm),
                    offset_mm=10.0, label=f"{dy:.1f}")
        )
        front_dims.append(
            ViewDim("h", (xm, float(lo[1]), float(lo[2])), (xm, float(hi[1]), float(lo[2])),
                    offset_mm=-10.0, label=f"{dy:.1f}")
        )
    if pt_map is not None:
        side_datums = [
            ViewDatum(dm.label, dm.axis, pt_map((dm.coord_mm, 0.0, dm.coord_mm))[0 if dm.axis == "u" else 2],
                      label_side=dm.label_side, extend_mm=dm.extend_mm, label_offset_mm=dm.label_offset_mm)
            for dm in side_datums
        ]
        top_datums = [
            ViewDatum(dm.label, dm.axis, pt_map((dm.coord_mm, dm.coord_mm, 0.0))[0 if dm.axis == "u" else 1],
                      label_side=dm.label_side, extend_mm=dm.extend_mm, label_offset_mm=dm.label_offset_mm)
            for dm in top_datums
        ]

    sc, sc_lbl = choose_ortho_scale(overall_bodies)
    pl_rows, has_kit_ref = format_tooling_parts_list(
        fx, matched, catalog, ballooned_finds=ballooned_finds, hold_notes_by_pn=hmap
    )

    fx_mass = _parse_mass_kg(fx.get("mass_kg"))
    mass_tb = f"{fx_mass:.2f} kg (EST)" if (fx_mass is not None and fx_mass > 0) else "SEE WEIGHT NOTE (EST)"
    comp_masses = [m for c in comps if (m := _parse_mass_kg(c.get("mass_kg"))) is not None]
    comp_sum = sum(comp_masses)
    if fx_mass is not None and fx_mass > 0:
        pl_sum_line = f"TOTAL LINES: {len(pl_rows)} | FIXTURE MASS: {fx_mass:.2f} kg (COMPONENT SUM: {comp_sum:.3f} kg, EST)"
    else:
        pl_sum_line = f"TOTAL LINES: {len(pl_rows)} | FIXTURE MASS: SEE WEIGHT NOTE (COMPONENT SUM: {comp_sum:.3f} kg, EST)"

    env_ok = bool(env_pts) and stp is not None
    if env_ok:
        _env_src = "EXACT STEP BOUNDS" if not rotate_base_horizontal else "POST-ORIENTATION STEP BOUNDS"
        _ref_tag = "INCL. REF BODIES, " if bg_bodies else ""
        env_txt = (
            f"OVERALL CAD ENVELOPE {env_x:.1f} x {env_y:.1f} x {env_z:.1f} mm "
            f"({_ref_tag}{_env_src}, REF)"
        )
    else:
        env_txt = "OVERALL CAD ENVELOPE NOT VERIFIED (NO STEP MODEL LOADED)"
    notes: list[str] = [
        f"PRODUCTION TOOLING ASSEMBLY ({fid} REV {revision}): {env_txt}. GENERAL TOLERANCES PER TITLE BLOCK UNLESS NOTED.",
    ]
    if orient_note:
        notes.append(orient_note)
    notes.extend(holds)
    notes.extend(extra_notes)
    src_tail = " NON-SOLID HARDWARE/KIT LINES MARKED [KIT/HW REF] IN PARTS LIST." if has_kit_ref else ""
    _rs = (release_status or "").strip().upper()
    if _rs in ("RELEASED", "APPROVED", "RELEASE"):
        _who = owner.strip() if owner else "NAMED ENGINEER"
        _when = f" ON {date.strip()}" if date.strip() else ""
        rel_tail = f"RELEASE STATUS: {release_status} — APPROVED BY {_who}{_when}."
    else:
        rel_tail = f"RELEASE STATUS: {release_status} PENDING HUMAN CHECKED & APPROVED SIGN-OFF."
    notes.append(
        f"CONTROLLED SOURCES: fixtures.json & {stp.name if stp else 'NO STEP'}.{src_tail} {rel_tail}"
    )

    spec_kwargs: dict = dict(
        part_number=fid,
        revision=revision,
        description=fname.upper(),
        owner=owner,
        project=project,
        date=date,
        mass_tb=mass_tb,
        mass_is_estimate=True,
        material_tb="SEE PARTS LIST",
        finish_tb=tooling_finish_string(comps),
        variant="Production Tooling",
        drawing_type="TOOLING ASSEMBLY",
        drawn_by=f"{owner} {date}".strip(),
        release_status=release_status,
        revisions=[
            {
                "rev": revision,
                "zone": "ALL",
                "description": f"Rev {revision} production tooling check print",
                "date": date,
                "appr": "",
            }
        ],
        sheet_size="A2",
        ortho_scale=sc,
        scale_text=sc_lbl,
        ortho_max_faces_per_body=None,
        overall_iso_max_faces_per_body=None,
        overall_bodies=overall_bodies,
        side_datums=side_datums,
        side_dims=side_dims,
        top_datums=top_datums,
        top_dims=top_dims,
        front_dims=front_dims,
        overall_iso_finds=overall_iso_finds,
        parts_list=pl_rows,
        parts_list_summary=[pl_sum_line],
        notes=notes,
    )
    if hasattr(InstallationSpec, "__dataclass_fields__") and "iso_view_title" in InstallationSpec.__dataclass_fields__:
        spec_kwargs["iso_view_title"] = iso_view_title

    return InstallationSpec(**spec_kwargs)
