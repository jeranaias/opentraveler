"""Placed instances: every non-assembly line of the MBOM, with its transform into the
product frame, the op that consumes it and its explode offset. The drafter (inner before
outer), the renderer, the step player and the mass / CG roll-up all read this one list.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .bom_io import BomError
from .model import AssemblyDraft, Bom, BomLine, mat4_identity, mat4_mul


@dataclass
class Instance:
    id: str  # line ids from the root, "L001/L004"
    line: BomLine  # the leaf's own line
    item: str
    matrix: list[float]  # item frame -> product frame
    path: list[str] = field(default_factory=list)  # assemblies from the root down to the parent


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
    b = bounds.get(inst.item)
    if b is None:
        return None
    lo, hi = b
    corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    M = np.asarray(inst.matrix).reshape(4, 4)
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
                ) -> tuple[np.ndarray, np.ndarray] | None:
    boxes = [b for inst in instances(bom, include_kinds=include_kinds) if (b := world_box(inst, bounds)) is not None]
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


def instance_step(d: AssemblyDraft, inst: Instance) -> int | None:
    """The op at which an instance appears: its own line's op."""
    return op_of_line(d).get(inst.line.id)


def scene(d: AssemblyDraft, bounds: Bounds) -> dict:
    """What the step player draws: instances with transforms, the op each appears at and its
    explode offset (mm, product frame), and the fixtures each op uses."""
    kinds = ("part", "buy", "consumable", "assembly")
    pb = product_box(d.mbom, bounds, include_kinds=kinds)
    size = float(np.max(pb[1] - pb[0])) if pb is not None else 1000.0
    at = op_of_line(d)
    approach: dict[str, list[float]] = {}
    for op in d.ordered_ops():
        for lid, v in op.approach.items():
            approach.setdefault(lid, v)
    insts = []
    for inst in instances(d.mbom, include_kinds=kinds):
        # the op it appears at, and its explode offset: its own line, else the nearest
        # line above it that an op consumes (a part fitted inside a built sub-assembly)
        a = approach.get(inst.line.id)
        for lid in reversed(inst.id.split("/")):
            if a is None and lid in approach:
                a = approach[lid]
        it = d.mbom.items[inst.item]
        insts.append({"id": inst.id, "item": inst.item, "line": inst.line.id, "matrix": inst.matrix,
                      "step": at.get(inst.line.id), "approach": a or [0.0, 0.0, 0.25 * size],
                      "mesh": bool(it.mesh), "kind": it.kind, "partner": it.partner,
                      "label": it.description or it.part_number, "find": inst.line.find})
    return {"size_mm": size, "box": None if pb is None else [pb[0].tolist(), pb[1].tolist()],
            "instances": insts,
            "fixtures": {pn: {"mesh": bool(it.mesh), "label": it.description or pn, "matrix": it.placement,
                              "box_mm": list(it.box_mm) if it.box_mm else None,
                              "surface": "surface" in [t.lower() for t in it.tags]}
                         for pn, it in d.mbom.items.items() if it.kind == "fixture"}}
