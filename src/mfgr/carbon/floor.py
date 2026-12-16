"""What a release puts on the shop floor in Carbon, worked out from the approved draft.

Pure (no Carbon access): both backends write this view and the read-back diff checks
Carbon against it, so the DB and HTTP backends stay at parity.

Per operation of the make method:

* **Setup sheet** (``methodOperation.workInstruction``): the setup and its workholding, the
  features cut in it, the checks made at the operation (balloon numbers from the drawing),
  the tools, and notes. Written as Markdown over the API (Carbon converts it to its rich
  text) and as the same rich text by the DB backend; compared as plain text.
* **Tools** (``methodOperationTool``): the tools the routing's time model loads for the
  operation (:func:`mfgr.routing.physics.feature_tools`), each mapped to a Carbon Tool item
  through the shop's tool table or the Carbon mapping. A tool that is not mapped is not
  written; one ``tools:`` flag names them.
* **Steps** (``methodOperationStep``): a ``Setup`` step on each machining operation, with the
  setup picture as its slide, and one step per characteristic checked at an in-house
  operation (``Measurement`` with its limits, or ``Checkbox`` for a go/no-go check).

The inspection plan's characteristics are labelled with the drawing's balloon numbers
(:func:`char_labels`), described in the engineer's wording (``Characteristic.label``) and
typed ``Checkbox`` for go/no-go, thread and visual checks (Carbon has no "Attribute" type).

Nothing here is stored on the draft: the approved content (features, operations,
characteristics, drawing balloons) is the source, so the approval covers it.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mfgr.model import Characteristic, Draft, Operation, ShopConfig, Vec3

log = logging.getLogger(__name__)

# ---------------------------------------------------------------- shared with the web viewer

SETUP_COLORS = ["#2f7fd8", "#d9822b", "#2aa876", "#9b5de5", "#d6457a", "#1aa3b8"]  # web/src/setups.ts
MODEL_COLOR = "#c3cad2"  # the viewer's --model token

KIND_LABEL = {
    "through_hole": "Through hole", "blind_hole": "Blind hole", "threaded_hole": "Threaded hole",
    "counterbore": "Counterbore", "pocket": "Pocket", "slot": "Slot", "step": "Step", "planar_face": "Planar face",
    "outer_profile": "Outer profile", "turned_diameter": "Turned diameter", "chamfer": "Chamfer", "fillet": "Fillet",
    "bend": "Bend", "gusset": "Gusset", "weld": "Weld", "plate": "Plate",
}

MACHINING_KINDS = {"mill_3ax", "mill_5ax", "lathe"}
INSPECTION_KINDS = {"inspect", "cmm"}  # Inspection operations: the plan is linked, no check steps

TOOLS_FLAG = "tools:"
SETUP_IMAGE_FLAG = "setup images:"
BALLOON_FLAG = "balloons:"
TRAVELER_FLAG = "traveler:"
FAI_FLAG = "AS9102:"


def axis_name(a: Vec3) -> str:
    """'+Z', '-X', ...: the principal direction of a vector (setups.ts ``axisName``)."""
    comps = [("X", a.x), ("Y", a.y), ("Z", a.z)]
    best = comps[0]
    for c in comps[1:]:
        if abs(c[1]) > abs(best[1]):
            best = c
    return f"{'-' if best[1] < 0 else '+'}{best[0]}"


@dataclass
class SetupGroup:
    idx: int
    axis: Vec3
    label: str
    seqs: list[int] = field(default_factory=list)
    faces: list[int] = field(default_factory=list)

    @property
    def color(self) -> str:
        return SETUP_COLORS[self.idx % len(SETUP_COLORS)]


def machining_setups(d: Draft) -> list[SetupGroup]:
    """Ops grouped by the principal direction their features are reached from, in routing
    order: the same grouping and colours as the review page's viewer (setups.ts)."""
    by_id = {f.id: f for f in d.geometry.features}
    groups: list[SetupGroup] = []
    for op in d.routing.operations:
        axes = [by_id[f].axis for f in op.feature_ids if f in by_id and by_id[f].axis is not None]
        if not axes:
            continue
        tally: dict[str, list] = {}
        for a in axes:
            k = axis_name(a)
            t = tally.setdefault(k, [0, a])
            t[0] += 1
        label, (_, best) = sorted(tally.items(), key=lambda kv: -kv[1][0])[0]  # stable: first seen wins ties
        g = next((x for x in groups if x.label == label), None)
        if g is None:
            g = SetupGroup(len(groups), best, label)
            groups.append(g)
        g.seqs.append(op.seq)
        for fid in op.feature_ids:
            for face in (by_id[fid].face_ids if fid in by_id else []):
                if face not in g.faces:
                    g.faces.append(face)
    return groups


