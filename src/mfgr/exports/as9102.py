"""AS9102 first article inspection forms from a draft: Form 1 (part number
accountability), Form 2 (product accountability: materials, special processes,
functional tests) and Form 3 (characteristic accountability).

Field numbers and names follow the AS9102 Rev C form layout (field names are
interface facts; no form text is reproduced). Everything the draft knows is
filled in; everything it cannot know (serial number, PO, supplier codes, cert
numbers, results) is left blank for the inspector. Measured results can be
passed in (``results={"C004": 30.012, ...}``) and are judged against the limits.

Output:
    build_forms(draft, ...)      -> FaiForms (plain rows, testable)
    write_xlsx(forms, path)      -> one workbook, sheets "Form 1", "Form 2", "Form 3"
    write_csv(forms, out_dir)    -> form1.csv, form2.csv, form3.csv

Requirements are shown in mm or inches (see ``units.py``: limits are converted
and rounded inward, never loosened).
"""

from __future__ import annotations

import csv
import logging
import math
import os
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from mfgr.model import Draft, ShopConfig

from . import units as U
from ._common import PrintInfo, approval_stamp, balloons, char_number, outside_ops

_LOG = logging.getLogger(__name__)

FORM3_COLUMNS = (
    "5. Char. No.", "6. Reference Location", "7. Characteristic Designator", "8. Requirement",
    "9. Results", "10. Designed / Qualified Tooling", "11. Nonconformance Number", "Notes",
    # supplementary columns (not part of the standard form; useful for the inspector and for import)
    "Lower Limit", "Upper Limit", "Unit", "Gauge", "Sampling", "Op Seq", "Char Id", "Status", "Confidence",
)
FORM2_COLUMNS = (
    "5. Material or Process Name", "6. Specification Number", "7. Code", "8. Special Process Supplier Code",
    "9. Customer Approval Verification", "10. Certificate of Conformance Number", "Source",
)
FORM2_TEST_COLUMNS = ("11. Functional Test Procedure Number", "12. Acceptance Report Number")

_SPEC = re.compile(r"\b(MIL-[A-Z]+-\d+[A-Z]?(?:\s+Type\s+[IVX]+)?(?:,?\s+Class\s+\d+)?|AMS[- ]?\d{4}[A-Z]?|AMS-[A-Z]+-\d+"
                   r"|ASTM\s+[A-Z]\d+[A-Z]?|ISO\s+\d+(?:-\d+)?|SAE\s+[A-Z]+\d+|QQ-[A-Z]-\d+)", re.I)


@dataclass
class FaiHeader:
    """Form 1 values the draft cannot know. Leave blank to fill by hand."""

    serial_number: str = ""
    fai_report_number: str = ""
    drawing_number: str = ""  # defaults to the part number
    drawing_revision: str = ""  # defaults to the part revision
    additional_changes: str = ""
    organization_name: str = ""
    supplier_code: str = ""
    po_number: str = ""
    full_or_partial: str = "Full FAI"
    partial_reason: str = ""


@dataclass
class FaiForms:
    form1: list[tuple[str, str]]
    form2: list[list[str]]
    form2_tests: list[list[str]]
    form3: list[list[str]]
    warnings: list[str] = field(default_factory=list)
    approved: bool = False
    stamp: str = ""


def specs_in(text: str | None) -> list[str]:
    return [m.group(0).strip() for m in _SPEC.finditer(text or "")]


def _sampling(s) -> str:
    if s.kind == "all":
        return "100%"
    if s.kind == "first_last":
        return "first + last"
    if s.kind == "every_n":
        return f"every {s.n}"
    return f"AQL {s.aql:g}" if s.aql is not None else "AQL"


def _judge(req: U.Requirement, value) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        return ""
    if req.attribute:
        v = str(value).strip().lower()
        return "accept" if v in ("ok", "pass", "accept", "go", "yes", "true") else "REJECT"
    if isinstance(value, bool):
        return "INVALID"
    try:
        v = float(str(value).strip())
    except (ValueError, TypeError):
        return "INVALID"
    if not math.isfinite(v):
        return "INVALID"
    dec = 3 if req.decimals is None else max(0, min(int(req.decimals), 12))
    eps = 10 ** -(dec + 2)
    return "accept" if req.lower - eps <= v <= req.upper + eps else "REJECT"


