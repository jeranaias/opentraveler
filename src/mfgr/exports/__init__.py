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

from pathlib import Path

from mfgr.model import Draft, ShopConfig

from ._common import PrintInfo

__all__ = ["EXTRA_KINDS", "KINDS", "PrintInfo", "export_all", "file_sha256", "main"]

KINDS = ("fai_xlsx", "fai_csv", "traveler", "qif", "quote")
#: on request only (they read the model): a printed part's print files, zipped
EXTRA_KINDS = ("print",)


def export_all(d: Draft, out_dir: str | Path, shop: ShopConfig | None = None, units: str = "mm",
               content_sha256: str | None = None, kinds=KINDS,
               printed: PrintInfo | None = None) -> dict[str, list[Path]]:
    from . import as9102, qif, quote, traveler

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    base = f"{d.part.part_number}_rev{d.part.revision}"
    res: dict[str, list[Path]] = {}
    forms = as9102.build_forms(d, shop, units, content_sha256=content_sha256,  # type: ignore[arg-type]
                               printed=printed)
    if "fai_xlsx" in kinds:
        res["fai_xlsx"] = [as9102.write_xlsx(forms, out / f"{base}_AS9102.xlsx")]
    if "fai_csv" in kinds:
        res["fai_csv"] = as9102.write_csv(forms, out / f"{base}_AS9102")
    if "traveler" in kinds:
        res["traveler"] = [traveler.write_traveler(d, out / f"{base}_traveler.pdf", shop, units,  # type: ignore[arg-type]
                                                   content_sha256=content_sha256, printed=printed)]
    if "qif" in kinds:
        res["qif"] = [qif.write_qif(d, out / f"{base}.qif")]
    if "quote" in kinds and shop is not None:
        res["quote"] = [quote.write_quote_csv(d, shop, out / f"{base}_quote.csv")]
    if "print" in kinds and d.routing.print_spec is not None:
        import zipfile

        from .printfiles import write_print_files

        files = write_print_files([d], out / f"{base}_print", shop)
        zp = out / f"{base}_print.zip"
        with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
            for paths in files.values():
                for f in paths:
                    z.write(f, f.name)
        res["print"] = [zp]
    return res


def file_sha256(path: str | Path) -> str:
    import hashlib

    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m mfgr.exports")
    ap.add_argument("draft", help="draft.json written by the pipeline")
    ap.add_argument("--out", required=True)
    ap.add_argument("--units", choices=("mm", "in"), default="mm")
    ap.add_argument("--shop", help="ShopConfig JSON (default: MFGR_SHOP_CONFIG or the demo shop)")
    a = ap.parse_args(argv)
    d = Draft.model_validate_json(Path(a.draft).read_text(encoding="utf-8"))
    if a.shop:
        shop = ShopConfig.model_validate_json(Path(a.shop).read_text(encoding="utf-8"))
    else:
        from mfgr.pipeline import load_shop

        shop = load_shop()
    import datetime as _dt

    printed = PrintInfo(printed_at=_dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    for kind, paths in export_all(d, a.out, shop, a.units, printed=printed).items():
        for p in paths:
            print(f"{kind}: {p}")
    return 0