# ---------------------------------------------------------------- characteristics

ATTRIBUTE_GAUGES = {"thread gauge", "radius gauge", "fillet weld gauge", "visual", "go/no-go", "go/no-go gauge",
                    "plug gauge", "ring gauge"}
ATTRIBUTE_KINDS = {"thread", "weld", "visual"}


def char_labels(d: Draft) -> dict[str, str]:
    """characteristic id -> its label in Carbon: the balloon number on the drawing (the
    traveler's and AS9102's number), or the id when the drawing has no balloon for it."""
    from mfgr.exports._common import char_number

    return char_number(d)


def balloon_flags(d: Draft) -> list[str]:
    labels = char_labels(d)
    missing = [c.id for c in d.inspection.characteristics if labels.get(c.id) == c.id]
    if not missing:
        return []
    return [f"{BALLOON_FLAG} {', '.join(missing)} have no balloon on the drawing; labelled with their id in Carbon"]


def is_attribute(c: Characteristic) -> bool:
    """A go/no-go check (thread gauge, radius or weld leaf gauge, visual): pass/fail, no value."""
    return (c.gauge or "").strip().lower() in ATTRIBUTE_GAUGES or (c.kind or "") in ATTRIBUTE_KINDS


def feature_type(c: Characteristic) -> str:
    """Carbon's characteristic type: Checkbox (pass/fail) for an attribute check, else Measurement."""
    return "Checkbox" if is_attribute(c) else "Measurement"


def feature_description(c: Characteristic) -> str:
    """What the inspector reads: the engineer's wording (``Characteristic.label``)."""
    return (c.label or "").strip() or c.description


def _num(x: float) -> str:
    from mfgr.carbon.http_backend import fmt_num

    return fmt_num(round(float(x), 6))


def limits(c: Characteristic) -> tuple[float, float]:
    return round(c.nominal - c.minus, 6), round(c.nominal + c.plus, 6)


def sampling_text(c: Characteristic) -> str:
    s = c.sampling
    if s.kind == "all":
        return "every part"
    if s.kind == "first_last":
        return "first and last part" if (s.n or 2) == 2 else f"first {s.n} parts"
    if s.kind == "every_n":
        return f"1 in {s.n or 1}"
    return f"AQL {s.aql:g}" if s.aql else "AQL"


SUPPORTED_UNITS = ("mm", "deg", "kg", "ea")


def check_text(c: Characteristic, label: str) -> str:
    if c.unit not in SUPPORTED_UNITS:
        raise ValueError(f"unsupported characteristic unit {c.unit!r} on {c.id}")
    gauge = (c.gauge or "").strip()
    gauge_part = f", {gauge}" if gauge else ""
    if is_attribute(c):
        req = f"pass/fail{gauge_part}"
    else:
        lo, hi = limits(c)
        req = f"{_num(lo)} to {_num(hi)} {c.unit}{gauge_part}"
    crit = ", CRITICAL" if c.critical else ""
    return f"Balloon {label}: {feature_description(c)} ({req}, {sampling_text(c)}{crit})"


# ---------------------------------------------------------------- tools

_TOOL_NAMES = {"spot": "Spot drill", "rough_em": "Roughing end mill", "finish_em": "Finishing end mill",
               "face_mill": "Face mill", "chamfer_mill": "Chamfer mill", "ball_em": "Ball end mill",
               "turn_rough": "Turning tool, roughing", "turn_finish": "Turning tool, finishing"}
_SIZED = {"drill": "Drill", "tap": "Tap", "cbore": "Counterbore", "em": "End mill"}


def parse_tool(key: str) -> tuple[str, float | None]:
    """('drill', 6.8) from 'drill_6.80'; ('spot', None) from 'spot'."""
    kind, _, size = key.partition("_")
    if kind in _SIZED and size:
        try:
            return kind, float(size)
        except ValueError:
            log.warning("tool key %r: size %r is not a number; the tool is named without a size", key, size)
    return key, None


def tool_name(key: str) -> str:
    kind, dia = parse_tool(key)
    if kind in _SIZED and dia is not None:
        return f"{_SIZED[kind]} {'M' if kind == 'tap' else 'Ø'}{dia:g}"
    return _TOOL_NAMES.get(key, key)