def build_forms(d: Draft, shop: ShopConfig | None = None, units: U.Units = "mm",
                header: FaiHeader | None = None, results: dict[str, object] | None = None,
                content_sha256: str | None = None, printed: PrintInfo | None = None) -> FaiForms:
    h = header or FaiHeader()
    results = results or {}
    printed = printed or PrintInfo()
    approved, stamp = approval_stamp(d, content_sha256)
    warnings: list[str] = []
    superseded = printed.superseded_text()
    if superseded:
        stamp = f"{superseded}. {stamp}"
        approved = False  # a superseded plan is not the plan to inspect against
        warnings.append(superseded)
    elif not approved:
        warnings.append(stamp)

    part = d.part
    proc_ref = f"{part.part_number} rev {part.revision} routing ({len(d.routing.operations)} ops)"
    if content_sha256:
        proc_ref += f", sha256 {content_sha256}"
    form1 = [
        ("1. Part Number", part.part_number),
        ("2. Part Name", part.description),
        ("3. Serial Number", h.serial_number),
        ("4. FAI Report Number", h.fai_report_number),
        ("5. Part Revision Level", part.revision),
        ("6. Drawing Number", h.drawing_number or part.part_number),
        ("7. Drawing Revision Level", h.drawing_revision or part.revision),
        ("8. Additional Changes", h.additional_changes),
        ("9. Manufacturing Process Reference", proc_ref),
        ("10. Organization Name", h.organization_name),
        ("11. Supplier Code", h.supplier_code),
        ("12. PO Number", h.po_number),
        ("13. Detail FAI / Assembly FAI", "Detail FAI"),
        ("14. Full FAI / Partial FAI", h.full_or_partial + (f" ({h.partial_reason})" if h.partial_reason else "")),
        ("19. Does the FAI contain documented nonconformances?", ""),
        ("20. FAI complete, signature", ""),
        ("21. Date", ""),
        ("22. Reviewed by", ""),
        ("23. Date", ""),
        ("24. Customer approval", ""),
        ("25. Date", ""),
        ("Engineering approval of the plan", stamp),
        ("Exported", printed.line()),
    ]

    form2: list[list[str]] = []
    if part.material:
        mspecs = specs_in(part.material)
        form2.append([part.material, "; ".join(mspecs), "", "", "", "",
                      "material" + ("" if mspecs else " (enter the material specification)")])
    else:
        form2.append(["(material not set)", "", "", "", "", "", "material"])
        warnings.append("material not set; Form 2 has no material specification")
    fin_specs = specs_in(part.finish)
    for op in outside_ops(d, shop):
        spec = "; ".join(fin_specs) if fin_specs else ""
        form2.append([op.description, spec, "", "", "", "", f"op {op.seq} {op.work_center_id}"
                      + ("" if spec else " (enter the process specification)")])
    form2_tests = [["", ""]]

    nums = char_number(d)
    bl = balloons(d)
    norm_results: dict[str, tuple[str, object]] = {}
    for rk, rv in results.items():
        nkey = str(rk).strip().upper()
        if nkey in norm_results:
            warnings.append(f"duplicate result key {rk!r} collides with {norm_results[nkey][0]!r}")
        else:
            norm_results[nkey] = (str(rk), rv)
    matched_keys: set[str] = set()
    form3: list[list[str]] = []
    for c in d.inspection.characteristics:
        try:
            req = U.requirement(c, units)
        except U.UnitsError as e:
            warnings.append(str(e) + "; shown in mm")
            req = U.requirement(c, "mm")
        loc = bl.get(c.id)
        ref = f"{loc[1]} view, balloon {loc[0]}" if loc and loc[0] is not None else (
            f"{loc[1]} view" if loc else "not on the drawing")
        if not loc:
            warnings.append(f"{c.id} is not dimensioned on the drawing (no reference location)")
        ckey = c.id.strip().upper()
        if c.id in results:
            value = results[c.id]
            matched_keys.add(ckey)
        elif ckey in norm_results:
            value = norm_results[ckey][1]
            matched_keys.add(ckey)
        else:
            value = ""
        raw_val = "" if value is None or (isinstance(value, str) and not value.strip()) else str(value)
        status = "ready" if c.confidence.ready else "flagged: " + "; ".join(c.confidence.reasons)
        judged = _judge(req, value)
        if judged == "INVALID":
            warnings.append(f"{c.id}: invalid measured result {value!r}")
        elif judged and not c.confidence.ready:
            warnings.append(f"{c.id}: measured result judged while characteristic is {status}")
        c_num = nums.get(c.id)
        if c_num is None:
            warnings.append(f"{c.id} has no assigned characteristic number; using {c.id}")
            c_num = c.id
        form3.append([
            c_num, ref, "Key" if c.critical else "", req.text(),
            raw_val, "", "", c.description,
            "" if req.attribute else req.fmt(req.lower), "" if req.attribute else req.fmt(req.upper), req.unit,
            c.gauge, _sampling(c.sampling), "" if c.operation_seq is None else str(c.operation_seq), c.id,
            judged or status, status,
        ])
    for nkey, (orig_k, _val) in norm_results.items():
        if nkey not in matched_keys:
            warnings.append(f"unmatched measured result key {orig_k!r}: no matching characteristic")
    return FaiForms(form1, form2, form2_tests, form3, warnings, approved, stamp)


