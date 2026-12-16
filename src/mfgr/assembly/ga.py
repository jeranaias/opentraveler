"""Multi-view dimensioned General Arrangement (GA) drawings for assemblies.

Renders a third-angle 3-view orthographic projection (Front/Side elevation, Top plan directly
above Front, End/Right view horizontally aligned with Front) plus an isometric pictorial,
overall envelope dimensions (L, W, H), datum lines, CG/reference symbols from ``draft.rollup``,
and a structured Principal Data table directly above the title block.

Uses ``mfgr.drawing.scale.choose_sheet_and_scale`` to pick the ISO sheet size and ISO 5455
standard scale obeying the largest-view >= 40% sheet-width rule.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import math
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Sequence

import numpy as np

from mfgr.drawing import titleblock as tb
from mfgr.drawing.export import write_dxf, write_pdf, write_svg
from mfgr.drawing.scale import ISO_SHEETS, ScaleChoice, choose_sheet_and_scale, scale_label
from mfgr.drawing.sheet import (
    BORDER,
    CENTER,
    DIMS,
    VISIBLE,
    Circle,
    Line,
    Poly,
    Sheet,
    Text,
    arrowhead,
    text_width,
)
from mfgr.model import ShopConfig

from . import render as R
from . import scene as scene_mod
from .mesh import Mesh, decimate
from .model import AssemblyDraft

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class DatumLine:
    """One named datum reference plane drawn as a centreline across applicable views."""

    name: str  # e.g. "STA 0", "WL 0", "GROUND LINE", "CL"
    axis: Literal["x", "y", "z"]
    coord_mm: float


@dataclass(frozen=True)
class ReferencePoint:
    """A point symbol plotted on the orthographic views (e.g. CG, NP, lift point)."""

    label: str
    coords_mm: tuple[float, float, float]
    symbol: Literal["cg", "target"] = "target"


@dataclass(frozen=True)
class GaCallout:
    """An optional point-to-label leader callout on a specific orthographic view."""

    view: Literal["front", "top", "right"]
    point_mm: tuple[float, float, float]
    text: str


@dataclass
class OrthoProjection:
    name: str
    view_dir: np.ndarray
    right: np.ndarray
    up: np.ndarray
    edges: list[tuple[tuple[float, float], tuple[float, float]]]
    bbox: tuple[float, float, float, float]  # (u_min, v_min, u_max, v_max) in model mm
    faces_in: int = 0
    faces_used: int = 0

    def project_pt(self, p: Sequence[float]) -> tuple[float, float]:
        a = np.asarray(p, dtype=float)
        return (float(a @ self.right), float(a @ self.up))

    @property
    def size(self) -> tuple[float, float]:
        return (self.bbox[2] - self.bbox[0], self.bbox[3] - self.bbox[1])


@dataclass
class GaSheetOut:
    assembly: str
    sheet: Sheet
    choice: ScaleChoice
    envelope_mm: tuple[float, float, float]  # (L, W, H)
    principal_data: list[tuple[str, str]]
    summary: dict


def _product_bodies(d: AssemblyDraft, meshes: dict[str, Mesh],
                    include_fixtures: bool = False) -> list[R.Body]:
    """Every placed solid body of the product in product coordinates (mm)."""
    insts = scene_mod.instances(d.mbom)
    out: list[R.Body] = []
    for inst in insts:
        it = d.mbom.items.get(inst.item)
        if it is None:
            continue
        if it.kind == "fixture" and not include_fixtures:
            continue
        m = meshes.get(inst.item)
        if m is None or len(m.f) == 0:
            continue
        M = np.asarray(inst.matrix, dtype=float).reshape(4, 4)
        out.append(R.Body(
            m.transformed(M.reshape(-1).tolist()),
            R.Style(rgb=(0.95, 0.96, 0.97), edge=(0.07, 0.07, 0.07), edge_w=0.25, shade=True),
            key=inst.id,
        ))
    return out


#: Orthographic camera frames (view_dir toward viewer, screen right, screen up) for third-angle GA:
#:   front: X right (L), Z up (H), viewer at -Y looking +Y — Port Side Elevation (nose left, tail right)
#:   top:   X right (L), Y up (W), viewer at +Z looking -Z — Top Plan View directly above Side (shares X)
#:   right: Y right (W), Z up (H), viewer at +X looking -X — Rear/Aft End View (Looking Forward) right of Side (shares Z)
#:   left: -Y right (W), Z up (H), viewer at -X looking +X — Front End View (Looking Aft) left of Side (shares Z)
ORTHO_FRAMES: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {
    "front": (np.array([0.0, -1.0, 0.0]), np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0])),
    "top":   (np.array([0.0, 0.0, 1.0]),  np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0])),
    "right": (np.array([1.0, 0.0, 0.0]),  np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0])),
    "left":  (np.array([-1.0, 0.0, 0.0]), np.array([0.0, -1.0, 0.0]), np.array([0.0, 0.0, 1.0])),
}


def project_ortho_view(
    bodies: list[R.Body],
    name: str,
    *,
    max_faces_per_body: int | None = None,
    resolution: int = 1200,
) -> OrthoProjection:
    """Project assembly bodies orthographically with exact z-buffer hidden-edge removal.

    Defaults to ``max_faces_per_body=None`` (zero destructive vertex-clustering decimation) so
    slender tubes, shock bodies, circular rims, and alternate-state overlays retain 100% of CAD faces.
    """
    view_dir, right, up = ORTHO_FRAMES[name]
    faces_in = sum(len(b.mesh.f) for b in bodies)
    meshes = [
        (b, b.mesh if (max_faces_per_body is None or max_faces_per_body <= 0) else decimate(b.mesh, max_faces_per_body))
        for b in bodies
    ]
    meshes = [
        (b, m)
        for b, m in meshes
        if len(m.f) > 0 and len(m.v) > 0 and int(m.f.min()) >= 0 and int(m.f.max()) < len(m.v)
    ]
    faces_used = sum(len(m.f) for _, m in meshes)
    if not meshes:
        return OrthoProjection(name, view_dir, right, up, [], (0.0, 0.0, 1.0, 1.0), faces_in=faces_in, faces_used=0)

    def proj(p: np.ndarray) -> np.ndarray:
        return np.stack([p @ right, p @ up], axis=-1)

    all_t2: list[np.ndarray] = []
    all_dz: list[np.ndarray] = []
    seg_a_parts: list[np.ndarray] = []
    seg_c_parts: list[np.ndarray] = []

    all_v = np.vstack([m.v for _, m in meshes])
    pv_all = proj(all_v)
    bbox = (float(pv_all[:, 0].min()), float(pv_all[:, 1].min()),
            float(pv_all[:, 0].max()), float(pv_all[:, 1].max()))

    for b, m in meshes:
        tri = m.v[m.f]
        n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        ln = np.linalg.norm(n, axis=1, keepdims=True)
        n = n / np.where(ln == 0, 1.0, ln)
        facing = n @ view_dir
        p2 = proj(tri)
        dz = tri @ view_dir
        area = np.abs(
            (p2[:, 1, 0] - p2[:, 0, 0]) * (p2[:, 2, 1] - p2[:, 0, 1])
            - (p2[:, 2, 0] - p2[:, 0, 0]) * (p2[:, 1, 1] - p2[:, 0, 1])
        )
        valid = area > 1e-9
        if valid.any():
            all_t2.append(p2[valid])
            all_dz.append(dz[valid])

        # Vectorized feature (sharp creases + boundaries) & silhouette edge classification
        nf = len(m.f)
        nv = len(m.v)
        e_pairs = np.vstack([m.f[:, [0, 1]], m.f[:, [1, 2]], m.f[:, [2, 0]]])
        e_sorted = np.sort(e_pairs, axis=1)
        e_faces = np.tile(np.arange(nf, dtype=np.int64), 3)
        order = np.lexsort((e_sorted[:, 1], e_sorted[:, 0]))
        es = e_sorted[order]
        ef = e_faces[order]
        is_new = np.empty(len(es), dtype=bool)
        is_new[0] = True
        is_new[1:] = (es[1:, 0] != es[:-1, 0]) | (es[1:, 1] != es[:-1, 1])
        starts = np.flatnonzero(is_new)
        ends = np.empty_like(starts)
        ends[:-1] = starts[1:]
        ends[-1] = len(es)
        counts = ends - starts
        front_edge = np.maximum.reduceat(facing[ef], starts) >= -1e-6
        sil_edge = np.zeros(len(starts), dtype=bool)
        two_mask = counts == 2
        if two_mask.any():
            s2 = starts[two_mask]
            sil_edge[two_mask] = (facing[ef[s2]] >= 0) != (facing[ef[s2 + 1]] >= 0)

        fdeg = b.style.feature_deg if b.style.feature_deg is not None else R.FEATURE_DEG
        feat_edges = R.feature_edges(m, feature_deg=fdeg)
        if feat_edges:
            feat_keys = np.fromiter(
                (min(u, v) * nv + max(u, v) for _, u, v in feat_edges),
                dtype=np.int64,
                count=len(feat_edges),
            )
            uniq_keys = es[starts, 0].astype(np.int64) * nv + es[starts, 1].astype(np.int64)
            is_feat = np.isin(uniq_keys, feat_keys)
        else:
            is_feat = np.zeros(len(starts), dtype=bool)

        keep_e = (is_feat & front_edge) | sil_edge
        if keep_e.any():
            kept = es[starts[keep_e]]
            seg_a_parts.append(m.v[kept[:, 0]])
            seg_c_parts.append(m.v[kept[:, 1]])

    if not all_t2:
        return OrthoProjection(name, view_dir, right, up, [], bbox, faces_in=faces_in, faces_used=faces_used)

    t2 = np.concatenate(all_t2)
    d3 = np.concatenate(all_dz)
    lo = np.array([bbox[0], bbox[1]])
    hi = np.array([bbox[2], bbox[3]])
    span = float(max(hi - lo)) or 1.0
    px = span / resolution
    lo_buf = lo - 2.0 * px
    shape = (int((hi[1] - lo_buf[1]) / px) + 5, int((hi[0] - lo_buf[0]) / px) + 5)
    buf, _ = R._zbuffer(t2, d3, lo_buf, px, shape)
    dspan = float(d3.max() - d3.min()) if len(d3) else 1.0
    eps = max(3.0 * px, 0.005 * dspan)

    out_edges: list[tuple[tuple[float, float], tuple[float, float]]] = []
    if seg_a_parts:
        seg_a = np.vstack(seg_a_parts)
        seg_c = np.vstack(seg_c_parts)
        pa_all = proj(seg_a)
        pc_all = proj(seg_c)
        L_all = np.linalg.norm(pc_all - pa_all, axis=1)
        valid_seg = L_all >= 1e-4
        if valid_seg.any():
            pa_v = pa_all[valid_seg]
            pc_v = pc_all[valid_seg]
            da_v = seg_a[valid_seg] @ view_dir
            dc_v = seg_c[valid_seg] @ view_dir
            nsamp_v = np.clip((L_all[valid_seg] / px).astype(np.int64) + 1, 2, 400)
            offsets = np.empty(len(nsamp_v) + 1, dtype=np.int64)
            offsets[0] = 0
            np.cumsum(nsamp_v, out=offsets[1:])
            total_pts = int(offsets[-1])
            seg_idx = np.repeat(np.arange(len(nsamp_v), dtype=np.int64), nsamp_v)
            local_i = np.arange(total_pts, dtype=np.float64) - np.repeat(offsets[:-1], nsamp_v)
            denom = np.repeat(nsamp_v - 1, nsamp_v).astype(np.float64)
            ts = local_i / denom
            q2_all = pa_v[seg_idx] + (pc_v[seg_idx] - pa_v[seg_idx]) * ts[:, None]
            qd_all = da_v[seg_idx] + (dc_v[seg_idx] - da_v[seg_idx]) * ts
            ix_all = np.clip(((q2_all[:, 0] - lo_buf[0]) / px).astype(int), 0, shape[1] - 1)
            iy_all = np.clip(((q2_all[:, 1] - lo_buf[1]) / px).astype(int), 0, shape[0] - 1)
            near_all = buf[iy_all, ix_all].copy()
            for ddx, ddy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nx = np.clip(ix_all + ddx, 0, shape[1] - 1)
                ny = np.clip(iy_all + ddy, 0, shape[0] - 1)
                near_all = np.minimum(near_all, buf[ny, nx])
            vis_all = qd_all >= near_all - eps

            seen_edges: set[tuple[int, int, int, int]] = set()
            for si in range(len(nsamp_v)):
                s0, s1 = int(offsets[si]), int(offsets[si + 1])
                vis = vis_all[s0:s1]
                if not vis.any():
                    continue
                q2 = q2_all[s0:s1]
                nsamp = int(nsamp_v[si])
                k = 0
                while k < nsamp:
                    if not vis[k]:
                        k += 1
                        continue
                    j = k
                    while j + 1 < nsamp and vis[j + 1]:
                        j += 1
                    if j > k:
                        p0 = (float(q2[k][0]), float(q2[k][1]))
                        p1 = (float(q2[j][0]), float(q2[j][1]))
                        if math.hypot(p1[0] - p0[0], p1[1] - p0[1]) > 0.25:
                            key = (round(p0[0] * 4), round(p0[1] * 4), round(p1[0] * 4), round(p1[1] * 4))
                            rkey = (key[2], key[3], key[0], key[1])
                            if key not in seen_edges and rkey not in seen_edges:
                                seen_edges.add(key)
                                out_edges.append((p0, p1))
                    k = j + 1
    return OrthoProjection(name, view_dir, right, up, out_edges, bbox, faces_in=faces_in, faces_used=faces_used)


# ---------------------------------------------------------------- Drawing helpers


def _fit_text(s: str, size: float, maxw: float, bold: bool = False) -> tuple[str, float]:
    while size > 1.7 and text_width(s, size, bold) > maxw:
        size = round(size - 0.1, 2)
    return s, size


def _draw_dim_h(sh: Sheet, x1: float, x2: float, y_ref: float, y_dim: float, label: str, owner: str) -> None:
    lo, hi = sorted((x1, x2))
    sgn = 1.0 if y_dim >= y_ref else -1.0
    sh.add(Line(lo, y_ref + sgn * 1.5, lo, y_dim + sgn * 2.0, layer=DIMS, style="thin", owner=owner))
    sh.add(Line(hi, y_ref + sgn * 1.5, hi, y_dim + sgn * 2.0, layer=DIMS, style="thin", owner=owner))
    xm = (lo + hi) / 2.0
    tw = text_width(label, 3.5)
    if hi - lo >= tw + 10.0:
        sh.add(Line(lo, y_dim, xm - tw / 2.0 - 1.5, y_dim, layer=DIMS, style="thin", owner=owner))
        sh.add(Line(xm + tw / 2.0 + 1.5, y_dim, hi, y_dim, layer=DIMS, style="thin", owner=owner))
        sh.add(arrowhead((lo, y_dim), (-1.0, 0.0), owner))
        sh.add(arrowhead((hi, y_dim), (1.0, 0.0), owner))
        sh.add(Text(xm, y_dim, label, 3.5, layer=DIMS, anchor="middle", owner=owner, kind="dim"))
    else:
        sh.add(Line(lo, y_dim, hi, y_dim, layer=DIMS, style="thin", owner=owner))
        sh.add(arrowhead((lo, y_dim), (1.0, 0.0), owner))
        sh.add(arrowhead((hi, y_dim), (-1.0, 0.0), owner))
        sh.add(Text(xm, y_dim + sgn * 3.5, label, 3.5, layer=DIMS, anchor="middle", owner=owner, kind="dim"))


def _draw_dim_v(sh: Sheet, x_ref: float, y1: float, y2: float, x_dim: float, label: str, owner: str) -> None:
    lo, hi = sorted((y1, y2))
    sgn = 1.0 if x_dim >= x_ref else -1.0
    sh.add(Line(x_ref + sgn * 1.5, lo, x_dim + sgn * 2.0, lo, layer=DIMS, style="thin", owner=owner))
    sh.add(Line(x_ref + sgn * 1.5, hi, x_dim + sgn * 2.0, hi, layer=DIMS, style="thin", owner=owner))
    ym = (lo + hi) / 2.0
    if hi - lo >= 12.0:
        sh.add(Line(x_dim, lo, x_dim, ym - 2.8, layer=DIMS, style="thin", owner=owner))
        sh.add(Line(x_dim, ym + 2.8, x_dim, hi, layer=DIMS, style="thin", owner=owner))
        sh.add(arrowhead((x_dim, lo), (0.0, -1.0), owner))
        sh.add(arrowhead((x_dim, hi), (0.0, 1.0), owner))
        sh.add(Text(x_dim, ym, label, 3.5, layer=DIMS, anchor="middle", owner=owner, kind="dim"))
    else:
        sh.add(Line(x_dim, lo, x_dim, hi, layer=DIMS, style="thin", owner=owner))
        sh.add(arrowhead((x_dim, lo), (0.0, 1.0), owner))
        sh.add(arrowhead((x_dim, hi), (0.0, -1.0), owner))
        sh.add(Text(x_dim, hi + 5.0, label, 3.5, layer=DIMS, anchor="middle", owner=owner, kind="dim"))


def _draw_cg_symbol(sh: Sheet, cx: float, cy: float, r: float = 3.0, owner: str = "cg") -> None:
    """Standard ISO/ASME Centre-of-Gravity quartered black-and-white circle symbol."""
    sh.add(Circle(cx, cy, r, layer=DIMS, style="medium", owner=owner))
    # Two opposing filled quadrants (Q1: 0..90 deg, Q3: 180..270 deg)
    for a0 in (0.0, math.pi):
        pts = [(cx, cy)] + [
            (cx + r * math.cos(a0 + (math.pi / 2.0) * k / 8), cy + r * math.sin(a0 + (math.pi / 2.0) * k / 8))
            for k in range(9)
        ]
        sh.add(Poly(pts, layer=DIMS, style="thin", closed=True, fill=True, owner=owner))
    sh.add(Line(cx - r - 2.0, cy, cx + r + 2.0, cy, layer=CENTER, style="thin", owner=owner))
    sh.add(Line(cx, cy - r - 2.0, cx, cy + r + 2.0, layer=CENTER, style="thin", owner=owner))


def _draw_target_symbol(sh: Sheet, cx: float, cy: float, r: float = 2.6, owner: str = "refpt") -> None:
    """Diamond target symbol for secondary reference points (e.g. NP, lift point)."""
    sh.add(Poly([(cx, cy + r), (cx + r, cy), (cx, cy - r), (cx - r, cy)],
                layer=DIMS, style="medium", closed=True, owner=owner))
    sh.add(Line(cx - r - 1.5, cy, cx + r + 1.5, cy, layer=DIMS, style="thin", owner=owner))
    sh.add(Line(cx, cy - r - 1.5, cx, cy + r + 1.5, layer=DIMS, style="thin", owner=owner))


def _default_principal_data(
    d: AssemblyDraft, envelope: tuple[float, float, float], cg_mm: list[float] | None,
) -> list[tuple[str, str]]:
    L, W, H = envelope
    mass_info = (d.rollup or {}).get("mass") or {}
    mass_kg = mass_info.get("kg")
    if mass_kg is None:
        mass_kg = d.declared_mass_kg
    mass_str = f"{mass_kg:.3f} kg" if mass_kg is not None else "TBD"
    if d.declared_mass_kg is not None and mass_info.get("kg") is not None:
        mass_str = f"{mass_info['kg']:.3f} kg (declared {d.declared_mass_kg:.3f} kg)"
    cg_str = (f"X {cg_mm[0]:.1f}, Y {cg_mm[1]:.1f}, Z {cg_mm[2]:.1f} mm" if cg_mm and len(cg_mm) == 3 else "TBD")
    built_subs = max(0, len(d.mbom.built_assemblies()) - 1)
    n_items = len([it for it in d.mbom.items.values() if it.kind != "fixture"])
    return [
        ("OVERALL LENGTH (L)", f"{L:.1f} mm"),
        ("OVERALL WIDTH (W)", f"{W:.1f} mm"),
        ("OVERALL HEIGHT (H)", f"{H:.1f} mm"),
        ("MASS (ROLL-UP)", mass_str),
        ("CENTRE OF GRAVITY", cg_str),
        ("BOM STRUCTURE", f"{n_items} items, {built_subs} sub-assemblies, {len(d.operations)} ops"),
    ]


# ---------------------------------------------------------------- Main GA generator


def general_arrangement_sheet(
    draft: AssemblyDraft,
    meshes: dict[str, Mesh],
    shop: ShopConfig | None = None,
    *,
    views: Sequence[str] = ("front", "top", "right", "iso"),
    scale: float | None = None,
    requested_sheet: str = "A2",
    datums: Sequence[DatumLine] | None = None,
    callouts: Sequence[GaCallout] | None = None,
    principal_data: list[tuple[str, str]] | None = None,
    reference_points: Sequence[ReferencePoint] | None = None,
    sheet_no: str = "1 OF 1",
    date: str | None = None,
    include_fixtures: bool = False,
) -> GaSheetOut:
    """Generate a multi-view dimensioned third-angle General Arrangement drawing sheet.

    Projects Front, Top (directly above Front), Right (horizontally aligned with Front),
    and Isometric views from the assembly meshes at an exact ISO 5455 standard scale.
    """
    eff_date = (
        date
        if date is not None
        else ((draft.created_at or "")[:10] or datetime.now(timezone.utc).date().isoformat())
    )
    bodies = _product_bodies(draft, meshes, include_fixtures=include_fixtures)
    ortho_names = [v for v in ("front", "top", "right") if v in views]
    if "front" not in ortho_names:
        ortho_names.insert(0, "front")
    projs = {vn: project_ortho_view(bodies, vn) for vn in ortho_names}

    # Overall 3D envelope from projected vertices
    non_empty_v = [b.mesh.v for b in bodies if len(b.mesh.v) > 0]
    if non_empty_v:
        all_v = np.vstack(non_empty_v)
        lo3, hi3 = all_v.min(axis=0), all_v.max(axis=0)
        L, W, H = float(hi3[0] - lo3[0]), float(hi3[1] - lo3[1]), float(hi3[2] - lo3[2])
    else:
        lo3 = np.zeros(3)
        hi3 = np.array([100.0, 100.0, 100.0])
        L, W, H = 100.0, 100.0, 100.0
    envelope = (round(L, 2), round(W, 2), round(H, 2))

    # Build & validate principal data rows
    cg_mm = ((draft.rollup or {}).get("mass") or {}).get("cg_mm")
    if cg_mm is None and draft.declared_cg_mm is not None:
        cg_mm = list(draft.declared_cg_mm)
    if principal_data is not None:
        pdata: list[tuple[str, str]] = []
        for idx, row in enumerate(principal_data):
            if (
                not isinstance(row, (tuple, list))
                or len(row) != 2
                or not isinstance(row[0], str)
                or not isinstance(row[1], str)
            ):
                raise ValueError(
                    f"principal_data[{idx}] must be a (label: str, value: str) 2-tuple, got {row!r}"
                )
            pdata.append((row[0], row[1]))
    else:
        pdata = _default_principal_data(draft, envelope, cg_mm)

    # Principal Data table height above the title block
    pd_row_h = 5.4
    pd_head_h = 6.2
    pd_h = pd_head_h + len(pdata) * pd_row_h + 6.0

    # Choose ISO sheet size & ISO 5455 scale obeying >= 40% sheet width for largest view
    v_sizes = {
        vn: (max(float(projs[vn].size[0]), 1e-3), max(float(projs[vn].size[1]), 1e-3))
        for vn in ortho_names
    }
    if scale is not None:
        if scale <= 0:
            raise ValueError(f"GA scale must be > 0, got {scale!r}")
        SW, SH = ISO_SHEETS.get(requested_sheet, ISO_SHEETS["A2"])
        lw = max(w for w, _ in v_sizes.values()) * scale
        choice = ScaleChoice(requested_sheet, (SW, SH), scale, scale_label(scale), lw, lw / SW, lw / SW >= 0.40 - 1e-9)
    else:
        choice = choose_sheet_and_scale(
            v_sizes,
            layout="three_view",
            requested_sheet=requested_sheet,
            candidate_sheets=("A3", "A2", "A1"),
            reserve_right=0.0,
            reserve_bottom=0.0,
            title_block_w=tb.TB_W,
            title_block_h=tb.TB_H + pd_h + 10.0,
            band_x=52.0,
            band_y=48.0,
            view_gap=26.0,
        )

    SW, SH = choice.sheet_mm
    s = choice.scale
    sh = Sheet(width=SW, height=SH, size_name=choice.sheet_size)
    extra: list[tuple[str, str]] = [("DOC TYPE", "GENERAL ARRANGEMENT")]
    tbo = shop.title_block if shop else None
    if tbo is not None:
        if tbo.owner:
            extra.append(("OWNER", tbo.owner))
        if tbo.show_project and draft.project:
            extra.append(("PROJECT", draft.project))
    token = tb.TITLE_EXTRA.set(extra)
    try:
        tb.draw_border(sh)
        it_root = draft.mbom.items.get(draft.root)
        desc = (it_root.description if it_root else "") or draft.root
        tbr = tb.draw_title_block(
            sh,
            part_number=draft.root,
            revision=draft.revision,
            description=f"{desc} - GENERAL ARRANGEMENT",
            material="SEE ASSEMBLY BOM",
            finish="SEE ASSEMBLY DRAWINGS",
            scale=choice.scale_text,
            sheet_no=sheet_no,
            date=eff_date,
            size=choice.sheet_size,
        )
    finally:
        tb.TITLE_EXTRA.reset(token)

    fx0, fy0, fx1, fy1 = tb.frame_rect(sh)

    # ---- Principal Data Table directly above the title block
    pd_x0 = tbr[0]
    pd_y0 = tbr[3]
    pd_w = tb.TB_W
    col1_w = 62.0
    col2_w = pd_w - col1_w
    y = pd_y0
    for idx_r, (k_lbl, v_lbl) in enumerate(reversed(pdata)):
        if idx_r % 2 == 1:
            sh.add(Poly([(pd_x0, y), (pd_x0 + pd_w, y), (pd_x0 + pd_w, y + pd_row_h), (pd_x0, y + pd_row_h)],
                        layer=BORDER, style="thin", closed=True,
                        fill_rgb=(0.985, 0.985, 0.99), stroke=False, owner="pdata"))
        ks, kfs = _fit_text(k_lbl, 2.3, col1_w - 2.4, bold=True)
        vs, vfs = _fit_text(v_lbl, 2.3, col2_w - 2.4)
        sh.add(Text(pd_x0 + 1.5, y + pd_row_h / 2.0, ks, kfs, bold=True, anchor="start", owner="pdata", kind="label"))
        sh.add(Text(pd_x0 + col1_w + 1.5, y + pd_row_h / 2.0, vs, vfs, anchor="start", owner="pdata", kind="label"))
        sh.add(Line(pd_x0, y + pd_row_h, pd_x0 + pd_w, y + pd_row_h, layer=BORDER, style="thin", owner="pdata"))
        y += pd_row_h
    pd_top = y + pd_head_h
    sh.add(Poly([(pd_x0, y), (pd_x0 + pd_w, y), (pd_x0 + pd_w, pd_top), (pd_x0, pd_top)],
                layer=BORDER, style="medium", closed=True,
                fill_rgb=(0.94, 0.95, 0.97), stroke=True, owner="pdata"))
    sh.add(Text(pd_x0 + pd_w / 2.0, y + pd_head_h / 2.0, "PRINCIPAL DATA", 2.9, bold=True,
                anchor="middle", owner="pdata", kind="label"))
    sh.add(Poly([(pd_x0, pd_y0), (pd_x0 + pd_w, pd_y0), (pd_x0 + pd_w, pd_top), (pd_x0, pd_top)],
                layer=BORDER, style="medium", closed=True, owner="pdata"))
    sh.add(Line(pd_x0 + col1_w, pd_y0, pd_x0 + col1_w, y, layer=BORDER, style="thin", owner="pdata"))

    # ---- General GA notes bottom-left
    ga_notes = [
        "DIMENSIONS ARE IN MILLIMETERS. THIRD-ANGLE PROJECTION PER ASME Y14.3.",
        "OVERALL ENVELOPE DIMENSIONS ARE REFERENCE FOR HANDLING, PACKAGING & CLEARANCE.",
        "DATUM PLANES: STA 0 AT FORWARD EXTREME, CL AT Y = 0, GROUND LINE AT Z = Z_MIN.",
        "MASS & CENTRE OF GRAVITY COMPUTED FROM ASSEMBLY ROLL-UP.",
    ]
    ny = fy0 + 5.0
    nlh = 4.8
    max_nw = pd_x0 - fx0 - 14.0
    for i_n, line in enumerate(reversed(ga_notes)):
        num_i = len(ga_notes) - i_n
        ns, nfs = _fit_text(f"{num_i}. {line}", 2.6, max_nw)
        sh.add(Text(fx0 + 6.0, ny + i_n * nlh, ns, nfs, anchor="start", owner="notes", kind="note"))
    notes_top = ny + len(ga_notes) * nlh + 3.0
    sh.add(Text(fx0 + 6.0, notes_top - 1.0, "NOTES:", 3.0, bold=True, anchor="start", owner="notes", kind="note"))

    # ---- Place 3 orthographic views in strict third-angle projection alignment
    pf = projs["front"]
    pt = projs.get("top")
    pr = projs.get("right")
    wf_s, hf_s = pf.size[0] * s, pf.size[1] * s
    wt_s, ht_s = (pt.size[0] * s, pt.size[1] * s) if pt else (0.0, 0.0)
    wr_s, hr_s = (pr.size[0] * s, pr.size[1] * s) if pr else (0.0, 0.0)

    vgap_x = 26.0
    vgap_y = 26.0
    border_pad = 4.0  # strict sheet-border keep-out margin inside frame (fx0, fy0, fx1, fy1)
    left_dim_margin = 22.0  # room for vertical overall dim text + extension lines left of views
    bot_dim_margin = 22.0   # room for horizontal overall dim + view label below front view
    top_lbl_margin = 14.0   # room for STA datum callouts + CG leaders above top view
    right_lbl_margin = 18.0 # room for GROUND LINE / CL datum callouts right of right/top views
    ox_front = fx0 + max(26.0, left_dim_margin + border_pad)
    # Keep total 3-view width strictly inside right frame border with keep-out margin
    right_extent = ox_front + wf_s + (vgap_x + wr_s if pr else 0.0)
    if right_extent + right_lbl_margin > fx1 - border_pad:
        ox_front = max(fx0 + left_dim_margin + border_pad,
                       (fx1 - border_pad - right_lbl_margin) - (wf_s + (vgap_x + wr_s if pr else 0.0)))
        right_extent = ox_front + wf_s + (vgap_x + wr_s if pr else 0.0)
    # Determine whether Front+Right extends horizontally into the right title-block/Principal-Data column
    if right_extent > pd_x0 - 10.0:
        # Lift Front & Right above Principal Data top so views never touch Principal Data / Title Block
        oy_front = max(pd_top + bot_dim_margin, notes_top + bot_dim_margin)
    else:
        oy_front = max(fy0 + border_pad + bot_dim_margin, notes_top + bot_dim_margin)
    # Centre vertically in remaining frame height while strictly enforcing top border keep-out
    group_h = hf_s + (vgap_y + ht_s if pt else 0.0)
    max_oy = (fy1 - border_pad - top_lbl_margin) - group_h
    vslack = max_oy - oy_front
    if vslack > 0:
        oy_front += vslack * 0.42
    elif oy_front > max_oy:
        oy_front = max(fy0 + border_pad + bot_dim_margin, max_oy)

    # Exact third-angle origins:
    #   top shares exact X origin with front; right shares exact Y origin with front!
    origins: dict[str, tuple[float, float]] = {"front": (ox_front, oy_front)}
    if pt is not None:
        origins["top"] = (ox_front, oy_front + hf_s + vgap_y)
    if pr is not None:
        origins["right"] = (ox_front + wf_s + vgap_x, oy_front)

    def to_sheet(vname: str, u: float, v: float) -> tuple[float, float]:
        p = projs[vname]
        ox, oy = origins[vname]
        return (ox + (u - p.bbox[0]) * s, oy + (v - p.bbox[1]) * s)

    def view_rect(vname: str) -> tuple[float, float, float, float]:
        p = projs[vname]
        ox, oy = origins[vname]
        return (ox, oy, ox + p.size[0] * s, oy + p.size[1] * s)

    # Render orthographic edges
    for vname in ortho_names:
        p = projs[vname]
        own = f"view:{vname}"
        for a, b in p.edges:
            pa, pb = to_sheet(vname, a[0], a[1]), to_sheet(vname, b[0], b[1])
            sh.add(Line(pa[0], pa[1], pb[0], pb[1], layer=VISIBLE, style="visible", owner=own))

    # ---- Datum lines (default STA 0, CL/Y=0, GROUND LINE + any caller-supplied datums)
    datum_list = list(datums) if datums is not None else [
        DatumLine("STA 0", "x", float(lo3[0])),
        DatumLine("GROUND LINE", "z", float(lo3[2])),
        DatumLine("CL", "y", float((lo3[1] + hi3[1]) / 2.0)),
    ]
    pd_rect = (pd_x0 - 2.0, fy0, fx1, pd_top + 2.0)

    def _clamp_datum_label(lx: float, ly: float, text_s: str, sz: float, anchor: str,
                           vr: tuple[float, float, float, float]) -> tuple[float, float, str]:
        """Keep datum callout text strictly inside sheet border keep-out margin and clear of title block."""
        tw = text_width(text_s, sz, bold=True)
        # Clamp Y strictly inside frame keep-out
        ly = max(fy0 + border_pad + sz / 2.0, min(fy1 - border_pad - sz / 2.0, ly))
        if anchor == "start":
            if lx + tw > fx1 - border_pad or (lx + tw > pd_rect[0] and ly < pd_rect[3]):
                # Flip to left side of view if right edge hits border or Principal Data
                lx_alt = vr[0] - 5.5
                if lx_alt - tw >= fx0 + border_pad:
                    return lx_alt, ly, "end"
                lx = max(fx0 + border_pad, fx1 - border_pad - tw)
        elif anchor == "middle":
            lx = max(fx0 + border_pad + tw / 2.0, min(fx1 - border_pad - tw / 2.0, lx))
        return lx, ly, anchor

    ga_warnings: list[str] = []
    for dm in datum_list:
        if dm.axis == "x":
            # Vertical datum line on front and top views
            for vn in ("front", "top"):
                if vn not in projs:
                    continue
                vr = view_rect(vn)
                sx, _ = to_sheet(vn, dm.coord_mm, 0.0)
                if sx < vr[0] - 2.0 or sx > vr[2] + 2.0:
                    msg = f"Datum {dm.name!r} (x={dm.coord_mm}) lies outside {vn} view bounds; skipping"
                    _LOG.warning(msg)
                    ga_warnings.append(msg)
                    continue
                sx = max(fx0 + border_pad, min(fx1 - border_pad, sx))
                y_lo = max(fy0 + border_pad, vr[1] - 4.0)
                y_hi = min(fy1 - border_pad, vr[3] + 4.0)
                sh.add(Line(sx, y_lo, sx, y_hi, layer=CENTER, style="center", owner=f"datum:{dm.name}"))
                if vn == "top":
                    tx, ty, anch = _clamp_datum_label(sx, vr[3] + 6.5, dm.name, 2.4, "middle", vr)
                    sh.add(Text(tx, ty, dm.name, 2.4, bold=True, anchor=anch,
                                owner=f"datum:{dm.name}", kind="label"))
        elif dm.axis == "z":
            # Horizontal datum line across front and right views
            for vn in ("front", "right"):
                if vn not in projs:
                    continue
                vr = view_rect(vn)
                _, sy = to_sheet(vn, 0.0, dm.coord_mm)
                if sy < vr[1] - 2.0 or sy > vr[3] + 2.0:
                    msg = f"Datum {dm.name!r} (z={dm.coord_mm}) lies outside {vn} view bounds; skipping"
                    _LOG.warning(msg)
                    ga_warnings.append(msg)
                    continue
                sy = max(fy0 + border_pad, min(fy1 - border_pad, sy))
                x_lo = max(fx0 + border_pad, vr[0] - 4.0)
                x_hi = min(fx1 - border_pad, vr[2] + 4.0)
                sh.add(Line(x_lo, sy, x_hi, sy, layer=CENTER, style="center", owner=f"datum:{dm.name}"))
                if vn == "right":
                    tx, ty, anch = _clamp_datum_label(vr[2] + 5.5, sy, dm.name, 2.3, "start", vr)
                    sh.add(Text(tx, ty, dm.name, 2.3, bold=True, anchor=anch,
                                owner=f"datum:{dm.name}", kind="label"))
        elif dm.axis == "y":
            # Horizontal CL on top view; vertical CL on right view
            if "top" in projs:
                vr = view_rect("top")
                _, sy = to_sheet("top", 0.0, dm.coord_mm)
                if sy < vr[1] - 2.0 or sy > vr[3] + 2.0:
                    msg = f"Datum {dm.name!r} (y={dm.coord_mm}) lies outside top view bounds; skipping"
                    _LOG.warning(msg)
                    ga_warnings.append(msg)
                else:
                    sy = max(fy0 + border_pad, min(fy1 - border_pad, sy))
                    x_lo = max(fx0 + border_pad, vr[0] - 4.0)
                    x_hi = min(fx1 - border_pad, vr[2] + 4.0)
                    sh.add(Line(x_lo, sy, x_hi, sy, layer=CENTER, style="center", owner=f"datum:{dm.name}"))
                    tx, ty, anch = _clamp_datum_label(vr[2] + 5.5, sy, dm.name, 2.4, "start", vr)
                    sh.add(Text(tx, ty, dm.name, 2.4, bold=True, anchor=anch,
                                owner=f"datum:{dm.name}", kind="label"))
            if "right" in projs:
                vr = view_rect("right")
                sx, _ = to_sheet("right", dm.coord_mm, 0.0)
                if sx < vr[0] - 2.0 or sx > vr[2] + 2.0:
                    msg = f"Datum {dm.name!r} (y={dm.coord_mm}) lies outside right view bounds; skipping"
                    _LOG.warning(msg)
                    ga_warnings.append(msg)
                else:
                    sx = max(fx0 + border_pad, min(fx1 - border_pad, sx))
                    y_lo = max(fy0 + border_pad, vr[1] - 4.0)
                    y_hi = min(fy1 - border_pad, vr[3] + 4.0)
                    sh.add(Line(sx, y_lo, sx, y_hi, layer=CENTER, style="center", owner=f"datum:{dm.name}"))

    # ---- Overall envelope dimensions (L, W, H)
    def _dim_fmt(val: float) -> str:
        return f"{round(val, 1):g}"

    fr_r = view_rect("front")
    _draw_dim_h(sh, fr_r[0], fr_r[2], fr_r[1], fr_r[1] - 11.0, _dim_fmt(L), owner="dim:overall_L")
    _draw_dim_v(sh, fr_r[0], fr_r[1], fr_r[3], fr_r[0] - 12.0, _dim_fmt(H), owner="dim:overall_H")
    if "top" in projs:
        tr_r = view_rect("top")
        _draw_dim_v(sh, tr_r[0], tr_r[1], tr_r[3], tr_r[0] - 12.0, _dim_fmt(W), owner="dim:overall_W")
    elif "right" in projs:
        rr_r = view_rect("right")
        _draw_dim_h(sh, rr_r[0], rr_r[2], rr_r[1], rr_r[1] - 11.0, _dim_fmt(W), owner="dim:overall_W")

    # View labels below each orthographic view
    sh.add(Text((fr_r[0] + fr_r[2]) / 2.0, fr_r[1] - 19.0, "SIDE / FRONT ELEVATION",
                3.0, bold=True, anchor="middle", owner="label", kind="label"))
    if "top" in projs:
        tr_r = view_rect("top")
        sh.add(Text((tr_r[0] + tr_r[2]) / 2.0, tr_r[1] - 6.0, "TOP / PLAN VIEW",
                    3.0, bold=True, anchor="middle", owner="label", kind="label"))
    if "right" in projs:
        rr_r = view_rect("right")
        sh.add(Text((rr_r[0] + rr_r[2]) / 2.0, rr_r[1] - 19.0, "END VIEW",
                    3.0, bold=True, anchor="middle", owner="label", kind="label"))

    # ---- CG & Reference Point symbols on Front and Top views
    ref_pts: list[ReferencePoint] = []
    if cg_mm and len(cg_mm) == 3:
        ref_pts.append(ReferencePoint("CG", (float(cg_mm[0]), float(cg_mm[1]), float(cg_mm[2])), symbol="cg"))
    if reference_points:
        ref_pts.extend(reference_points)
    placed_ref_ys: dict[str, list[float]] = {}
    for rp_idx, rp in enumerate(ref_pts):
        for vn in ("front", "top"):
            if vn not in projs:
                continue
            vr = view_rect(vn)
            u, v_c = projs[vn].project_pt(rp.coords_mm)
            sx, sy = to_sheet(vn, u, v_c)
            if sx < vr[0] - 2.0 or sx > vr[2] + 2.0 or sy < vr[1] - 2.0 or sy > vr[3] + 2.0:
                msg = f"ReferencePoint {rp.label!r} projects outside {vn} view extents; skipping"
                _LOG.warning(msg)
                ga_warnings.append(msg)
                continue
            sx = max(fx0 + border_pad + 3.0, min(fx1 - border_pad - 3.0, sx))
            sy = max(fy0 + border_pad + 3.0, min(fy1 - border_pad - 3.0, sy))
            if rp.symbol == "cg":
                _draw_cg_symbol(sh, sx, sy, r=3.0, owner=f"refpt:{rp.label}")
            else:
                _draw_target_symbol(sh, sx, sy, r=2.5, owner=f"refpt:{rp.label}")
            # Leader to label just outside the top of the view, clamped inside border keep-out
            lbl_s = f"{rp.label} ({rp.coords_mm[0]:.0f}, {rp.coords_mm[1]:.0f}, {rp.coords_mm[2]:.0f})"
            lw = text_width(lbl_s, 2.4, bold=True)
            lx = sx + 14.0 + rp_idx * 16.0
            lo_ly = fy0 + border_pad + 3.6
            hi_ly = max(lo_ly, fy1 - border_pad - 3.6)
            ly = max(lo_ly, min(hi_ly, vr[3] + 6.0 + rp_idx * 5.0))
            prev_ys = placed_ref_ys.setdefault(vn, [])
            while any(abs(ly - py) < 4.8 for py in prev_ys) and ly - 5.0 >= lo_ly:
                ly -= 5.0
            prev_ys.append(ly)
            if lx + lw + 2.0 <= fx1 - border_pad:
                sh.add(Line(sx + 2.4, sy + 2.4, lx, ly, layer=DIMS, style="thin", owner=f"refpt:{rp.label}"))
                sh.add(Line(lx, ly, lx + lw + 2.0, ly, layer=DIMS, style="thin", owner=f"refpt:{rp.label}"))
                sh.add(Text(lx + 1.0, ly + 1.8, lbl_s, 2.4, bold=True, anchor="start",
                            owner=f"refpt:{rp.label}", kind="label"))
            else:
                # Flip leader to the left to stay strictly inside right sheet border
                lx_l = min(fx1 - border_pad, max(fx0 + border_pad + lw + 2.0, sx - 14.0 - rp_idx * 16.0))
                sh.add(Line(sx - 2.4, sy + 2.4, lx_l, ly, layer=DIMS, style="thin", owner=f"refpt:{rp.label}"))
                sh.add(Line(lx_l - lw - 2.0, ly, lx_l, ly, layer=DIMS, style="thin", owner=f"refpt:{rp.label}"))
                sh.add(Text(lx_l - 1.0, ly + 1.8, lbl_s, 2.4, bold=True, anchor="end",
                            owner=f"refpt:{rp.label}", kind="label"))

    # ---- Optional user callouts
    for c_idx, co in enumerate(callouts or ()):
        if co.view not in projs:
            continue
        vr = view_rect(co.view)
        u, v_c = projs[co.view].project_pt(co.point_mm)
        sx, sy = to_sheet(co.view, u, v_c)
        if sx < vr[0] - 2.0 or sx > vr[2] + 2.0 or sy < vr[1] - 2.0 or sy > vr[3] + 2.0:
            msg = f"Callout {co.text!r} projects outside {co.view} view extents; skipping"
            _LOG.warning(msg)
            ga_warnings.append(msg)
            continue
        sx = max(fx0 + border_pad + 3.0, min(fx1 - border_pad - 3.0, sx))
        sy = max(fy0 + border_pad + 3.0, min(fy1 - border_pad - 3.0, sy))
        cw = text_width(co.text, 2.5)
        ly = max(fy0 + border_pad + 3.0, min(fy1 - border_pad - 3.0, min(vr[3], sy + 10.0 + c_idx * 6.0)))
        lx = vr[2] + 8.0
        if lx + 1.5 + cw <= fx1 - border_pad:
            sh.add(Line(sx, sy, lx, ly, layer=DIMS, style="thin", owner=f"callout:{c_idx}"))
            sh.add(arrowhead((sx, sy), (sx - lx, sy - ly), f"callout:{c_idx}"))
            sh.add(Text(lx + 1.5, ly, co.text, 2.5, anchor="start", owner=f"callout:{c_idx}", kind="label"))
        else:
            lx_l = max(fx0 + border_pad + cw + 2.0, vr[0] - 8.0)
            sh.add(Line(sx, sy, lx_l, ly, layer=DIMS, style="thin", owner=f"callout:{c_idx}"))
            sh.add(arrowhead((sx, sy), (sx - lx_l, sy - ly), f"callout:{c_idx}"))
            sh.add(Text(lx_l - 1.5, ly, co.text, 2.5, anchor="end", owner=f"callout:{c_idx}", kind="label"))

    # ---- Isometric pictorial view in upper-right free quadrant (size-gated BEFORE R.render)
    iso_drawn = False
    if "iso" in views and bodies:
        iso_x0 = (view_rect("top")[2] + 18.0) if "top" in projs else (fr_r[2] + 18.0)
        iso_y0 = max(pd_top + 10.0, (view_rect("right")[3] + 14.0) if "right" in projs else (pd_top + 10.0))
        iso_x1 = fx1 - 8.0
        iso_y1 = fy1 - 10.0
        if iso_x1 - iso_x0 < 50.0 or iso_y1 - iso_y0 < 40.0:
            # Fallback: upper right corner above Principal Data
            iso_x0 = max(pd_x0, (view_rect("top")[2] + 12.0) if "top" in projs else pd_x0)
            iso_y0 = pd_top + 12.0
        if iso_x1 - iso_x0 >= 36.0 and iso_y1 - iso_y0 >= 30.0:
            iso_items = R.render(bodies, max_faces_per_body=1600, resolution=1000)
            if iso_items:
                iso_s, idx, idy = R.fit(iso_items, (iso_x0, iso_y0 + 8.0, iso_x1, iso_y1), margin=6.0)
                for it2 in iso_items:
                    pts = [(x * iso_s + idx, y * iso_s + idy) for x, y in it2.pts]
                    if it2.kind == "tri":
                        sh.add(Poly(pts, layer=VISIBLE, style="thin", fill_rgb=it2.rgb, stroke=False, owner="view:iso"))
                    else:
                        sh.add(Line(pts[0][0], pts[0][1], pts[1][0], pts[1][1],
                                    layer=VISIBLE, style="thin", owner="view:iso"))
                sh.add(Text((iso_x0 + iso_x1) / 2.0, iso_y0 + 3.0, "ISOMETRIC VIEW  (NTS)",
                            3.0, bold=True, anchor="middle", owner="label", kind="label"))
                iso_drawn = True

    actual_share = max(view_rect(vn)[2] - view_rect(vn)[0] for vn in ortho_names) / SW
    summary = {
        "doc_type": "general_arrangement",
        "assembly": draft.root,
        "revision": draft.revision,
        "sheet": choice.sheet_size,
        "scale": choice.scale_text,
        "views": ortho_names + (["iso"] if iso_drawn else []),
        "envelope_mm": {"L": envelope[0], "W": envelope[1], "H": envelope[2]},
        "width_share": round(actual_share, 4),
        "meets_width_rule": actual_share >= 0.40 - 1e-9,
        "principal_data": pdata,
        "datums": [dm.name for dm in datum_list],
        "texts": sorted({t.s for t in sh.texts()}),
    }
    if ga_warnings:
        summary["warnings"] = ga_warnings
    return GaSheetOut(assembly=draft.root, sheet=sh, choice=choice,
                      envelope_mm=envelope, principal_data=pdata, summary=summary)


def write_general_arrangement(
    draft: AssemblyDraft,
    meshes: dict[str, Mesh],
    out_dir: str | Path,
    shop: ShopConfig | None = None,
    *,
    views: Sequence[str] = ("front", "top", "right", "iso"),
    scale: float | None = None,
    requested_sheet: str = "A2",
    datums: Sequence[DatumLine] | None = None,
    callouts: Sequence[GaCallout] | None = None,
    principal_data: list[tuple[str, str]] | None = None,
    reference_points: Sequence[ReferencePoint] | None = None,
    date: str | None = None,
    watermark: str | None = None,
) -> tuple[GaSheetOut, dict[str, Path]]:
    """Write SVG, PDF, and DXF for a General Arrangement sheet."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    res = general_arrangement_sheet(
        draft, meshes, shop=shop, views=views, scale=scale, requested_sheet=requested_sheet,
        datums=datums, callouts=callouts, principal_data=principal_data,
        reference_points=reference_points, date=date,
    )
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", draft.root)
    stem = f"{safe}_{draft.revision}_GA"
    meta = None
    if shop and shop.title_block:
        t = shop.title_block
        meta = {"creator": t.pdf_creator, "producer": t.pdf_producer, "author": t.pdf_author}
    p_svg = out / f"{stem}.svg"
    p_pdf = out / f"{stem}.pdf"
    p_dxf = out / f"{stem}.dxf"
    tmps: list[tuple[Path, Path]] = []
    try:
        for dst, fn in (
            (p_svg, lambda p: write_svg(res.sheet, str(p), watermark=watermark)),
            (p_pdf, lambda p: write_pdf(res.sheet, str(p), title=f"{draft.root} rev {draft.revision} general arrangement", metadata=meta, watermark=watermark)),
            (p_dxf, lambda p: write_dxf(res.sheet, str(p))),
        ):
            fd, raw = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=str(out))
            os.close(fd)
            tmp_p = Path(raw)
            tmps.append((tmp_p, dst))
            fn(tmp_p)
        for tmp_p, dst in tmps:
            os.replace(tmp_p, dst)
    except Exception:
        for tmp_p, _ in tmps:
            tmp_p.unlink(missing_ok=True)
        raise
    return res, {"svg": p_svg, "pdf": p_pdf, "dxf": p_dxf}


