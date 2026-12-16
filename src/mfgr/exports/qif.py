"""QIF 3 characteristics export (inspection plan only).

Writes a ``QIFDocument`` (namespace ``http://qifstandards.org/xsd/qif3``) with
FileUnits and the three characteristic layers QIF uses: definitions (the
tolerance), nominals (the target value) and items (the instance on this part,
named with our characteristic id and the drawing balloon). Key characteristics
carry ``KeyCharacteristic``.

Scope and limits (stated, not hidden):
* Characteristics only: no product geometry (QIF Product), no measurement plan
  (QIF Plans) and no feature nominals, because the model holds no feature
  geometry beyond location and axis. A CMM program still needs the CAD.
* Type mapping is by characteristic text: diameters -> Diameter, radii ->
  Radius, degrees -> Angle, threads -> Thread (attribute), everything else ->
  Length. True position / profile defaults are exported as Length with the
  description in the name, since the plan carries no datum reference frame yet.
* The output is checked for well-formedness and structure in the tests. It has
  not been validated against the official QIF 3 XSD in CI (the schema files are
  not vendored); see docs/reviews/panel-round-1.md, gap list.
"""

from __future__ import annotations

import logging
import math
import os
import re
import tempfile
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from mfgr.model import Characteristic, Draft, ShopConfig

from . import units as U
from ._common import balloons, shop_units

_LOG = logging.getLogger(__name__)

NS = "http://qifstandards.org/xsd/qif3"
QIF_VERSION = "3.0.0"
ET.register_namespace("", NS)

_UNIT_FACTORS = {
    "mm": ("meter", "mm", "0.001"),
    "in": ("meter", "in", "0.0254"),
}


def _qn(tag: str) -> str:
    return tag if tag.startswith("{") else f"{{{NS}}}{tag}"


def qif_type(c: Characteristic) -> str:
    raw_desc = c.description or ""
    s = raw_desc.lower()
    kind_s = (c.kind or "").strip().lower()
    m = c.measure
    if c.unit == "deg" or (m is not None and m.quantity == "angle"):
        return "Angle"
    if ("thread" in s and "depth" not in s) or (c.gauge or "").strip().lower() == "thread gauge" \
            or "thread" in kind_s or (m is not None and m.quantity == "thread"):
        return "Thread"
    if "radius" in s or s.startswith("r ") or "radius" in kind_s or (m is not None and m.what == "radius"):
        return "Radius"
    if "\u00d8" in raw_desc or "\u00f8" in raw_desc or "dia" in kind_s or c.zone == "diameter" \
            or (m is not None and m.what == "diameter") or " dia" in s or "diameter" in s \
            or s.startswith("dia") or re.search(r"\bdia\b", s):
        return "Diameter"
    return "Length"


def _el(parent, tag, text=None, **attrs):
    e = ET.SubElement(parent, _qn(tag), {k: str(v) for k, v in attrs.items()})
    if text is not None:
        e.text = str(text)
    return e


