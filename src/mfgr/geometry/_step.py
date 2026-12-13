"""STEP loading through XCAF/XDE, with best-effort PMI (semantic GD&T) extraction."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopoDS import TopoDS_Compound
from OCP.BRep import BRep_Builder

from ._occ import face_list, sub_shapes

log = logging.getLogger(__name__)

try:  # an OCCT exception crossing the binding (Standard_Failure), when OCP exposes it
    from OCP.Standard import Standard_Failure as _OcctFailure

    if not (isinstance(_OcctFailure, type) and issubclass(_OcctFailure, BaseException)):
        raise ImportError
except ImportError:
    _OcctFailure = RuntimeError

#: what a call into the OCCT bindings raises when one value cannot be read: a missing or
#: changed binding (AttributeError, TypeError), a value that is no number (ValueError),
#: or an OCCT exception (Standard_Failure; pybind11 maps an unknown C++ one to RuntimeError)
OCC_ERRORS: tuple[type[BaseException], ...] = (AttributeError, TypeError, ValueError, RuntimeError, _OcctFailure)


def _label_sequence():
    try:  # OCP < 7.8
        from OCP.TDF import TDF_LabelSequence
    except ImportError:  # OCP 7.8+
        from OCP.collections import Sequence_TDF_Label as TDF_LabelSequence
    return TDF_LabelSequence


class StepLoadError(RuntimeError):
    pass


@dataclass
class PmiItem:
    """One semantic PMI entity mapped onto face ids."""

    kind: str  # "dimension", "geom_tolerance" or "datum"
    value: float | None
    plus: float | None = None
    minus: float | None = None
    type_name: str = ""
    name: str = ""
    face_ids: list[int] = field(default_factory=list)
    unit: str = "mm"  # "deg" for angular dimensions (XCAF gives mm and degrees)
    zone: str | None = None  # "diameter" for a cylindrical tolerance zone
    datums: list[str] = field(default_factory=list)


@dataclass
class LoadedStep:
    shape: object
    pmi: list[PmiItem]
    pmi_error: str | None = None
    #: PMI values that could not be read (the item is kept without them): each one a
    #: tolerance or datum the drafted plan may get wrong, so the geometry warns
    pmi_issues: list[str] = field(default_factory=list)


def _plain_reader(path: str):
    reader = STEPControl_Reader()
    if reader.ReadFile(path) != IFSelect_RetDone:
        raise StepLoadError("STEP reader could not parse the file")
    reader.TransferRoots()
    shape = reader.OneShape()
    if shape is None or shape.IsNull():
        raise StepLoadError("STEP file contains no shape")
    return shape


def _xcaf_read(path: str):
    from OCP.STEPCAFControl import STEPCAFControl_Reader
    from OCP.TCollection import TCollection_ExtendedString
    TDF_LabelSequence = _label_sequence()
    from OCP.TDocStd import TDocStd_Document
    from OCP.XCAFDoc import XCAFDoc_DocumentTool

    doc = TDocStd_Document(TCollection_ExtendedString("MDTV-XCAF"))
    reader = STEPCAFControl_Reader()
    reader.SetNameMode(True)
    reader.SetColorMode(False)
    reader.SetLayerMode(False)
    issues: list[str] = []
    try:
        reader.SetGDTMode(True)
    except OCC_ERRORS as exc:
        issues.append(f"GD&T mode could not be set on the STEP reader ({type(exc).__name__}: {exc})")
    if reader.ReadFile(path) != IFSelect_RetDone:
        raise StepLoadError("STEP reader could not parse the file")
    if not reader.Transfer(doc):
        raise StepLoadError("STEP transfer failed")
    stool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    labels = TDF_LabelSequence()
    stool.GetFreeShapes(labels)
    shapes = [_get_shape(stool, labels.Value(i)) for i in range(1, labels.Length() + 1)]
    shapes = [s for s in shapes if s is not None and not s.IsNull()]
    if not shapes:
        raise StepLoadError("STEP file contains no shape")
    if len(shapes) == 1:
        shape = shapes[0]
    else:
        comp = TopoDS_Compound()
        b = BRep_Builder()
        b.MakeCompound(comp)
        for s in shapes:
            b.Add(comp, s)
        shape = comp
    return doc, stool, shape, issues


def _get_shape(stool, label):
    from OCP.XCAFDoc import XCAFDoc_ShapeTool

    try:
        return XCAFDoc_ShapeTool.GetShape_s(label)
    except Exception:
        return stool.GetShape(label)


def load_step(path: str, with_pmi: bool = True) -> LoadedStep:
    """Load a STEP file. Falls back to the plain reader if XCAF fails; never raises on PMI."""
    try:
        doc, stool, shape, issues = _xcaf_read(path)
    except StepLoadError:
        raise
    except Exception as exc:  # XCAF bindings missing or broken: plain geometry only
        return LoadedStep(shape=_plain_reader(path), pmi=[], pmi_error=f"xcaf: {exc}")
    pmi: list[PmiItem] = []
    err = None
    if with_pmi:
        try:
            pmi = _read_pmi(doc, stool, shape, issues)
        except Exception as exc:  # best effort only
            pmi, err = [], f"pmi: {exc}"
    if not with_pmi:
        return LoadedStep(shape=shape, pmi=pmi, pmi_error=err)
    for s in issues:
        log.warning("%s: PMI partly read: %s", path, s)
    return LoadedStep(shape=shape, pmi=pmi, pmi_error=err, pmi_issues=issues)


def load_shape(path: str):
    """Shape with the canonical face numbering (same loader as `analyze`)."""
    return load_step(path, with_pmi=False).shape


# ---------------------------------------------------------------- PMI

def _ref_faces(dtool, stool, label, fmap_index) -> list[int]:
    TDF_LabelSequence = _label_sequence()
    from OCP.XCAFDoc import XCAFDoc_DimTolTool

    first, second = TDF_LabelSequence(), TDF_LabelSequence()
    try:
        XCAFDoc_DimTolTool.GetRefShapeLabel_s(label, first, second)
    except Exception:
        dtool.GetRefShapeLabel(label, first, second)
    ids: list[int] = []
    for seq in (first, second):
        for i in range(1, seq.Length() + 1):
            s = _get_shape(stool, seq.Value(i))
            if s is None or s.IsNull():
                continue
            for fid in fmap_index(s):
                if fid not in ids:
                    ids.append(fid)
    return ids


def _label_name(label, issues: list[str] | None = None, what: str = "label") -> str:
    try:
        from OCP.TDataStd import TDataStd_Name

        attr = TDataStd_Name()
        if label.FindAttribute(TDataStd_Name.GetID_s(), attr):
            return attr.Get().ToExtString()
    except (ImportError, *OCC_ERRORS) as exc:
        if issues is not None:
            issues.append(f"{what}: name ({type(exc).__name__}: {exc})")
    return ""


def _enum_name(v) -> str:
    try:
        return v.name
    except Exception:
        return str(v)


def _short(enum_name: str, prefix: str) -> str:
    """'XCAFDimTolObjects_DimensionType_Size_Diameter' -> 'Size_Diameter'."""
    n = enum_name.rsplit(".", 1)[-1]
    return n[len(prefix):] if n.startswith(prefix) else n


def _attr(cls, label):
    """The XCAF attribute on a label. `Set_s` returns the existing attribute (it only
    creates one when the label has none); `FindAttribute` cannot rebind a Python handle."""
    if not label.IsAttribute(cls.GetID_s()):
        return None
    return cls.Set_s(label)


def _hstr(h) -> str:
    try:
        return h.ToCString() if h is not None else ""
    except Exception:
        return ""


def _read_pmi(doc, stool, shape, issues: list[str] | None = None) -> list[PmiItem]:
    """Semantic PMI through XCAF (XCAFDoc_DimTolTool): dimensions with their +/- or
    limit tolerances, geometric tolerances with their datum letters, and datums.
    STEPCAFControl gives values in the document unit (mm) and angles in degrees. A value
    that cannot be read leaves the item without it and is listed in ``issues``."""
    issues = [] if issues is None else issues

    def miss(what: str, exc: BaseException) -> None:
        issues.append(f"{what} ({type(exc).__name__}: {exc})")
    TDF_LabelSequence = _label_sequence()
    from OCP.XCAFDoc import XCAFDoc_Datum, XCAFDoc_Dimension, XCAFDoc_DocumentTool, XCAFDoc_GeomTolerance

    faces = face_list(shape)

    def index_of(s) -> list[int]:
        out = []
        sub_faces = sub_shapes(s, TopAbs_FACE)
        if sub_faces:
            for sf in sub_faces:
                out += [i for i, f in enumerate(faces) if f.IsSame(sf)]
            return out
        for se in sub_shapes(s, TopAbs_EDGE):  # edge reference: both adjacent faces
            for i, f in enumerate(faces):
                if any(e.IsSame(se) for e in sub_shapes(f, TopAbs_EDGE)) and i not in out:
                    out.append(i)
        return out

    dtool = XCAFDoc_DocumentTool.DimTolTool_s(doc.Main())
    items: list[PmiItem] = []

    dims = TDF_LabelSequence()
    dtool.GetDimensionLabels(dims)
    for i in range(1, dims.Length() + 1):
        lab = dims.Value(i)
        attr = _attr(XCAFDoc_Dimension, lab)
        if attr is None:
            continue
        obj = attr.GetObject()
        where = f"dimension {i}"
        item = PmiItem(kind="dimension", value=None, name=_label_name(lab, issues, where))
        try:
            item.type_name = _short(_enum_name(obj.GetType()), "XCAFDimTolObjects_DimensionType_")
        except OCC_ERRORS as exc:
            miss(f"{where}: type", exc)
        if "Angular" in item.type_name:
            item.unit = "deg"
        try:
            item.value = float(obj.GetValue())
        except OCC_ERRORS as exc:
            miss(f"{where}: value", exc)
        try:
            if obj.IsDimWithPlusMinusTolerance():
                item.plus = abs(float(obj.GetUpperTolValue()))
                item.minus = abs(float(obj.GetLowerTolValue()))
            elif obj.IsDimWithRange():
                lo, hi = float(obj.GetLowerBound()), float(obj.GetUpperBound())
                if hi < lo:
                    lo, hi = hi, lo
                    issues.append(f"{where}: range bounds reversed: swapped lo/hi")
                elif hi == lo:
                    issues.append(f"{where}: range bounds zero-width: lo == hi")
                if item.value is None or not (lo <= item.value <= hi):
                    item.value = (lo + hi) / 2.0  # limits only: nominal is the mid-limit
                item.plus = hi - item.value
                item.minus = item.value - lo
                if item.plus is not None and item.plus < 0:
                    issues.append(f"{where}: negative plus tolerance: {item.plus}")
                if item.minus is not None and item.minus < 0:
                    issues.append(f"{where}: negative minus tolerance: {item.minus}")
        except OCC_ERRORS as exc:
            miss(f"{where}: tolerance", exc)
        try:
            item.face_ids = _ref_faces(dtool, stool, lab, index_of)
        except OCC_ERRORS as exc:
            miss(f"{where}: faces", exc)
        items.append(item)

    gts = TDF_LabelSequence()
    dtool.GetGeomToleranceLabels(gts)
    for i in range(1, gts.Length() + 1):
        lab = gts.Value(i)
        attr = _attr(XCAFDoc_GeomTolerance, lab)
        if attr is None:
            continue
        obj = attr.GetObject()
        where = f"geometric tolerance {i}"
        item = PmiItem(kind="geom_tolerance", value=None, name=_label_name(lab, issues, where))
        try:
            item.value = float(obj.GetValue())
        except OCC_ERRORS as exc:
            miss(f"{where}: value", exc)
        try:
            item.type_name = _short(_enum_name(obj.GetType()), "XCAFDimTolObjects_GeomToleranceType_")
        except OCC_ERRORS as exc:
            miss(f"{where}: type", exc)
        try:
            if "Diameter" in _enum_name(obj.GetTypeOfValue()):
                item.zone = "diameter"
        except OCC_ERRORS as exc:
            miss(f"{where}: zone shape", exc)
        try:
            dl = TDF_LabelSequence()
            dtool.GetDatumOfTolerLabels(lab, dl)
            for k in range(1, dl.Length() + 1):
                da = _attr(XCAFDoc_Datum, dl.Value(k))
                letter = _hstr(da.GetObject().GetName()) if da is not None else ""
                if letter and letter not in item.datums:
                    item.datums.append(letter)
        except OCC_ERRORS as exc:
            miss(f"{where}: datums", exc)
        try:
            item.face_ids = _ref_faces(dtool, stool, lab, index_of)
        except OCC_ERRORS as exc:
            miss(f"{where}: faces", exc)
        items.append(item)

    dts = TDF_LabelSequence()
    dtool.GetDatumLabels(dts)
    for i in range(1, dts.Length() + 1):
        lab = dts.Value(i)
        attr = _attr(XCAFDoc_Datum, lab)
        if attr is None:
            continue
        item = PmiItem(kind="datum", value=None, name=_hstr(attr.GetObject().GetName()))
        try:
            item.face_ids = _ref_faces(dtool, stool, lab, index_of)
        except OCC_ERRORS as exc:
            miss(f"datum {item.name or i}: faces", exc)
        if item.name and not any(d.kind == "datum" and d.name == item.name and d.face_ids == item.face_ids
                                 for d in items):
            items.append(item)
    return items


_THREAD_RE = re.compile(r"(?<![\w#])(M\d+(?:[.,]\d+)?(?:\s*[xX]\s*\d+(?:[.,]\d+)?){0,2}|\d+/\d+-\d+|#\d+-\d+)\b")


def thread_callout(text: str) -> str | None:
    m = _THREAD_RE.search(text or "")
    return m.group(1) if m else None
