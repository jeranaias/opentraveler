"""Inputs: an indented BOM (CSV, XLSX or JSON), an optional build sequence and optional
placements from an assembly STEP.

Indented BOM columns (header names are matched loosely, case and spaces ignored):

``level`` (0 = the product; or dotted ``1.2.1``; or leading dots ``..``), ``part_number``,
``revision``, ``description``, ``qty``, ``unit``, ``find``, ``kind`` (assembly, part, buy,
consumable, fixture), ``make_buy``, ``family``, ``ref_des``, ``notes``, ``mass_kg``,
``cg_x/cg_y/cg_z``, ``unit_cost``, ``supplier``, ``mpn``, ``lead_days``, ``partner``,
``location``, ``consumable_basis`` (each, weight, length, volume, area), ``cure_min``,
``tags`` (``;``-separated), ``mesh`` (file name), ``placement`` (16 numbers, row-major) or
``x y z`` (a translation).

JSON: ``{"root", "items": [...], "lines": [...]}``, a nested ``{"part_number", "children":
[{"qty", "find", ..., "children": [...]}]}``, or a list of CSV-style rows with ``level``.

Build sequence JSON: ``{"steps": [{"title", "text", "kind", "parts": [ref, ...], "qty":
{ref: n}, "partner", "fixtures": [pn], "cure_min", "fit_min_per_part", "fixed_min",
"inspection": [{...}], "approach": {ref: [x, y, z]}, "callouts": [...]}]}``. A part ref
is a BOM line id, a part number or an item description. ``approach`` values are a fraction
of the product's largest size when every component is at most 2, else millimetres. Steps of
kind ``cut`` / ``fabricate`` are part fabrication: they stay in the parts' own routings.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
from pathlib import Path
from typing import Any

from .model import ASSEMBLY_FAMILY, UNITS, AsmItem, Bom, BomLine


class BomError(ValueError):
    pass


def _key(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


_ALIASES = {
    "level": ("level", "lvl", "indent", "bomlevel"),
    "part_number": ("partnumber", "pn", "partno", "part", "item", "itemnumber", "number"),
    "revision": ("revision", "rev"),
    "description": ("description", "desc", "name", "title"),
    "qty": ("qty", "quantity", "qtyper", "count"),
    "unit": ("unit", "uom", "units"),
    "find": ("find", "findnumber", "findno", "itemno", "balloon"),
    "kind": ("kind", "type", "itemtype"),
    "make_buy": ("makebuy", "makeorbuy", "source"),
    "family": ("family", "processfamily", "process"),
    "ref_des": ("refdes", "referencedesignator", "designator"),
    "notes": ("notes", "note", "remarks", "comment"),
    "mass_kg": ("masskg", "mass", "weightkg", "weight"),
    "cg_mm": ("cgmm", "cg"),
    "cg_x": ("cgx",), "cg_y": ("cgy",), "cg_z": ("cgz",),
    "unit_cost": ("unitcost", "cost", "price"),
    "supplier": ("supplier", "vendor"),
    "mpn": ("mpn", "manufacturerpartnumber", "mfrpn"),
    "lead_days": ("leaddays", "lead", "leadtime"),
    "partner": ("partner", "who", "cell", "builder"),
    "location": ("location", "bin", "stores"),
    "consumable_basis": ("consumablebasis", "basis", "kitby"),
    "cure_min": ("curemin", "cure", "curetime"),
    "torque_nm": ("torquenm", "torque"),
    "fixture_for": ("fixturefor", "usedfor"),
    "box_mm": ("boxmm", "fixturebox"),
    "tags": ("tags", "category", "categories"),
    "mesh": ("mesh", "meshfile", "model", "glb", "stl"),
    "placement": ("placement", "matrix", "transform"),
    "x": ("x", "posx"), "y": ("y", "posy"), "z": ("z", "posz"),
    "draft_id": ("draftid",),
}
_LOOKUP = {a: k for k, al in _ALIASES.items() for a in al}


def _norm_row(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in row.items():
        if k is None:
            continue
        name = _LOOKUP.get(_key(k), _key(k) if _key(k) in _ALIASES else None)
        if name is None:
            continue
        if isinstance(v, str):
            v = v.strip()
            if v == "":
                continue
        if v is None:
            continue
        out.setdefault(name, v)
    return out


def _num(v: Any, what: str, row: int) -> float | None:
    if v is None or v == "":
        return None
    try:
        result = float(v)
    except (TypeError, ValueError):
        raise BomError(f"row {row}: {what} {v!r} is not a number") from None
    if not math.isfinite(result):
        raise BomError(f"row {row}: {what} {v!r} is not a finite number")
    return result


def _level(v: Any, pn_cell: str, row: int) -> int:
    if v is None:
        dots = len(pn_cell) - len(pn_cell.lstrip("."))
        return dots
    s = str(v).strip()
    if re.fullmatch(r"\d+(\.\d+)*", s) and "." in s:
        return s.count(".") + 1
    if re.fullmatch(r"\.+\d*", s):
        return s.count(".")
    try:
        return int(float(s))
    except ValueError:
        raise BomError(f"row {row}: level {v!r} is not a number") from None


def _placement(r: dict, row: int) -> list[float] | None:
    if "placement" in r:
        p = r["placement"]
        if isinstance(p, list):
            if not p:
                raise BomError(f"row {row}: placement is empty")
            if isinstance(p[0], list):
                try:
                    vals = [float(x) for rr in p for x in rr]
                except (TypeError, ValueError) as e:
                    raise BomError(f"row {row}: placement contains non-numeric values: {e}") from None
            else:
                try:
                    vals = [float(x) for x in p]
                except (TypeError, ValueError) as e:
                    raise BomError(f"row {row}: placement contains non-numeric values: {e}") from None
        else:
            tokens = [x for x in re.split(r"[\s;,]+", str(p).strip()) if x]
            if not tokens:
                raise BomError(f"row {row}: placement is empty")
            try:
                vals = [float(x) for x in tokens]
            except (TypeError, ValueError) as e:
                raise BomError(f"row {row}: placement contains non-numeric values: {e}") from None
        if len(vals) != 16:
            raise BomError(f"row {row}: placement needs 16 numbers (4x4 row-major), got {len(vals)}")
        return vals
    if any(k in r for k in ("x", "y", "z")):
        x, y, z = (float(_num(r.get(k), k, row) or 0.0) for k in ("x", "y", "z"))
        return [1.0, 0, 0, x, 0, 1.0, 0, y, 0, 0, 1.0, z, 0, 0, 0, 1.0]
    return None


def _names(v) -> list[str]:
    """A list cell: "a; b | c" from a CSV, or a JSON list."""
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        parts = v
    else:
        s = str(v).strip()
        if s.startswith("[") and s.endswith("]"):
            s = s[1:-1]
        parts = re.split(r"[;|,]", s)
    out = []
    for x in parts:
        item = str(x).strip()
        if len(item) >= 2 and item[0] == item[-1] and item[0] in ("'", '"'):
            item = item[1:-1].strip()
        if item:
            out.append(item)
    return out


def _item_from(r: dict, row: int) -> AsmItem:
    pn = str(r["part_number"]).strip().lstrip(".").strip()
    kind = str(r.get("kind", "")).strip().lower() or None
    mb = str(r.get("make_buy", "")).strip().lower() or None
    basis = str(r.get("consumable_basis", "")).strip().lower() or None
    if kind in ("assy", "asm", "subassembly", "sub-assembly"):
        kind = "assembly"
    if kind in ("bought", "purchased", "purchase"):
        kind = "buy"
    if kind in ("jig", "tool", "tooling"):
        kind = "fixture"
    if kind not in (None, "assembly", "part", "buy", "consumable", "fixture"):
        raise BomError(f"row {row}: kind {kind!r} is not assembly, part, buy, consumable or fixture")
    if basis and basis not in UNITS:
        raise BomError(f"row {row}: consumable basis {basis!r} is not one of {', '.join(UNITS)}")
    if basis and kind is None:
        kind = "consumable"
    if mb == "buy" and kind in (None, "part"):
        kind = "buy"
    if kind == "consumable" and basis is None:
        # no basis given: the unit says it (g -> weight, ml -> volume ...); ea stays each
        u = str(r.get("unit", "ea")).strip().lower()
        basis = next((b for b, us in UNITS.items() if u in us), None)
    cg = None
    if all(k in r for k in ("cg_x", "cg_y", "cg_z")):
        cg = tuple(float(_num(r[k], k, row)) for k in ("cg_x", "cg_y", "cg_z"))
    elif "cg_mm" in r:
        raw_cg = r["cg_mm"]
        vals = raw_cg if isinstance(raw_cg, (list, tuple)) else [
            x for x in re.split(r"[\s;,]+", str(raw_cg).strip().strip("[]()")) if x
        ]
        if len(vals) != 3:
            raise BomError(f"row {row}: cg_mm needs 3 numbers, got {len(vals)}")
        cg = tuple(float(_num(v, "cg_mm", row)) for v in vals)
    tags = [t.lower() for t in _names(r.get("tags"))]
    it = AsmItem(
        part_number=pn, revision=str(r.get("revision", "A")), description=str(r.get("description", "")),
        kind=kind or "part", make_buy="buy" if (kind in ("buy", "consumable") or mb == "buy") else "make",
        family=r.get("family"), unit=str(r.get("unit", "ea")) if kind == "consumable" else "ea",
        consumable_basis=basis or ("each" if kind == "consumable" else None),
        mass_kg=_num(r.get("mass_kg"), "mass", row), cg_mm=cg, mesh=r.get("mesh"),
        supplier=r.get("supplier"), mpn=r.get("mpn"), unit_cost=_num(r.get("unit_cost"), "unit cost", row),
        lead_days=_num(r.get("lead_days"), "lead days", row), partner=r.get("partner"),
        location=r.get("location"), cure_min=_num(r.get("cure_min"), "cure time", row),
        torque_nm=_num(r.get("torque_nm"), "torque", row),
        fixture_for=_names(r.get("fixture_for")),
        tags=list(tags or []), draft_id=r.get("draft_id"))
    return it


def _merge_item(have: AsmItem, new: AsmItem) -> AsmItem:
    """The same part number on several rows: fill blanks, never contradict silently."""
    upd = {}
    for k, v in new.model_dump().items():
        cur = getattr(have, k)
        if cur in (None, "", [], "A", "part", "ea", "make") and v not in (None, "", [], "A", "part", "ea", "make"):
            upd[k] = v
    return have.model_copy(update=upd) if upd else have


def from_rows(rows: list[dict[str, Any]]) -> Bom:
    """An indented BOM from rows with a level (or leading dots on the part number)."""
    items: dict[str, AsmItem] = {}
    lines: list[BomLine] = []
    stack: list[tuple[int, str]] = []
    root: str | None = None
    finds: dict[str, int] = {}
    opened: set[str] = set()  # part numbers whose first occurrence has been read
    repeat: set[str] = set()  # assemblies on the stack that are a repeated occurrence
    n = 0
    for i, raw in enumerate(rows, start=2):
        r = _norm_row(raw)
        if not r.get("part_number"):
            continue
        cell = str(r["part_number"])
        lvl = _level(r.get("level"), cell, i)
        it = _item_from(r, i)
        items[it.part_number] = _merge_item(items[it.part_number], it) if it.part_number in items else it
        if lvl == 0:
            if root is not None and root != it.part_number:
                raise BomError(f"row {i}: a second level-0 item {it.part_number!r} (the product is {root!r})")
            root = it.part_number
            stack = [(0, root)]
            continue
        if root is None:
            raise BomError(f"row {i}: the first row must be the product (level 0)")
        while stack and stack[-1][0] >= lvl:
            stack.pop()
        if not stack or stack[-1][0] != lvl - 1:
            raise BomError(f"row {i}: level {lvl} has no parent at level {lvl - 1}")
        parent = stack[-1][1]
        if any(p in repeat for _, p in stack):
            # a repeated occurrence of a sub-assembly lists its children again: they are already lines
            stack.append((lvl, it.part_number))
            continue
        if it.kind == "fixture":
            # a fixture is an item the ops use, never a consumed line; its placement (x, y, z or a
            # 4x4) is where it stands in the product frame, and box_mm its size without a mesh
            pl = _placement(r, i)
            upd: dict[str, Any] = {"placement": pl} if pl is not None else {}
            if r.get("box_mm"):
                vals = [float(x) for x in re.split(r"[\s;,x]+", str(r["box_mm"]).strip()) if x]
                if len(vals) != 3:
                    raise BomError(f"row {i}: box_mm is three sizes, e.g. 1200 600 20")
                upd["box_mm"] = tuple(vals)
            if upd:
                items[it.part_number] = items[it.part_number].model_copy(update=upd)
            continue
        qty = _num(r.get("qty"), "qty", i)
        find = _num(r.get("find"), "find number", i)
        finds[parent] = int(find) if find is not None else finds.get(parent, 0) + 1
        n += 1
        unit = str(r.get("unit", "")).strip().lower() or (it.unit if it.kind == "consumable" else "ea")
        lines.append(BomLine(id=f"L{n:03d}", parent=parent, child=it.part_number, find=finds[parent],
                             qty=1.0 if qty is None else qty, unit=unit, placement=_placement(r, i),
                             ref_des=r.get("ref_des"), notes=r.get("notes")))
        if it.part_number in opened:
            repeat.add(it.part_number)
        else:
            repeat.discard(it.part_number)
            opened.add(it.part_number)
        stack.append((lvl, it.part_number))
    if root is None:
        raise BomError("the BOM has no product row (level 0)")
    return finish(Bom(root=root, items=items, lines=lines))


def finish(bom: Bom) -> Bom:
    """Items with children are assemblies; the product is an assembly; loops are refused."""
    parents = {ln.parent for ln in bom.lines}
    for pn in parents | {bom.root}:
        it = bom.items.setdefault(pn, AsmItem(part_number=pn))
        if it.kind != "assembly":
            bom.items[pn] = it.model_copy(update={"kind": "assembly", "make_buy": "make", "family": ASSEMBLY_FAMILY})
        elif not it.family:
            bom.items[pn] = it.model_copy(update={"family": ASSEMBLY_FAMILY})
    missing = {ln.child for ln in bom.lines} - set(bom.items)
    for pn in missing:
        bom.items[pn] = AsmItem(part_number=pn)
    # loops — iterative DFS with memoization to avoid exponential blowup on diamond BOMs
    _UNVISITED, _IN_PROGRESS, _DONE = 0, 1, 2
    state: dict[str, int] = {}
    stack: list[tuple[str, list, int]] = [(bom.root, [], 0)]
    while stack:
        pn, path, ci = stack[-1]
        if ci == 0:
            if state.get(pn) == _IN_PROGRESS:
                raise BomError(f"the BOM loops: {' > '.join(path + [pn])}")
            if state.get(pn) == _DONE:
                stack.pop()
                continue
            state[pn] = _IN_PROGRESS
        children = bom.children(pn)
        if ci < len(children):
            stack[-1] = (pn, path, ci + 1)
            child = children[ci].child
            if state.get(child) != _DONE:
                stack.append((child, path + [pn], 0))
        else:
            state[pn] = _DONE
            stack.pop()
    for ln in bom.lines:
        if not math.isfinite(ln.qty):
            raise BomError(f"line {ln.id} ({ln.parent} > {ln.child}): quantity must be a finite number")
        if ln.qty <= 0:
            raise BomError(f"line {ln.id} ({ln.parent} > {ln.child}): quantity must be above zero")
        it = bom.items[ln.child]
        if it.kind == "consumable":
            basis = it.consumable_basis or "each"
            if ln.unit not in UNITS[basis]:
                raise BomError(f"line {ln.id}: consumable {ln.child} is kitted by {basis}; unit {ln.unit!r} "
                               f"is not one of {', '.join(UNITS[basis])}")
        elif ln.unit != "ea":
            raise BomError(f"line {ln.id}: {ln.child} is counted in ea, not {ln.unit!r}")
        elif abs(ln.qty - round(ln.qty)) > 1e-9:
            raise BomError(f"line {ln.id}: {ln.child} is counted in whole pieces, not {ln.qty:g}")
    return bom


def from_json(data: Any) -> Bom:
    if isinstance(data, list):
        return from_rows(data)
    if not isinstance(data, dict):
        raise BomError("BOM JSON is an object or a list of rows")
    if "lines" in data and "items" in data:
        raw_items = data["items"]
        items: dict[str, AsmItem] = {}
        for i, r in enumerate(raw_items.values() if isinstance(raw_items, dict) else raw_items, start=1):
            it = _item_from(_norm_row(r) | ({"kind": r["kind"]} if "kind" in r else {}), i)
            items[it.part_number] = it
        lines = []
        for i, r in enumerate(data["lines"], start=1):
            nr = _norm_row(r)
            parent, child = r.get("parent"), r.get("child") or nr.get("part_number")
            if not parent or not child:
                raise BomError(f"line {i}: needs parent and child")
            _qty = float(nr.get("qty", 1))
            if not math.isfinite(_qty):
                raise BomError(f"line {i}: qty must be a finite number")
            lines.append(BomLine(id=r.get("id") or f"L{i:03d}", parent=str(parent), child=str(child),
                                 find=int(nr.get("find") or i), qty=_qty,
                                 unit=str(nr.get("unit", "ea")).strip().lower(), placement=_placement(nr, i),
                                 ref_des=nr.get("ref_des"), notes=nr.get("notes")))
        root = data.get("root")
        if not root:
            candidates = sorted({ln.parent for ln in lines} - {ln.child for ln in lines})
            if len(candidates) == 1:
                root = candidates[0]
            elif not candidates:
                raise BomError("BOM JSON needs a root")
            else:
                raise BomError(
                    f"BOM JSON needs an explicit root: ambiguous candidates {candidates}"
                )
        return finish(Bom(root=str(root), items=items, lines=lines))
    if "part_number" in data:
        rows: list[dict] = []

        def walk(node: dict, lvl: int) -> None:
            rows.append({**{k: v for k, v in node.items() if k != "children"}, "level": lvl})
            for c in node.get("children", []):
                walk(c, lvl + 1)

        walk(data, 0)
        return from_rows(rows)
    raise BomError("BOM JSON: {root, items, lines}, a nested {part_number, children} or a list of rows")


def from_csv_text(text: str) -> Bom:
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return from_rows(list(csv.DictReader(io.StringIO(text), dialect=dialect)))


def from_xlsx(data: bytes) -> Bom:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        if not wb.worksheets:
            raise BomError("empty workbook: no worksheets")
        ws = wb.worksheets[0]
        it = ws.iter_rows(values_only=True)
        first = next(it, None)
        if first is None:
            raise BomError("empty workbook: no rows")
        header = [str(h or "") for h in first]
        rows = [dict(zip(header, r)) for r in it if any(c not in (None, "") for c in r)]
        return from_rows(rows)
    finally:
        wb.close()


def load_bom(data: bytes, filename: str) -> Bom:
    suf = Path(filename).suffix.lower()
    if suf == ".json":
        return from_json(json.loads(data.decode("utf-8-sig")))
    if suf in (".xlsx", ".xlsm"):
        return from_xlsx(data)
    if suf in (".csv", ".tsv", ".txt"):
        return from_csv_text(data.decode("utf-8-sig"))
    raise BomError(f"{filename}: a BOM is .csv, .xlsx or .json")


def to_rows(bom: Bom) -> list[dict]:
    """The indented BOM as rows (level, find, part number ...), depth first."""
    out = [{"level": 0, "find": "", "part_number": bom.root, "description": bom.items[bom.root].description,
            "qty": 1, "unit": "ea", "kind": "assembly", "line": ""}]

    def walk(pn: str, lvl: int, seen: tuple[str, ...]) -> None:
        for ln in bom.children(pn):
            it = bom.items[ln.child]
            out.append({"level": lvl, "find": ln.find, "part_number": ln.child, "description": it.description,
                        "qty": ln.qty, "unit": ln.unit, "kind": it.kind, "line": ln.id, "phantom": ln.phantom,
                        "origin": ln.origin})
            if it.kind == "assembly" and ln.child not in seen:
                walk(ln.child, lvl + 1, seen + (ln.child,))

    walk(bom.root, 1, (bom.root,))
    return out


# ---------------------------------------------------------------- build sequence

FABRICATION_KINDS = ("cut", "fabricate", "make", "machine")

#: sequence step kind -> work-centre kind
STEP_KINDS = {
    "place": "bench", "fit": "bench", "assemble": "bench", "fasten": "bench", "bend": "bench", "bench": "bench",
    "join": "bond", "bond": "bond", "glue": "bond", "laminate": "bond",
    "cure": "cure", "paint": "paint", "finish": "paint",
    "install": "kit_out", "kit": "kit_out", "kit_out": "kit_out", "wire": "kit_out", "kit-out": "kit_out",
    "test": "test", "function": "test", "inspect": "inspect", "weigh": "inspect",
    "flip": "flip", "rotate": "flip", "turn": "flip",
}


def sequence_meta(data: bytes | str | dict) -> dict:
    """The top level of a v3 sequence: ``schema``, ``tolerances`` and ``allow_overlap`` (empty
    for a plain list of steps)."""
    if isinstance(data, (bytes, str)):
        data = json.loads(data.decode("utf-8-sig") if isinstance(data, bytes) else data)
    if not isinstance(data, dict):
        return {}
    out: dict = {}
    if data.get("schema"):
        out["schema"] = str(data["schema"])
    if data.get("process_pack"):
        out["process_pack"] = str(data["process_pack"]).strip()
    tol = data.get("tolerances") or {}
    if not isinstance(tol, dict):
        raise BomError("tolerances is an object of numbers (interference_mm, path_step_mm, path_clearance_mm)")
    out["tolerances"] = {k: float(v) for k, v in tol.items()
                         if k in ("interference_mm", "path_step_mm", "path_clearance_mm") and v is not None}
    allow = data.get("allow_overlap") or []
    for a in allow:
        if not isinstance(a, dict) or not a.get("a") or not a.get("b") or not str(a.get("reason", "")).strip():
            raise BomError("allow_overlap entries are {a, b, reason}: a known overlap needs its reason")
    out["allow_overlap"] = [{"a": str(a["a"]), "b": str(a["b"]), "reason": str(a["reason"]).strip()} for a in allow]
    return out


def load_sequence(data: bytes | str | dict) -> list[dict]:
    if isinstance(data, (bytes, str)):
        data = json.loads(data.decode("utf-8-sig") if isinstance(data, bytes) else data)
    steps = data.get("steps") if isinstance(data, dict) else data
    if not isinstance(steps, list) or not steps:
        raise BomError("a build sequence is {\"steps\": [...]} with at least one step")
    out = []
    for i, s in enumerate(steps, start=1):
        if not isinstance(s, dict) or not str(s.get("title", "")).strip():
            raise BomError(f"step {i}: needs a title")
        parts = s.get("parts", [])
        if not isinstance(parts, list):
            raise BomError(f"step {i}: parts is a list")
        out.append({**s, "parts": [str(p) for p in parts]})
    return out


# ---------------------------------------------------------------- assembly STEP placements

def placements_from_step(path: str | Path) -> dict[str, list[tuple[str, list[float]]]]:
    """``{parent name: [(child name, 4x4 row-major placement), ...]}`` in file order, read from
    an assembly STEP's product tree (OCP XCAF). Names are the product names in the file;
    millimetres."""
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPCAFControl import STEPCAFControl_Reader
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name
    from OCP.TDF import TDF_Label, TDF_LabelSequence
    from OCP.TDocStd import TDocStd_Document
    from OCP.XCAFDoc import XCAFDoc_DocumentTool

    doc = TDocStd_Document(TCollection_ExtendedString("XmlOcaf"))
    rd = STEPCAFControl_Reader()
    rd.SetNameMode(True)
    if rd.ReadFile(str(path)) != IFSelect_RetDone or not rd.Transfer(doc):
        raise BomError(f"{Path(path).name}: not a readable STEP file")
    st = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())

    def name(lab: TDF_Label) -> str:
        attr = TDataStd_Name()
        if lab.FindAttribute(TDataStd_Name.GetID_s(), attr):
            return attr.Get().ToExtString().strip()
        return ""

    out: dict[str, list[tuple[str, list[float]]]] = {}
    seen: set[str] = set()

    def walk(lab: TDF_Label) -> None:
        pname = name(lab)
        if pname in seen:
            return
        seen.add(pname)
        comps = TDF_LabelSequence()
        st.GetComponents_s(lab, comps, False)
        for i in range(1, comps.Length() + 1):
            c = comps.Value(i)
            ref = TDF_Label()
            if not st.GetReferredShape_s(c, ref):
                continue
            trsf = st.GetLocation_s(c).Transformation()
            m = [trsf.Value(r, k) for r in range(1, 4) for k in range(1, 5)] + [0.0, 0.0, 0.0, 1.0]
            out.setdefault(pname, []).append((name(ref), m))
            if st.IsAssembly_s(ref):
                walk(ref)

    roots = TDF_LabelSequence()
    st.GetFreeShapes(roots)
    for i in range(1, roots.Length() + 1):
        walk(roots.Value(i))
    return out


def apply_placements(bom: Bom, places: dict[str, list[tuple[str, list[float]]]]) -> tuple[int, list[str]]:
    """Set each BOM line's placement from the STEP tree: the n-th occurrence of child under
    parent takes the n-th placement of that pair. Returns (lines placed, notes)."""
    placed, notes = 0, []
    used: dict[tuple[str, str], int] = {}
    by_desc = {it.description.strip().lower(): pn for pn, it in bom.items.items() if it.description}
    def pn_of(name: str) -> str:
        return name if name in bom.items else by_desc.get(name.strip().lower(), name)
    pairs: dict[tuple[str, str], list[list[float]]] = {}
    for parent, kids in places.items():
        for child, m in kids:
            pairs.setdefault((pn_of(parent), pn_of(child)), []).append(m)
    for ln in sorted(bom.lines, key=lambda x: x.id):
        key = (ln.parent, ln.child)
        got = pairs.get(key) or []
        k = used.get(key, 0)
        if k < len(got):
            ln.placement = got[k]
            used[key] = k + 1
            placed += 1
    unplaced = [ln.id for ln in bom.lines if ln.placement is None and bom.items[ln.child].kind != "consumable"]
    if unplaced:
        notes.append(f"{len(unplaced)} line(s) have no placement in the assembly STEP: {', '.join(unplaced[:8])}"
                     + (" ..." if len(unplaced) > 8 else ""))
    return placed, notes