def _checked_output_path(path: str | Path, out_root: str | Path | None = None) -> Path:
    raw_p = Path(path)
    if ".." in raw_p.parts or "\x00" in str(path):
        raise ValueError(f"AS9102 output path must not contain '..': {path}")
    p = raw_p.resolve()
    if out_root is not None:
        if not p.is_relative_to(Path(out_root).resolve()):
            raise ValueError(f"AS9102 output path {path!r} escapes output root {out_root!r}")
    elif not raw_p.is_absolute() and not p.is_relative_to(Path.cwd().resolve()):
        raise ValueError(f"AS9102 output path {path!r} escapes working directory")
    return p


def write_csv(forms: FaiForms, out_dir: str | Path, out_root: str | Path | None = None) -> list[Path]:
    out = _checked_output_path(out_dir, out_root)
    if out.exists() and not out.is_dir():
        raise ValueError(f"AS9102 CSV output path is not a directory: {out_dir}")
    out.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    specs = [
        ("form1.csv", [
            ["Field", "Value"],
            *[list(r) for r in forms.form1],
            ["Approval Verdict", "APPROVED" if forms.approved else "NOT-APPROVED"],
            ["Approval Stamp", forms.stamp],
            *(
                [["Warnings", str(len(forms.warnings))], *[[f"Warning {i}", w] for i, w in enumerate(forms.warnings, start=1)]]
                if forms.warnings else []
            ),
        ]),
        ("form2.csv", [
            list(FORM2_COLUMNS),
            *forms.form2,
            [],
            list(FORM2_TEST_COLUMNS),
            *forms.form2_tests,
        ]),
        ("form3.csv", [
            list(FORM3_COLUMNS),
            *forms.form3,
        ]),
    ]
    staged: list[tuple[Path, Path]] = []
    try:
        for fname, rows in specs:
            dst = _checked_output_path(out / fname, out)
            tmp = out / f".{fname}.{token}.tmp"
            with tmp.open("w", newline="", encoding="utf-8") as f:
                csv.writer(f).writerows(rows)
                f.flush()
                os.fsync(f.fileno())
            staged.append((tmp, dst))
        paths: list[Path] = []
        for tmp, dst in staged:
            os.replace(tmp, dst)
            paths.append(dst)
        return paths
    except BaseException:
        for tmp, _dst in staged:
            try:
                tmp.unlink(missing_ok=True)
            except OSError as exc:
                _LOG.debug("failed to unlink temp CSV %s: %s", tmp, exc)
        raise