# ---------------------------------------------------------------- Synthetic GA example product


def example_ga_platform():
    """Build a synthetic 1400 x 620 x 360 mm mobile inspection platform assembly for GA goldens/tests.

    Returns ``(AssemblyDraft, meshes, shop)`` — purely synthetic geometry & BOM.
    """
    from . import bom_io, draft as D, example as ex, mesh as M

    root = "EX-PLAT-700"
    rows = [
        {"level": 0, "part_number": root, "description": "Mobile inspection platform", "qty": 1, "unit": "ea", "kind": "assembly"},
        {"level": 1, "part_number": "EX-FRM-701", "description": "Main chassis frame", "qty": 1, "unit": "ea", "kind": "part",
         "mass_kg": 8.4, "tags": "structure", "x": 0, "y": 0, "z": 0},
        {"level": 1, "part_number": "EX-DECK-702", "description": "Top equipment deck", "qty": 1, "unit": "ea", "kind": "part",
         "mass_kg": 4.2, "tags": "structure", "x": 0, "y": 0, "z": 0},
        {"level": 1, "part_number": "EX-WHL-703", "description": "Drive wheel assembly", "qty": 4, "unit": "ea", "kind": "buy",
         "mass_kg": 1.6, "tags": "mechanical", "x": 0, "y": 0, "z": 0},
        {"level": 1, "part_number": "EX-ENC-704", "description": "Avionics & power bay", "qty": 1, "unit": "ea", "kind": "part",
         "mass_kg": 5.5, "tags": "structure", "x": 0, "y": 0, "z": 0},
        {"level": 1, "part_number": "EX-MST-705", "description": "Sensor mast & pod", "qty": 1, "unit": "ea", "kind": "part",
         "mass_kg": 2.3, "tags": "mechanical", "x": 0, "y": 0, "z": 0},
    ]
    # All meshes positioned directly in product frame: X in [0, 1400], Y in [-310, 310], Z in [0, 360]
    frame = M.merge([
        M.box(1360, 45, 50, (700, -240, 130)),
        M.box(1360, 45, 50, (700, 240, 130)),
        M.box(45, 440, 50, (80, 0, 130)),
        M.box(45, 440, 50, (700, 0, 130)),
        M.box(45, 440, 50, (1320, 0, 130)),
    ])
    deck = M.box(1400, 520, 16, (700, 0, 163))
    wheels = M.merge([
        M.tube(100, 18, 60, "y", (240, -280, 100), n=24),
        M.tube(100, 18, 60, "y", (240, 280, 100), n=24),
        M.tube(100, 18, 60, "y", (1160, -280, 100), n=24),
        M.tube(100, 18, 60, "y", (1160, 280, 100), n=24),
    ])
    enclosure = M.box(560, 380, 110, (560, 0, 226))
    mast = M.merge([
        M.cylinder(22, 130, "z", (1100, 0, 236), n=16),
        M.box(160, 120, 60, (1120, 0, 330)),
    ])
    meshes = {
        "EX-FRM-701": frame,
        "EX-DECK-702": deck,
        "EX-WHL-703": wheels,
        "EX-ENC-704": enclosure,
        "EX-MST-705": mast,
    }
    import csv
    import io

    cols = ["level", "part_number", "description", "qty", "unit", "kind", "mass_kg", "tags", "x", "y", "z"]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    ebom = bom_io.load_bom(buf.getvalue().encode(), "platform_bom.csv")
    shop = ex.shop()
    bounds: scene_mod.Bounds = {pn: m.bounds for pn, m in meshes.items() if len(m.v) > 0}
    d, seeds = D.draft_assembly("ga_platform", ebom, shop, bounds)
    d = D.refresh(d, shop, bounds, seeds)
    d.created_at = "2026-01-01T00:00:00+00:00"
    return d, meshes, shop
