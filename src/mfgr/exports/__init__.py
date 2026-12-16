"""Exports from a draft for the shop floor, quality and quoting.

    as9102.build_forms / write_xlsx / write_csv   AS9102 Forms 1-3
    traveler.write_traveler                       shop-floor traveler PDF
    qif.write_qif                                 QIF 3 characteristics XML
    quote.write_quote_csv                         cost per part at several quantities
    printfiles.write_print_files                  printed parts: STL, 3MF per build plate, plates.json

All exports read only the contract types (``Draft``, ``ShopConfig``). Values in
inches are converted from the model's millimetres with the inward-rounding rule
in ``units.py``.

CLI:  python -m mfgr.exports <draft.json> --out DIR [--units mm|in] [--shop shop.json]
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import tempfile
import uuid
import zipfile
from pathlib import Path

from mfgr.model import Draft, ShopConfig

from ._common import PrintInfo

_LOG = logging.getLogger(__name__)

__all__ = ["EXTRA_KINDS", "KINDS", "PrintInfo", "export_all", "file_sha256", "main"]

KINDS = ("fai_xlsx", "fai_csv", "traveler", "qif", "quote")
#: on request only (they read the model): a printed part's print files, zipped
EXTRA_KINDS = ("print",)
_ALL_KINDS = KINDS + EXTRA_KINDS


def _safe_name_part(raw: str | None, fallback: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", (raw or "").strip())
    s = re.sub(r"\.{2,}", "_", s).strip("._")
    return s or fallback


def _contained(out_resolved: Path, target: Path) -> Path:
    if not target.resolve().is_relative_to(out_resolved):
        raise ValueError(f"export path escapes output directory: {target}")
    return target


def _fsync_and_replace(tmp_path: Path, final_path: Path) -> None:
    try:
        with tmp_path.open("rb") as fh:
            os.fsync(fh.fileno())
    except OSError as exc:
        _LOG.debug("fsync skipped for %s: %s", tmp_path, exc)
    os.replace(tmp_path, final_path)


def export_all(d: Draft, out_dir: str | Path, shop: ShopConfig | None = None, units: str = "mm",
               content_sha256: str | None = None, kinds=KINDS,
               printed: PrintInfo | None = None) -> dict[str, list[Path]]:
    from . import as9102, qif, quote, traveler

    req_kinds = tuple(kinds)
    unknown = [k for k in req_kinds if k not in _ALL_KINDS]
    if unknown:
        raise ValueError(f"unknown export kind(s): {', '.join(unknown)}")
    if "quote" in req_kinds and shop is None:
        raise ValueError("quote export requires a shop config")
    routing = getattr(d, "routing", None)
    if "print" in req_kinds and (routing is None or getattr(routing, "print_spec", None) is None):
        raise ValueError("print export requires routing.print_spec")

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    out_resolved = out.resolve()
    pn = _safe_name_part(d.part.part_number, "part")
    rev_raw = (d.part.revision or "").strip()
    rev = _safe_name_part(rev_raw, "" if not rev_raw else "_")
    base = f"{pn}_rev{rev}"
    token = uuid.uuid4().hex
    res: dict[str, list[Path]] = {}
    staged: list[tuple[Path, Path]] = []
    temp_files: list[Path] = []

    try:
        forms = as9102.build_forms(d, shop, units, content_sha256=content_sha256,  # type: ignore[arg-type]
                                   printed=printed)
        if "fai_xlsx" in req_kinds:
            dst = _contained(out_resolved, out / f"{base}_AS9102.xlsx")
            tmp = _contained(out_resolved, out / f".{base}.{token}_AS9102.xlsx")
            temp_files.append(tmp)
            as9102.write_xlsx(forms, tmp, out_root=out_resolved)
            staged.append((tmp, dst))
            res["fai_xlsx"] = [dst]
        if "fai_csv" in req_kinds:
            csv_dir = _contained(out_resolved, out / f"{base}_AS9102")
            res["fai_csv"] = as9102.write_csv(forms, csv_dir, out_root=out_resolved)
        if "traveler" in req_kinds:
            dst = _contained(out_resolved, out / f"{base}_traveler.pdf")
            tmp = _contained(out_resolved, out / f".{base}.{token}_traveler.pdf")
            temp_files.append(tmp)
            traveler.write_traveler(d, tmp, shop, units,  # type: ignore[arg-type]
                                    content_sha256=content_sha256, printed=printed)
            staged.append((tmp, dst))
            res["traveler"] = [dst]
        if "qif" in req_kinds:
            qif_path = _contained(out_resolved, out / f"{base}.qif")
            res["qif"] = [qif.write_qif(d, qif_path, shop=shop, units=units, out_root=out_resolved)]  # type: ignore[arg-type]
        if "quote" in req_kinds:
            dst = _contained(out_resolved, out / f"{base}_quote.csv")
            tmp = _contained(out_resolved, out / f".{base}.{token}_quote.csv")
            temp_files.append(tmp)
            quote.write_quote_csv(d, shop, tmp)  # type: ignore[arg-type]
            staged.append((tmp, dst))
            res["quote"] = [dst]
        if "print" in req_kinds:
            from .printfiles import write_print_files

            d_print = d
            if pn != d.part.part_number or rev != d.part.revision:
                d_print = d.model_copy(update={"part": d.part.model_copy(update={"part_number": pn, "revision": rev})})
            zp = _contained(out_resolved, out / f"{base}_print.zip")
            tmp_zip = _contained(out_resolved, out / f".{base}.{token}_print.zip")
            temp_files.append(tmp_zip)
            with tempfile.TemporaryDirectory(dir=out_resolved, prefix=f".{base}_print_") as tmp_dir:
                print_dir = _contained(out_resolved, Path(tmp_dir))
                files = write_print_files([d_print], print_dir, shop)
                entries: list[tuple[str, Path]] = []
                seen_arcnames: set[str] = set()
                for paths in files.values():
                    for f in paths:
                        f_res = f.resolve()
                        _contained(print_dir.resolve(), f_res)
                        arcname = f_res.relative_to(print_dir.resolve()).as_posix()
                        if arcname in seen_arcnames:
                            raise ValueError(f"duplicate print archive entry: {arcname}")
                        seen_arcnames.add(arcname)
                        entries.append((arcname, f_res))
                entries.sort(key=lambda item: item[0])
                with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as z:
                    for arcname, f_res in entries:
                        zi = zipfile.ZipInfo(arcname, date_time=(1980, 1, 1, 0, 0, 0))
                        zi.compress_type = zipfile.ZIP_DEFLATED
                        zi.external_attr = 0o644 << 16
                        z.writestr(zi, f_res.read_bytes())
            staged.append((tmp_zip, zp))
            res["print"] = [zp]

        for tmp, dst in staged:
            _fsync_and_replace(tmp, dst)
        return res
    except BaseException:
        for tmp in temp_files:
            try:
                tmp.unlink(missing_ok=True)
            except OSError as exc:
                _LOG.debug("failed to unlink temp export %s: %s", tmp, exc)
        raise


def file_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def main(argv: list[str] | None = None) -> int:
    import argparse
    import datetime as _dt

    ap = argparse.ArgumentParser(prog="python -m mfgr.exports")
    ap.add_argument("draft", help="draft.json written by the pipeline")
    ap.add_argument("--out", required=True)
    ap.add_argument("--units", choices=("mm", "in"), default="mm")
    ap.add_argument("--shop", help="ShopConfig JSON (default: MFGR_SHOP_CONFIG or the demo shop)")
    ap.add_argument("--content-sha256", dest="content_sha256",
                    help="Explicit 64-hex content SHA-256 to bind into exported provenance")
    ap.add_argument("--kinds", nargs="+", choices=_ALL_KINDS,
                    help="Subset of export kinds to produce (default: standard kinds)")
    a = ap.parse_args(argv)
    draft_path = Path(a.draft)
    d = Draft.model_validate_json(draft_path.read_text(encoding="utf-8"))
    if a.shop:
        shop = ShopConfig.model_validate_json(Path(a.shop).read_text(encoding="utf-8"))
    else:
        from mfgr.pipeline import load_shop

        shop = load_shop()

    req_kinds = tuple(a.kinds) if a.kinds else KINDS
    draft_file_sha = file_sha256(draft_path)
    sha = a.content_sha256 or d.approval_sha256 or draft_file_sha
    routing = getattr(d, "routing", None)
    has_print = (routing is not None and getattr(routing, "print_spec", None) is not None) or ("print" in req_kinds)
    printed = PrintInfo(printed_at=_dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")) if has_print else None
    for kind, paths in export_all(d, a.out, shop, a.units, content_sha256=sha, kinds=req_kinds, printed=printed).items():
        for p in paths:
            print(f"{kind}: {p}")
    return 0