def write_xlsx(forms: FaiForms, path: str | Path, out_root: str | Path | None = None) -> Path:
    from openpyxl import Workbook  # MIT
    from openpyxl.styles import Alignment, Font, PatternFill

    bold = Font(bold=True)
    head_fill = PatternFill("solid", fgColor="DDDDDD")
    warn_fill = PatternFill("solid", fgColor="FFE699")
    wb = Workbook()

    def stamp_row(ws, ncols: int):
        ws.append([forms.stamp])
        cell = ws.cell(row=ws.max_row, column=1)
        cell.font = Font(bold=True, color="000000" if forms.approved else "C00000")
        if not forms.approved:
            cell.fill = warn_fill
        if ncols > 1:
            ws.merge_cells(start_row=ws.max_row, start_column=1, end_row=ws.max_row, end_column=ncols)

    def header(ws, cols):
        ws.append(list(cols))
        for i in range(1, len(cols) + 1):
            c = ws.cell(row=ws.max_row, column=i)
            c.font, c.fill = bold, head_fill
            c.alignment = Alignment(wrap_text=True, vertical="top")

    ws = wb.active
    ws.title = "Form 1"
    ws.append(["AS9102 Form 1 - Part Number Accountability"])
    ws["A1"].font = Font(bold=True, size=13)
    stamp_row(ws, 2)
    header(ws, ("Field", "Value"))
    for row in forms.form1:
        ws.append(list(row))
    ws.column_dimensions["A"].width = 52
    ws.column_dimensions["B"].width = 70

    ws = wb.create_sheet("Form 2")
    ws.append(["AS9102 Form 2 - Product Accountability: Raw Material, Specifications, Special Processes, "
               "Functional Testing"])
    ws["A1"].font = Font(bold=True, size=13)
    stamp_row(ws, len(FORM2_COLUMNS))
    header(ws, FORM2_COLUMNS)
    for row in forms.form2:
        ws.append(row)
    ws.append([])
    header(ws, FORM2_TEST_COLUMNS)
    for row in forms.form2_tests:
        ws.append(row)
    for col, wd in zip("ABCDEFG", (44, 30, 10, 18, 18, 22, 40)):
        ws.column_dimensions[col].width = wd

    ws = wb.create_sheet("Form 3")
    ws.append(["AS9102 Form 3 - Characteristic Accountability, Verification and Compatibility Evaluation"])
    ws["A1"].font = Font(bold=True, size=13)
    stamp_row(ws, len(FORM3_COLUMNS))
    header(ws, FORM3_COLUMNS)
    first = ws.max_row + 1
    for row in forms.form3:
        ws.append(row)
        if row[15] in ("REJECT", "INVALID") or row[15].startswith("flagged"):
            ws.cell(row=ws.max_row, column=16).fill = warn_fill
        if row[-1].startswith("flagged"):
            ws.cell(row=ws.max_row, column=len(FORM3_COLUMNS)).fill = warn_fill
    ws.freeze_panes = ws.cell(row=first, column=2)
    widths = (8, 24, 10, 28, 12, 14, 14, 40, 11, 11, 6, 16, 13, 7, 8, 40, 40)
    for i, wd in enumerate(widths, start=1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = wd

    if forms.warnings:
        ws = wb.create_sheet("Warnings")
        ws.append(["Warnings"])
        for w in forms.warnings:
            ws.append([w])
        ws.column_dimensions["A"].width = 120

    p = _checked_output_path(path, out_root)
    if p.exists() and p.is_dir():
        raise ValueError(f"AS9102 XLSX output path is a directory: {path}")
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.parent / f".{p.stem}.{uuid.uuid4().hex}.xlsx"
    try:
        wb.save(tmp)
        with tmp.open("rb") as fh:
            os.fsync(fh.fileno())
        os.replace(tmp, p)
        return p
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError as exc:
            _LOG.debug("failed to unlink temp XLSX %s: %s", tmp, exc)
        raise