def _fmt_num(val: float, decimals: int = 6) -> str:
    if not math.isfinite(val):
        raise ValueError(f"QIF numeric value must be finite, got {val!r}")
    v = 0.0 if val == 0 else val
    s = f"{v:.{decimals}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def build_qif(d: Draft, shop: ShopConfig | None = None, units: U.Units | None = None) -> ET.Element:
    if units is None:
        eff_units = shop_units(shop, default="mm")
    else:
        eff_units = str(units).strip().lower()
        if eff_units not in _UNIT_FACTORS:
            raise ValueError(f"unsupported QIF units: {units!r}")
    si_name, unit_name, factor = _UNIT_FACTORS[eff_units]

    root = ET.Element(_qn("QIFDocument"), {"versionQIF": QIF_VERSION})
    ver = _el(root, "Version")
    _el(ver, "ThisInstanceQPId", str(uuid.uuid5(uuid.NAMESPACE_URL, f"mfgr:{d.id}:{d.part.part_number}:"
                                                                     f"{d.part.revision}")))
    head = _el(root, "Header")
    app = _el(head, "Application")
    _el(app, "Name", "OpenTraveler")
    _el(app, "Organization", "OpenTraveler")
    _el(head, "Scope", f"{d.part.part_number} rev {d.part.revision} inspection plan")
    funits = _el(root, "FileUnits")
    prim = _el(funits, "PrimaryUnits")
    lin = _el(prim, "LinearUnit")
    _el(lin, "SIUnitName", si_name)
    _el(lin, "UnitName", unit_name)
    conv = _el(lin, "UnitConversion")
    _el(conv, "Factor", factor)
    ang = _el(prim, "AngularUnit")
    _el(ang, "SIUnitName", "radian")
    _el(ang, "UnitName", "degree")
    aconv = _el(ang, "UnitConversion")
    _el(aconv, "Factor", "0.01745329251994")

    chars = _el(root, "Characteristics")
    defs = _el(chars, "CharacteristicDefinitions", n=len(d.inspection.characteristics))
    noms = _el(chars, "CharacteristicNominals", n=len(d.inspection.characteristics))
    items = _el(chars, "CharacteristicItems", n=len(d.inspection.characteristics))
    bl = balloons(d)
    next_id = 1
    for c in d.inspection.characteristics:
        if not (math.isfinite(c.nominal) and math.isfinite(c.plus) and math.isfinite(c.minus)):
            raise ValueError(f"{c.id}: non-finite characteristic value or tolerance")
        if c.plus < 0 or c.minus < 0:
            raise ValueError(f"{c.id}: negative tolerance bounds (+{c.plus}/-{c.minus})")
        t = qif_type(c)
        did, nid, iid = next_id, next_id + 1, next_id + 2
        next_id += 3
        de = _el(defs, f"{t}CharacteristicDefinition", id=did)
        tol_note = ""
        if t == "Thread":
            _el(de, "ThreadSpecification", c.description)
            if c.plus > 0 or c.minus > 0:
                c_tol = c.model_copy(update={"gauge": "micrometer"})
                req = U.requirement(c_tol, eff_units)  # type: ignore[arg-type]
                tol = _el(de, "Tolerance")
                _el(tol, "MaxValue", _fmt_num(req.plus, req.decimals))
                _el(tol, "MinValue", _fmt_num(-req.minus, req.decimals))
                _el(tol, "DefinedAsLimit", "false")
                tol_note = f" tol +{_fmt_num(req.plus, req.decimals)}/-{_fmt_num(req.minus, req.decimals)}"
            else:
                k = 1.0 if eff_units == "mm" else 1.0 / U.MM_PER_IN
                dec = U.DECIMALS.get(eff_units, 3)
                nom_v = round(c.nominal * k, dec)
                req = U.Requirement(eff_units, nom_v, nom_v, nom_v, 0.0, 0.0, dec, attribute=True)
        else:
            req = U.requirement(c, eff_units)  # type: ignore[arg-type]
            if req.plus < 0 or req.minus < 0 or req.lower > req.upper:
                raise ValueError(f"{c.id}: inverted tolerance limits ({req.lower}..{req.upper})")
            tol = _el(de, "AngularTolerance" if t == "Angle" else "Tolerance")
            _el(tol, "MaxValue", _fmt_num(req.plus, req.decimals))
            _el(tol, "MinValue", _fmt_num(-req.minus, req.decimals))
            _el(tol, "DefinedAsLimit", "false")
        ne = _el(noms, f"{t}CharacteristicNominal", id=nid)
        _el(ne, "CharacteristicDefinitionId", did)
        if req is not None:
            _el(ne, "TargetValue", _fmt_num(req.nominal, req.decimals))
        ie = _el(items, f"{t}CharacteristicItem", id=iid)
        b = bl.get(c.id)
        _el(ie, "Name", c.id + (f" (balloon {b[0]})" if b and b[0] is not None else "") + f" {c.description}{tol_note}")
        if c.critical:
            kc = _el(ie, "KeyCharacteristic")
            _el(kc, "Designator", "KC")
        _el(ie, "CharacteristicNominalId", nid)
    root.set("idMax", str(next_id - 1))
    return root


def write_qif(d: Draft, path: str | Path, shop: ShopConfig | None = None, units: U.Units | None = None,
              out_root: str | Path | None = None) -> Path:
    raw_p = Path(path)
    if ".." in raw_p.parts or "\x00" in str(path):
        raise ValueError(f"QIF output path must not contain '..': {path}")
    p = raw_p.resolve()
    if out_root is not None:
        if not p.is_relative_to(Path(out_root).resolve()):
            raise ValueError(f"QIF output path {path!r} escapes output root {out_root!r}")
    elif not raw_p.is_absolute() and not p.is_relative_to(Path.cwd().resolve()):
        raise ValueError(f"QIF output path {path!r} escapes working directory")
    if p.exists() and p.is_dir():
        raise ValueError(f"QIF output path is a directory: {path}")
    root = build_qif(d, shop=shop, units=units)
    ET.indent(root)
    payload = b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode").encode("utf-8")
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=p.parent,
            delete=False,
            prefix=f".{p.name}.",
            suffix=".tmp",
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, p)
        return p
    except BaseException:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError as exc:
                _LOG.debug("failed to unlink temp QIF %s: %s", tmp_path, exc)
        raise
