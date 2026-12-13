"""Placed instances: every non-assembly line of the MBOM, with its transform into the
product frame, the op that consumes it and its explode offset. The drafter (inner before
outer), the renderer, the step player and the mass / CG roll-up all read this one list.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .bom_io import BomError
from .model import AsmItem, AssemblyDraft, Bom, BomLine, mat4_identity, mat4_mul


def _validate_affine_matrix(matrix: list[float], line_id: str) -> np.ndarray:
    if len(matrix) != 16:
        raise BomError(f"line {line_id}: transform matrix must have 16 values (4x4 row-major), got {len(matrix)}")
    M = np.asarray(matrix, dtype=float).reshape(4, 4)
    if not np.all(np.isfinite(M)):
        raise BomError(f"line {line_id}: transform matrix contains non-finite values")
    if not np.allclose(M[3], [0.0, 0.0, 0.0, 1.0], atol=1e-6):
        raise BomError(f"line {line_id}: transform bottom row must be [0, 0, 0, 1], got {M[3].tolist()}")
    return M


@dataclass
class Instance:
    id: str  # line ids from the root, "L001/L004"
    line: BomLine  # the leaf's own line
    item: str
    matrix: list[float]  # item frame -> product frame
    path: list[str] = field(default_factory=list)  # assemblies from the root down to the parent

    def __post_init__(self) -> None:
        _validate_affine_matrix(self.matrix, self.id or self.line.id)


def instances(bom: Bom, include_kinds: tuple[str, ...] = ("part", "buy")) -> list[Instance]:
    """Flatten ``bom`` into placed ``Instance`` records.

    Defaults to ``("part", "buy")`` so roll-ups and rigid-body collision callers treat
    consumables explicitly via ``include_kinds=("consumable",)`` without double-counting.
    Visual scene/bounding-box helpers pass ``include_kinds`` including ``"consumable"`` and
    leaf ``"assembly"`` items. Raises ``BomError`` on any cyclic sub-assembly reference.
    """
    out: list[Instance] = []

    def walk(pn: str, m: list[float], ids: tuple[str, ...], path: tuple[str, ...]) -> None:
        for ln in bom.children(pn):
            it = bom.items.get(ln.child)
            if it is None:
                continue
            mm = mat4_mul(m, ln.placement) if ln.placement else m
            if it.kind == "assembly":
                if ln.child in path:
                    raise BomError(f"BOM cycle detected at line {ln.id}: {' -> '.join(path)} -> {ln.child}")
                children = bom.children(ln.child)
                if children:
                    walk(ln.child, mm, ids + (ln.id,), path + (ln.child,))
                elif "assembly" in include_kinds:
                    out.append(Instance(id="/".join(ids + (ln.id,)), line=ln, item=ln.child, matrix=mm,
                                        path=list(path)))
            elif it.kind in include_kinds:
                out.append(Instance(id="/".join(ids + (ln.id,)), line=ln, item=ln.child, matrix=mm,
                                    path=list(path)))

    walk(bom.root, mat4_identity(), (), (bom.root,))
    return out


Bounds = dict[str, tuple[np.ndarray, np.ndarray]]  # part number -> (lo, hi) in the item frame


def world_box(inst: Instance, bounds: Bounds) -> tuple[np.ndarray, np.ndarray] | None:
    M = _validate_affine_matrix(inst.matrix, inst.id or inst.line.id)
    b = bounds.get(inst.item)
    if b is None:
        return None
    lo, hi = b
    corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    w = corners @ M[:3, :3].T + M[:3, 3]
    return w.min(axis=0), w.max(axis=0)


def line_boxes(bom: Bom, bounds: Bounds,
               include_kinds: tuple[str, ...] = ("part", "buy", "consumable", "assembly"),
               ) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """World box of every line (a sub-assembly line: the union of its instances)."""
    out: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for inst in instances(bom, include_kinds=include_kinds):
        wb = world_box(inst, bounds)
        if wb is None:
            continue
        for lid in inst.id.split("/"):
            if lid in out:
                lo, hi = out[lid]
                out[lid] = (np.minimum(lo, wb[0]), np.maximum(hi, wb[1]))
            else:
                out[lid] = wb
    return out


def product_box(bom: Bom, bounds: Bounds,
                include_kinds: tuple[str, ...] = ("part", "buy", "consumable", "assembly"),
                _instances: list[Instance] | None = None,
                ) -> tuple[np.ndarray, np.ndarray] | None:
    inst_list = _instances if _instances is not None else instances(bom, include_kinds=include_kinds)
    wb_cache: dict[tuple[str, tuple[float, ...]], tuple[np.ndarray, np.ndarray] | None] = {}
    boxes: list[tuple[np.ndarray, np.ndarray]] = []
    for inst in inst_list:
        ck = (inst.item, tuple(float(x) for x in inst.matrix))
        if ck not in wb_cache:
            wb_cache[ck] = world_box(inst, bounds)
        else:
            _validate_affine_matrix(inst.matrix, inst.id or inst.line.id)
        b = wb_cache[ck]
        if b is not None:
            boxes.append(b)
    if not boxes:
        return None
    return np.min([b[0] for b in boxes], axis=0), np.max([b[1] for b in boxes], axis=0)


def op_of_line(d: AssemblyDraft) -> dict[str, int]:
    """line id -> the seq of the first op that consumes it."""
    out: dict[str, int] = {}
    for op in d.ordered_ops():
        for c in op.consumes:
            out.setdefault(c.line, op.seq)
    return out


def instance_step(d: AssemblyDraft, inst: Instance, op_map: dict[str, int] | None = None) -> int | None:
    """The op at which an instance appears: its own line's op."""
    at = op_map if op_map is not None else op_of_line(d)
    return at.get(inst.line.id)


