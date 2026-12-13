"""Regression tests for OT-W2-SHOPIO-SHOP-CSV-PY.

Covers:
* REM-OT-1594: decode errors and oversized CSVs yield ShopCsvError/problems, not UnicodeDecodeError
* REM-OT-1595: binary streams (BytesIO / rb files) and bytes decode properly; bad types raise TypeError
* REM-OT-1592: NaN/inf and European comma decimals ('1,5') are rejected while '1,250.50' works
* REM-OT-1593: envelope column contract reconciled with required checks and header-aware error names
* REM-OT-1591: real CSV line numbers stay accurate across blank and multi-line rows
* REM-OT-1598: BUILTIN_KINDS imported at module scope, not inside per-row loop
* REM-OT-1597: load_shop_csv normalizes & runs validate.problems; write_shop_json gates & stamps schema
* REM-OT-1596: write_shop_json writes atomically without leaving temp/partial files
"""

from __future__ import annotations

import ast
import io
import json
from pathlib import Path

import pytest

from mfgr.shopio import shop_csv

_WC_HDR = (
    "id,name,kind,process_id,process_name,env_x_mm,env_y_mm,env_z_mm,"
    "labor_rate_per_hr,machine_rate_per_hr,default_setup_min,spindle_kw\n"
)
_MAT_HDR = "code,name,density_g_cm3,machinability\n"


def test_invalid_utf8_and_oversized_csv_do_not_leak_decode_errors(tmp_path, monkeypatch):
    bad_file = tmp_path / "bad.csv"
    bad_file.write_bytes(b"\xff\xfe\x00\x80")
    mats, probs = shop_csv.parse_materials(bad_file)
    assert mats == [] and probs and "UTF-8" in probs[0]

    with pytest.raises(shop_csv.ShopCsvError, match="UTF-8"):
        shop_csv.load_shop_csv(bad_file, _MAT_HDR + "AL6061,6061,2.7,1.0\n")

    monkeypatch.setattr(shop_csv, "MAX_CSV_BYTES", 32)
    big_wcs, big_probs = shop_csv.parse_materials(_MAT_HDR + "AL6061,6061-Aluminum,2.7,1.0\n")
    assert big_wcs == [] and big_probs and "exceeds maximum allowed size" in big_probs[0]


def test_binary_streams_decode_and_unsupported_types_raise_type_error(tmp_path):
    csv_bytes = ("\ufeff" + _MAT_HDR + "AL6061,6061-T6,2.7,1.0\n").encode("utf-8")
    mats_bio, probs_bio = shop_csv.parse_materials(io.BytesIO(csv_bytes))
    assert probs_bio == [] and [m.code for m in mats_bio] == ["AL6061"]

    p = tmp_path / "mats.csv"
    p.write_bytes(csv_bytes)
    with p.open("rb") as rbf:
        mats_rb, probs_rb = shop_csv.parse_materials(rbf)
    assert probs_rb == [] and [m.code for m in mats_rb] == ["AL6061"]

    with pytest.raises(TypeError):
        shop_csv._rows(12345)  # type: ignore[arg-type]


def test_nan_inf_and_comma_decimals_are_rejected():
    mat_csv = (
        _MAT_HDR
        + 'M-NAN,Bad NaN,NaN,1.0\n'
        + 'M-INF,Bad Inf,inf,1.0\n'
        + 'M-COMMA,Euro comma,"1,5",1.0\n'
    )
    mats, probs = shop_csv.parse_materials(mat_csv)
    assert mats == []
    assert any("must be a finite number" in p for p in probs)
    assert any("is not a number" in p for p in probs)

    # Valid US thousands comma is accepted on work center rates
    wc_csv = _WC_HDR + 'VMC-01,VMC,mill_3ax,MILL,Milling,762,406,508,"1,250.50",65,30,15\n'
    wcs, wc_probs = shop_csv.parse_work_centers(wc_csv)
    assert wc_probs == [] and wcs[0].labor_rate_per_hr == 1250.5


def test_envelope_errors_report_exact_missing_header_column():
    wc_csv = (
        "id,name,kind,process_id,env_x_mm,env_y_mm,env_z_mm,"
        "labor_rate_per_hr,machine_rate_per_hr,default_setup_min,spindle_kw\n"
        "VMC-01,VMC,mill_3ax,MILL,,406,508,42,65,30,15\n"
    )
    wcs, probs = shop_csv.parse_work_centers(wc_csv)
    assert wcs == [] and any("env_x_mm is empty" in p for p in probs), probs

    wc_no_env = (
        "id,name,kind,process_id,labor_rate_per_hr,machine_rate_per_hr,default_setup_min,spindle_kw\n"
        "VMC-01,VMC,mill_3ax,MILL,42,65,30,15\n"
    )
    wcs2, probs2 = shop_csv.parse_work_centers(wc_no_env)
    assert wcs2 == [] and any("missing env_x" in p for p in probs2), probs2


def test_line_numbers_stay_accurate_after_blank_and_multiline_rows():
    mat_csv = (
        "code,name,density_g_cm3,machinability\n"   # line 1
        "\n"                                        # line 2 (blank)
        ",,,\n"                                     # line 3 (comma-blank)
        'AL6061,"Aluminum\n6061",2.7,1.0\n'         # lines 4-5 (multiline)
        "BAD,Bad Mat,notnum,1.0\n"                  # line 6
    )
    mats, probs = shop_csv.parse_materials(mat_csv)
    assert [m.code for m in mats] == ["AL6061"]
    assert len(probs) == 1 and probs[0].startswith("line 6:"), probs


def test_builtin_kinds_imported_at_module_scope_not_inside_loop():
    src = Path(shop_csv.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "parse_work_centers":
            for inner in ast.walk(node):
                if isinstance(inner, ast.ImportFrom) and inner.module == "mfgr.families":
                    raise AssertionError("BUILTIN_KINDS must not be imported inside parse_work_centers loop")


def test_load_shop_csv_normalizes_and_validates_and_write_shop_json_is_atomic(tmp_path, monkeypatch):
    wc_csv = _WC_HDR + "VMC-01,VMC,mill_3ax,MILL,Milling,762,406,508,42,65,30,15\n"
    mat_csv = _MAT_HDR + "AL6061,6061-T6,2.7,1.0\n"

    shop = shop_csv.load_shop_csv(wc_csv, mat_csv, name="Direct Shop")
    assert shop.processes and shop.drafting is not None

    with pytest.raises(shop_csv.ShopCsvError, match="machining rules"):
        shop_csv.load_shop_csv(wc_csv, mat_csv, name="Direct Shop", rules=["final_inspect"])

    out = tmp_path / "shop.json"
    shop_csv.write_shop_json(shop, out)
    raw = json.loads(out.read_text(encoding="utf-8"))
    assert raw["schema_version"] == 1

    # Invalid shop config rejected before writing
    bad_shop = shop.model_copy(update={"name": "   "})
    bad_out = tmp_path / "bad.json"
    with pytest.raises(shop_csv.ShopCsvError, match="shop needs a name"):
        shop_csv.write_shop_json(bad_shop, bad_out)
    assert not bad_out.exists()

    # Atomic replace leaves no stray temp files on write error
    monkeypatch.setattr("mfgr.shopconf.store.os.replace", lambda *_a: (_ for _ in ()).throw(OSError("replace failed")))
    with pytest.raises(OSError, match="replace failed"):
        shop_csv.write_shop_json(shop, tmp_path / "atomic.json")
    assert not (tmp_path / "atomic.json").exists()
    assert not list(tmp_path.glob(".shop-*.json"))