def tool_item(key: str, shop: ShopConfig | None, mapping: Any) -> str | None:
    """The readable id of the Carbon Tool item for a tool key: the mapping by key, else the
    shop tool of the same kind and diameter (its ``carbon_item``, or the mapping by its id)."""
    tools = dict(getattr(mapping, "tools", None) or {})
    if tools.get(key):
        return tools[key]
    kind, dia = parse_tool(key)
    for row in (shop.tools if shop else []):
        if row.kind != kind:
            continue
        if dia is not None and (row.diameter_mm is None or abs(float(row.diameter_mm) - dia) > 0.005):
            continue  # sized tools match on diameter; the others (face mill, spot, ...) on kind
        return tools.get(row.id) or row.carbon_item
    return None


def _planned(d: Draft, shop: ShopConfig | None) -> dict[int, tuple[Any, Any]] | None:
    """The routing planner's own ops for this draft, matched to the draft's ops by work center
    and features: seq -> (PlannedOp, OpTimes). Returns ``None`` if the planner fails (caller
    emits a planner-failed flag), or ``{}`` when ``shop`` is None."""
    if shop is None:
        return {}
    try:
        from mfgr.routing.draft import _plan

        _, timed = _plan(d.part, d.geometry, shop)
    except (ImportError, AttributeError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        log.warning("routing planner failed while resolving floor tools: %s", exc, exc_info=True)
        return None
    pool = [(po, t) for po, t, _ in timed]
    out: dict[int, tuple[Any, Any]] = {}
    for op in sorted(d.routing.operations, key=lambda o: o.seq):
        for i, (po, t) in enumerate(pool):
            if po.wc.id == op.work_center_id and set(po.feature_ids) == set(op.feature_ids):
                out[op.seq] = (po, t)
                pool.pop(i)
                break
    return out


def op_tools(d: Draft, shop: ShopConfig | None,
             planned: dict[int, tuple[Any, Any]] | None) -> tuple[dict[int, list[str]], list[int]]:
    """seq -> tool keys for each machining op, and the seqs whose stock-removal tools could not
    be recovered (the routing was changed after drafting: tools from its features only)."""
    from mfgr.routing.physics import feature_tools

    kinds = {wc.id: wc.kind for wc in (shop.work_centers if shop else [])}
    by_id = {f.id: f for f in d.geometry.features}
    out: dict[int, list[str]] = {}
    partial: list[int] = []
    planned_map = planned or {}
    for op in d.routing.operations:
        kind = kinds.get(op.work_center_id)
        if kind not in MACHINING_KINDS:
            continue
        if op.seq in planned_map and planned_map[op.seq][1].tools:
            out[op.seq] = list(planned_map[op.seq][1].tools)
            continue
        keys: set[str] = set()
        for fid in op.feature_ids:
            if fid in by_id:
                keys |= feature_tools(d.geometry, by_id[fid], kind == "lathe")
        out[op.seq] = sorted(keys)
        if planned is not None and op.seq not in planned_map:
            partial.append(op.seq)
    return out, partial


# ---------------------------------------------------------------- rich text

Block = tuple[str, str]  # ("h", text) heading, ("p", text) paragraph, ("li", text) bullet

_MD_SPECIAL = re.compile(r"([\\`*_\[\]<>#|~])")


def md_escape(s: str) -> str:
    return _MD_SPECIAL.sub(r"\\\1", s)


def to_markdown(blocks: list[Block]) -> str:
    out: list[str] = []
    prev = None
    for kind, text in blocks:
        if out and not (kind == "li" and prev == "li"):
            out.append("")
        out.append({"h": "### ", "p": "", "li": "- "}[kind] + md_escape(text))
        prev = kind
    return "\n".join(out)


def _text(s: str) -> list[dict]:
    return [{"type": "text", "text": s}] if s else []


def to_tiptap(blocks: list[Block]) -> dict:
    """The same sheet as Carbon's rich text (the editor's document JSON)."""
    content: list[dict] = []
    for kind, text in blocks:
        if kind == "h":
            content.append({"type": "heading", "attrs": {"level": 3}, "content": _text(text)})
        elif kind == "p":
            content.append({"type": "paragraph", "content": _text(text)})
        else:
            item = {"type": "listItem", "content": [{"type": "paragraph", "content": _text(text)}]}
            if content and content[-1]["type"] == "bulletList":
                content[-1]["content"].append(item)
            else:
                content.append({"type": "bulletList", "content": [item]})
    return {"type": "doc", "content": content} if content else {}


def doc_text(doc: Any) -> str:
    """Plain text of a rich-text document (Carbon's JSON, or a string), whitespace-normalised:
    how a work instruction or step description is compared on read-back."""
    if isinstance(doc, str):
        try:
            doc = json.loads(doc)
        except ValueError:
            return " ".join(doc.split())
    parts: list[str] = []

    def walk(n: Any) -> None:
        if isinstance(n, dict):
            if n.get("type") == "text":
                parts.append(str(n.get("text") or ""))
            for c in n.get("content") or []:
                walk(c)
            if n.get("type") in ("paragraph", "heading", "listItem", "hardBreak"):
                parts.append(" ")
        elif isinstance(n, list):
            for c in n:
                walk(c)

    walk(doc)
    return " ".join("".join(parts).split())


def blocks_text(blocks: list[Block]) -> str:
    return " ".join(" ".join(t for _, t in blocks).split())


def paragraph_doc(text: str) -> dict:
    return to_tiptap([("p", text)])


# ---------------------------------------------------------------- the view


@dataclass
class Step:
    name: str
    type: str  # Carbon procedureStepType
    description: str
    sort: int
    min: float | None = None
    max: float | None = None
    image: str | None = None  # item file name of the slide picture
    caption: str | None = None


@dataclass
class OpFloor:
    seq: int
    blocks: list[Block]
    tools: dict[str, str | None]  # tool key -> Carbon readable id (None: unmapped)
    steps: list[Step]
    image: str | None = None  # setup picture item file name
    setup: SetupGroup | None = None

    @property
    def markdown(self) -> str:
        return to_markdown(self.blocks)

    @property
    def text(self) -> str:
        return blocks_text(self.blocks)


@dataclass
class FloorView:
    ops: dict[int, OpFloor]
    labels: dict[str, str]
    flags: list[str]
    files: dict[str, str]  # extra item file name -> kind ("setup", "traveler", "fai")
    traveler_ok: bool
    fai_ok: bool


def _feature_size(f) -> str:
    p = f.params
    g = lambda *ks: next((p[k] for k in ks if p.get(k)), None)  # noqa: E731
    k = f.kind.value
    if k in ("through_hole", "blind_hole", "counterbore"):
        d = g("diameter")
        s = f"Ø{d:g}" if d else ""
        if k == "blind_hole" and g("depth"):
            s += f" x {g('depth'):g} deep"
        if k == "counterbore" and g("cbore_diameter", "counterbore_diameter"):
            s += f", c'bore Ø{g('cbore_diameter', 'counterbore_diameter'):g}"
        return s
    if k == "threaded_hole":
        d, pt = g("diameter"), g("pitch", "thread_pitch")
        return (f"M{d:g}" + (f"x{pt:g}" if pt else "")) if d else ""
    if k in ("pocket", "slot", "step"):
        dims = [x for x in (g("length"), g("width"), g("depth", "height")) if x]
        return " x ".join(f"{x:g}" for x in dims)
    if k == "turned_diameter":
        d = g("diameter")
        return f"Ø{d:g}" + (f" x {g('length'):g}" if g("length") else "") if d else ""
    if k == "fillet":
        return f"R{g('radius'):g}" if g("radius") else ""
    if k == "chamfer":
        return f"{g('size', 'length', 'distance'):g}" if g("size", "length", "distance") else ""
    return ""


def _features_cut(d: Draft, op: Operation) -> list[str]:
    by_id = {f.id: f for f in d.geometry.features}
    counts: dict[str, int] = {}
    for fid in op.feature_ids:
        f = by_id.get(fid)
        if f is None:
            continue
        text = (KIND_LABEL.get(f.kind.value, f.kind.value) + " " + _feature_size(f)).strip()
        counts[text] = counts.get(text, 0) + 1
    return [(f"{n}X " if n > 1 else "") + t for t, n in counts.items()]


_HOLD = re.compile(r"op \d+(?: \(flip\))?, ([^:]+):")


def workholding(op: Operation, planned: tuple[Any, Any] | None) -> str | None:
    if planned is not None and planned[0].ctx.get("workholding"):
        return str(planned[0].ctx["workholding"])
    m = _HOLD.search(op.description)
    return m.group(1).strip() if m else None


def checks_at(d: Draft, op: Operation) -> list[Characteristic]:
    ids = set(op.inspection_characteristic_ids)
    pos = {id(c): i for i, c in enumerate(d.inspection.characteristics)}
    out = [c for c in d.inspection.characteristics if c.operation_seq == op.seq or c.id in ids]
    return sorted(out, key=lambda c: (not c.critical, pos[id(c)]))


def _safe_stem(s: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", s)
    s = re.sub(r"\.{2,}", "-", s)
    s = s.strip(".-")
    return s or "part"


def file_base(d: Draft) -> str:
    return f"{_safe_stem(str(d.part.part_number or ''))}_rev{_safe_stem(str(d.part.revision or ''))}"


def setup_image_name(d: Draft, seq: int) -> str:
    return f"{file_base(d)}_op{seq}_setup.png"


def traveler_name(d: Draft) -> str:
    return f"{file_base(d)}_traveler.pdf"


def fai_name(d: Draft) -> str:
    return f"{file_base(d)}_AS9102.xlsx"


_VIEWS: dict[str, FloorView] = {}


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _key(d: Draft, shop: ShopConfig | None, mapping: Any) -> str:
    """What the view depends on, including the drawing review (a sheet passes review later
    without the draft changing, and the AS9102 forms then go with it)."""
    from mfgr.carbon.mapping import content_hash, drawing_review

    glb = d.geometry.glb_path
    glb_meta = None
    if glb and Path(glb).is_file():
        glb_path = Path(glb)
        st = glb_path.stat()
        glb_meta = [glb, st.st_size, st.st_mtime_ns, _file_sha256(glb_path)]
    body = [content_hash(d), d.approved_by, d.approved_at, d.approval_sha256, d.status.value,
            d.drawing.model_dump(mode="json"), d.part.notes,
            shop.model_dump(mode="json") if shop else None,
            mapping.model_dump(mode="json") if hasattr(mapping, "model_dump") else None,
            glb_meta, drawing_review(d)[0]]
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def floor_view(d: Draft, shop: ShopConfig | None, mapping: Any = None) -> FloorView:
    """Everything a release writes for the shop floor, from the approved draft."""
    key = _key(d, shop, mapping)
    if key in _VIEWS:
        return copy.deepcopy(_VIEWS[key])
    from mfgr.carbon.mapping import drawing_review
    from mfgr.model import approval_problems

    labels = char_labels(d)
    flags = balloon_flags(d)
    planned = _planned(d, shop)
    planned_map = planned or {}
    tools_by_op, partial = op_tools(d, shop, planned)
    kinds = {wc.id: wc.kind for wc in (shop.work_centers if shop else [])}
    groups = machining_setups(d)
    group_of = {s: g for g in groups for s in g.seqs}
    glb = d.geometry.glb_path
    have_glb = bool(glb and Path(glb).is_file())
    files: dict[str, str] = {}
    ops: dict[int, OpFloor] = {}
    machining = [o for o in sorted(d.routing.operations, key=lambda o: o.seq) if kinds.get(o.work_center_id)
                 in MACHINING_KINDS]
    machining_pos = {id(o): n for n, o in enumerate(machining, 1)}
    first_machining = machining[0] if machining else None
    no_image: list[int] = []
    for op in sorted(d.routing.operations, key=lambda o: o.seq):
        kind = kinds.get(op.work_center_id)
        blocks: list[Block] = []
        steps: list[Step] = []
        g = group_of.get(op.seq)
        image = None
        tools = {k: tool_item(k, shop, mapping) for k in tools_by_op.get(op.seq, [])}
        if kind in MACHINING_KINDS:
            hold = workholding(op, planned_map.get(op.seq))
            blocks.append(("h", f"Setup sheet, op {op.seq}"))
            n = machining_pos[id(op)]
            where = f"Setup {n} of {len(machining)}"
            if g is not None:
                where += f", part seen from {g.label}"
            blocks.append(("p", where + f". Workholding: {hold or 'see the operation description'}."))
            if g is not None and g.faces:
                if have_glb:
                    image = setup_image_name(d, op.seq)
                    files[image] = "setup"
                else:
                    no_image.append(op.seq)
            caption = (f"Setup {n}, seen from {g.label}: this setup's features in colour" if g is not None
                       else f"Setup {n}")
            steps.append(Step(name=f"Setup {n}: {hold or 'see the setup sheet'}", type="Task",
                              description=f"Load the part ({hold or 'workholding per the setup sheet'}). "
                                          "Check the setup against the picture before the first cut.",
                              sort=1, image=image, caption=caption if image else None))
        feats = _features_cut(d, op)
        if feats:
            blocks.append(("h", "Features cut in this setup" if kind in MACHINING_KINDS else "Features"))
            blocks += [("li", t) for t in feats]
        checks = checks_at(d, op)
        if checks:
            blocks.append(("h", "Checks at this op"))
            blocks += [("li", check_text(c, labels[c.id])) for c in checks]
            if kind not in INSPECTION_KINDS and kinds.get(op.work_center_id) != "outside":
                for i, c in enumerate(checks, start=2):
                    lo, hi = (None, None) if is_attribute(c) else limits(c)
                    steps.append(Step(
                        name=f"{labels[c.id]} {feature_description(c)}"[:200], type=feature_type(c),
                        description=check_text(c, labels[c.id]), sort=i, min=lo, max=hi))
        if tools:
            blocks.append(("h", "Tools"))
            blocks += [("li", f"{tool_name(k)}: " + (r if r else "not mapped to a Carbon tool item"))
                       for k, r in tools.items()]
        notes: list[str] = []
        if kind in MACHINING_KINDS:
            if op is first_machining:
                gs = d.geometry
                notes.append(f"Stock: {gs.stock.value.replace('_', ' ')} "
                             + " x ".join(f"{x:g}" for x in gs.stock_size_mm) + f" mm, {d.part.material or 'material not set'}")
            notes += list(d.part.notes)
            if planned is None or op.seq in partial:
                notes.append("Tool list from the features only: stock-removal tools are not listed")
            if image:
                notes.append(f"Setup picture: {image} on the item's Files tab, and on the Setup step")
        if notes:
            blocks.append(("h", "Notes"))
            blocks += [("li", t) for t in notes]
        if len(blocks) <= 1 and not steps:  # nothing beyond a heading: leave Carbon's empty instruction
            blocks = []
        ops[op.seq] = OpFloor(op.seq, blocks, tools, steps, image, g)

    unmapped: dict[str, list[int]] = {}
    for o in ops.values():
        for k, r in o.tools.items():
            if not r:
                unmapped.setdefault(k, []).append(o.seq)
    if unmapped:
        flags.append(f"{TOOLS_FLAG} not mapped to a Carbon tool item, so not on the operation's tool list: "
                     + "; ".join(f"{tool_name(k)} ({'ops' if len(s) > 1 else 'op'} {', '.join(map(str, s))})"
                                 for k, s in sorted(unmapped.items()))
                     + ". Map them on the Shop page (Tools) or in the Carbon mapping")
    if planned is None:
        flags.append(f"{TOOLS_FLAG} routing planner failed; machining operation tool lists come from the "
                     "features only (face mill and roughing tools for stock removal not listed)")
    elif partial:
        flags.append(f"{TOOLS_FLAG} ops {', '.join(map(str, partial))} were changed after drafting; their tool "
                     "lists come from the features only (face mill and roughing tools for stock removal not listed)")
    if no_image:
        flags.append(f"{SETUP_IMAGE_FLAG} no model tessellation on this machine; the Setup steps of ops "
                     f"{', '.join(map(str, no_image))} have no picture")
    approved = not approval_problems(d)
    drawing_ok = drawing_review(d)[0]
    if approved:
        files[traveler_name(d)] = "traveler"
    else:
        flags.append(f"{TRAVELER_FLAG} not attached, the draft has no valid approval")
    fai_ok = approved and drawing_ok
    if fai_ok:
        files[fai_name(d)] = "fai"
    else:
        flags.append(f"{FAI_FLAG} Forms 1-3 not attached: "
                     + ("the drawing is not attached, and their numbers are its balloons" if approved
                        else "the draft has no valid approval"))
    view = FloorView(ops, labels, flags, files, approved, fai_ok)
    if len(_VIEWS) > 64:
        _VIEWS.clear()
    _VIEWS[key] = view
    return copy.deepcopy(view)


# ---------------------------------------------------------------- files


def _normalize_xlsx(path: Path, stamp: str) -> None:
    """Make an openpyxl workbook byte-stable: fixed zip entry times and document dates."""
    import zipfile

    stamp = re.sub(r"\.\d+", "", stamp or "2000-01-01T00:00:00Z")
    if not stamp.endswith("Z") and "+" not in stamp[10:]:
        stamp += "Z"
    stamp = stamp.replace("+00:00", "Z")
    with zipfile.ZipFile(path) as z:
        entries = [(i.filename, z.read(i.filename)) for i in z.infolist()]
    fd, tmp_str = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    os.close(fd)
    tmp = Path(tmp_str)
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in sorted(entries, key=lambda e: e[0] != "[Content_Types].xml"):
                if name == "docProps/core.xml":
                    data = re.sub(rb"(<dcterms:(?:created|modified)[^>]*>)[^<]*(</dcterms)",
                                  lambda m: m.group(1) + stamp.encode() + m.group(2), data)
                info = zipfile.ZipInfo(name, date_time=(2000, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o600 << 16
                z.writestr(info, data)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def floor_files(d: Draft, shop: ShopConfig | None, mapping: Any = None,
                out_dir: str | Path | None = None) -> dict[str, str]:
    """Write the item files the view names (setup pictures, traveler, AS9102 forms) and return
    {file name: local path}. Byte-stable for the same draft, so a re-release uploads nothing."""
    view = floor_view(d, shop, mapping)
    if not view.files:
        return {}
    root = Path(out_dir) if out_dir else Path(tempfile.gettempdir()) / "mfgr-floor" / _key(d, shop, mapping)[:20]
    root.mkdir(parents=True, exist_ok=True)
    root_resolved = root.resolve()
    out: dict[str, str] = {}
    from mfgr.exports._common import PrintInfo

    printed = PrintInfo(printed_by="Carbon release", printed_at=d.approved_at)
    for name, kind in view.files.items():
        if not name or Path(name).name != name or "/" in name or "\\" in name or ".." in name or ":" in name:
            raise ValueError(f"unsafe floor file name {name!r}")
        p = (root_resolved / name).resolve()
        if not p.is_relative_to(root_resolved):
            raise ValueError(f"floor file path escapes output directory: {name!r}")
        if not p.is_file():
            if kind == "setup":
                m = re.search(r"_op(\d+)_setup\.png$", name)
                if not m:
                    msg = f"{SETUP_IMAGE_FLAG} could not parse operation sequence from {name!r}; skipped"
                    log.warning(msg)
                    view.flags.append(msg)
                    continue
                seq = int(m.group(1))
                op_floor = view.ops.get(seq)
                if op_floor is None or op_floor.setup is None:
                    msg = f"{SETUP_IMAGE_FLAG} op {seq} missing setup orientation for {name!r}; skipped"
                    log.warning(msg)
                    view.flags.append(msg)
                    continue
            fd, part_str = tempfile.mkstemp(dir=root_resolved, prefix=f".{name}.", suffix=".part")
            os.close(fd)
            part = Path(part_str)
            try:
                if kind == "setup":
                    from mfgr.carbon.setup_image import render_setup_png

                    g = op_floor.setup
                    part.write_bytes(render_setup_png(d.geometry.glb_path, g.axis, set(g.faces), g.color,
                                                      _op_faces(d, seq)))
                elif kind == "traveler":
                    from mfgr.exports.traveler import write_traveler

                    write_traveler(d, part, shop, content_sha256=d.approval_sha256, printed=printed, invariant=True)
                elif kind == "fai":
                    from mfgr.exports import as9102

                    forms = as9102.build_forms(d, shop, "mm", content_sha256=d.approval_sha256, printed=printed)
                    as9102.write_xlsx(forms, part)
                    _normalize_xlsx(part, d.approved_at or "")
                else:
                    raise ValueError(f"unknown floor file kind {kind!r} for {name!r}")
                os.replace(part, p)
            except BaseException:
                part.unlink(missing_ok=True)
                raise
        out[name] = str(p)
    return out


def _op_faces(d: Draft, seq: int) -> set[int]:
    by_id = {f.id: f for f in d.geometry.features}
    op = next((o for o in d.routing.operations if o.seq == seq), None)
    if op is None:
        return set()
    return {face for fid in op.feature_ids if fid in by_id for face in by_id[fid].face_ids}


def floor_flags(d: Draft, shop: ShopConfig | None, mapping: Any = None) -> list[str]:
    return list(floor_view(d, shop, mapping).flags)


# ---------------------------------------------------------------- record + diff


def tool_record(view_op: OpFloor, resolved: dict[str, str | None]) -> dict:
    """What a backend stores on the operation (``customFields.mfgr.floor``): the tool keys it
    wrote (key -> [readable id, Carbon item id]), those it could not find in Carbon, and the
    names of its steps (steps and tool lines carry no custom fields of their own)."""
    items = {k: [view_op.tools[k], resolved[k]] for k in view_op.tools if view_op.tools[k] and resolved.get(k)}
    missing = sorted(k for k in view_op.tools if view_op.tools[k] and not resolved.get(k))
    return {"tools": items, "missing_tools": missing, "steps": [s.name for s in view_op.steps]}


def missing_tool_flag(view: FloorView, missing: dict[str, str]) -> list[str]:
    if not missing:
        return []
    return [f"{TOOLS_FLAG} mapped tool items are not active Tool items in Carbon, not written: "
            + "; ".join(f"{tool_name(k)} -> {r}" for k, r in sorted(missing.items()))]


def _close(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) <= 1e-6 * max(1.0, abs(float(a)), abs(float(b)))


def diff_floor(d: Draft, rb: dict, shop: ShopConfig | None, mapping: Any = None) -> list[str]:
    """Carbon's setup sheets, tools and steps against the view. Runs only on a read-back whose
    operations carry ``floor`` (HttpBackend, DbBackend)."""
    rows = {int(o["seq"]): o for o in rb.get("operations") or [] if isinstance(o.get("floor"), dict)}
    if not rows:
        return []
    view = floor_view(d, shop, mapping)
    out: list[str] = []
    flags = list(rb.get("flags") or [])
    for f in view.flags:
        if f.startswith(TOOLS_FLAG) and "not mapped" in f and f not in flags:
            out.append("tools are unmapped and the release carries no flag naming them")
            break
    for seq, want in sorted(view.ops.items()):
        o = rows.get(seq)
        if o is None:
            continue
        fl = o["floor"]
        have_text = doc_text(fl.get("work_instruction"))
        if have_text != want.text:
            out.append(f"op {seq}: setup sheet in Carbon differs from the draft's "
                       f"({have_text[:60]!r} != {want.text[:60]!r})")
        rec = fl.get("record") or {}
        items = rec.get("tools") or {}
        missing = set(rec.get("missing_tools") or [])
        mapped = {k: r for k, r in want.tools.items() if r}
        if set(items) | missing != set(mapped) or any(items[k][0] != mapped.get(k) for k in items):
            out.append(f"op {seq}: tools recorded {sorted(items)} (missing {sorted(missing)}) != mapped {sorted(mapped)}")
        if missing and not any(f.startswith(TOOLS_FLAG) and "not active Tool items" in f for f in flags):
            out.append(f"op {seq}: tool items {sorted(missing)} not written and no flag saying why")
        have_tools = sorted(t.get("tool_id") for t in fl.get("tools") or [])
        if have_tools != sorted(v[1] for v in items.values()):
            out.append(f"op {seq}: tool lines in Carbon {have_tools} != {sorted(v[1] for v in items.values())}")
        steps = {s.get("name"): s for s in fl.get("steps") or []}
        ours = set(rec.get("steps") or [])
        wanted = {s.name: s for s in want.steps}
        for name in sorted(ours - set(wanted)):
            if name in steps:
                out.append(f"op {seq}: step {name!r} is no longer in the draft")
        if ours != set(wanted):
            out.append(f"op {seq}: steps recorded {sorted(ours)} != {sorted(wanted)}")
        for name, s in wanted.items():
            h = steps.get(name)
            if h is None:
                out.append(f"op {seq}: step {name!r} missing in Carbon")
                continue
            if h.get("type") != s.type or not _close(h.get("min"), s.min) or not _close(h.get("max"), s.max):
                out.append(f"op {seq}: step {name!r} is {h.get('type')} {h.get('min')}..{h.get('max')}, "
                           f"want {s.type} {s.min}..{s.max}")
            if doc_text(h.get("description")) != " ".join(s.description.split()):
                out.append(f"op {seq}: step {name!r} description differs")
            slides = h.get("slides") or []
            if s.image:
                ok = len(slides) == 1 and str(slides[0].get("image_path") or "").split("/")[-1] == s.image
                if not ok:
                    out.append(f"op {seq}: step {name!r} picture {[x.get('image_path') for x in slides]} != {s.image}")
            elif slides:
                out.append(f"op {seq}: step {name!r} has {len(slides)} slides, want none")
    if rb.get("approval") is not None:
        for prefix, ok in ((TRAVELER_FLAG, view.traveler_ok), (FAI_FLAG, view.fai_ok)):
            flagged = any(f.startswith(prefix) for f in flags)
            if ok and flagged:
                out.append(f"{prefix[:-1]} is attachable but the release is flagged as not attaching it")
            elif not ok and not flagged:
                out.append(f"{prefix[:-1]} not attached and no flag saying why")
    return out