def _fixture_world_box(it: AsmItem, bound: tuple[np.ndarray, np.ndarray] | None, matrix: list[float]) -> list[list[float]] | None:
    if bound is not None:
        lo, hi = bound
    elif it.box_mm is not None:
        dx, dy, dz = it.box_mm
        lo = np.array([-dx / 2.0, -dy / 2.0, 0.0], dtype=float)
        hi = np.array([dx / 2.0, dy / 2.0, dz], dtype=float)
    else:
        return None
    M = _validate_affine_matrix(matrix, f"fixture:{it.part_number}")
    corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    w = corners @ M[:3, :3].T + M[:3, 3]
    return [w.min(axis=0).tolist(), w.max(axis=0).tolist()]


def scene(d: AssemblyDraft, bounds: Bounds) -> dict:
    """What the step player draws: instances with transforms, the op each appears at and its
    explode offset (mm, product frame), and the fixtures each op uses."""
    kinds = ("part", "buy", "consumable", "assembly")
    inst_list = instances(d.mbom, include_kinds=kinds)
    pb = product_box(d.mbom, bounds, include_kinds=kinds, _instances=inst_list)
    size = float(np.max(pb[1] - pb[0])) if pb is not None else None
    box_unavailable = pb is None
    default_approach = [0.0, 0.0, 0.25 * size] if size is not None else [0.0, 0.0, 0.0]
    at = op_of_line(d)
    approach: dict[str, list[float]] = {}
    for op in d.ordered_ops():
        for lid, v in op.approach.items():
            approach.setdefault(lid, v)
    insts = []
    for inst in inst_list:
        # the op it appears at, and its explode offset: its own line, else the nearest
        # line above it that an op consumes (a part fitted inside a built sub-assembly)
        a = approach.get(inst.line.id)
        for lid in reversed(inst.id.split("/")):
            if a is None and lid in approach:
                a = approach[lid]
        it = d.mbom.items[inst.item]
        insts.append({"id": inst.id, "item": inst.item, "line": inst.line.id, "matrix": inst.matrix,
                      "step": at.get(inst.line.id), "approach": a or list(default_approach),
                      "mesh": bool(it.mesh), "kind": it.kind, "partner": it.partner,
                      "label": it.description or it.part_number, "find": inst.line.find})
    fixtures = {}
    for pn, it in d.mbom.items.items():
        if it.kind == "fixture":
            fmat = it.placement or mat4_identity()
            fixtures[pn] = {
                "mesh": bool(it.mesh),
                "label": it.description or pn,
                "matrix": fmat,
                "box_mm": list(it.box_mm) if it.box_mm else None,
                "world_box": _fixture_world_box(it, bounds.get(pn), fmat),
                "surface": "surface" in [t.lower() for t in (it.tags or [])],
            }
    return {
        "size_mm": size,
        "box_unavailable": box_unavailable,
        "box": None if pb is None else [pb[0].tolist(), pb[1].tolist()],
        "instances": insts,
        "fixtures": fixtures,
    }
