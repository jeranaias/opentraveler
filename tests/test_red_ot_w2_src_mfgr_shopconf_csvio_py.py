"""Regression tests for OT-W2-SHOPCONF-CSVIO-PY.

Covers:
* REM-OT-1534: TOOL_COLS tracks ShopTool.model_fields and round-trips dynamically
* REM-OT-1538: forms_text preserves full float precision via repr/_g
* REM-OT-1537: unrecognized rates_include_overhead boolean tokens report explicit problems
* REM-OT-1539: raw-row lookup normalizes id/code keys and flags unmatched rows
* REM-OT-1540: replace mode does not resurrect stale or CSV-carried physics keys from prev
* REM-OT-1536: fractional/negative axes are rejected rather than int(float(...))-truncated
* REM-OT-1535: empty cutting_class/carbon_item cells preserve prior values (and <clear> clears)
"""

from __future__ import annotations

from mfgr.model import ShopTool, StockForm, StockKind
from mfgr.shopconf import csvio
from mfgr.shopconf.store import diff_section, seed_shop
from mfgr.shopconf.validate import with_section


def test_tool_cols_match_shop_tool_model_fields_and_round_trip():
    assert csvio.TOOL_COLS == list(ShopTool.model_fields)
    shop = seed_shop()
    exported = csvio.export_csv(shop, "tools")
    rows, probs = csvio.import_csv(shop, "tools", exported, mode="replace")
    assert probs == []
    assert diff_section(shop, with_section(shop, "tools", rows), "tools") == {
        "added": [], "removed": [], "changed": {},
    }

    # Merge preserves existing optional fields when cell is empty, and <clear> clears them
    seeded_tools = [
        ShopTool(id="T-CUST", name="Custom tool", kind="drill", diameter_mm=5.5, carbon_item="CB-55"),
        *shop.tools,
    ]
    s2 = shop.model_copy(update={"tools": seeded_tools})
    merged, mprobs = csvio.import_csv(
        s2, "tools", "id,name,kind,diameter_mm,carbon_item\nT-CUST,,drill,,\n", mode="merge",
    )
    assert mprobs == []
    cust = next(t for t in merged if t.id == "T-CUST")
    assert cust.name == "Custom tool" and cust.diameter_mm == 5.5 and cust.carbon_item == "CB-55"

    cleared, cprobs = csvio.import_csv(
        s2, "tools", "id,name,kind,diameter_mm,carbon_item\nT-CUST,Custom tool,drill,5.5,<clear>\n", mode="merge",
    )
    assert cprobs == []
    assert next(t for t in cleared if t.id == "T-CUST").carbon_item is None


def test_forms_text_round_trips_sub_mm_and_large_sizes_without_truncation():
    forms = [
        StockForm(form=StockKind.sheet, sizes_mm=[0.001234567, 0.123456789]),
        StockForm(form=StockKind.plate, sizes_mm=[12.3456789, 1234567.89]),
    ]
    text = csvio.forms_text(forms)
    assert "0.001234567" in text and "12.3456789" in text and "1234567.89" in text
    assert csvio.parse_forms(text) == forms


def test_unrecognized_rates_include_overhead_reports_problem_and_preserves_prev():
    shop = seed_shop()
    wcs = [
        shop.work_centers[0].model_copy(update={"rates_include_overhead": True}),
        *shop.work_centers[1:],
    ]
    s2 = shop.model_copy(update={"work_centers": wcs})
    csv_text = (
        "id,name,kind,process_id,env_x_mm,env_y_mm,env_z_mm,"
        "labor_rate_per_hr,machine_rate_per_hr,default_setup_min,rates_include_overhead\n"
        "\n"
        "SAW-01,Horizontal bandsaw,saw,PRC-SAW,330,450,6000,30.73,2.24,10,maybe\n"
    )
    rows, probs = csvio.import_csv(s2, "work_centers", csv_text, mode="merge")
    assert any("line 3:" in p and "rates_include_overhead" in p and "'maybe'" in p for p in probs), probs
    saw = next(w for w in rows if w.id == "SAW-01")
    assert saw.rates_include_overhead is True

    rows_no, probs_no = csvio.import_csv(
        s2, "work_centers", csv_text.replace("maybe", "no"), mode="merge",
    )
    assert probs_no == []
    assert next(w for w in rows_no if w.id == "SAW-01").rates_include_overhead is False


def test_fractional_and_negative_axes_are_rejected():
    shop = seed_shop()
    for bad_axes in ("3.5", "3.0", "-2", "abc"):
        csv_text = (
            "id,name,kind,process_id,env_x_mm,env_y_mm,env_z_mm,"
            "labor_rate_per_hr,machine_rate_per_hr,default_setup_min,spindle_kw,axes\n"
            "\n"
            f"VMC-01,VMC,mill_3ax,PRC-MILL,762,406,508,38.97,18.29,30,15,{bad_axes}\n"
        )
        rows, probs = csvio.import_csv(shop, "work_centers", csv_text, mode="merge")
        assert any("line 3:" in p and "axes" in p and bad_axes in p for p in probs), (bad_axes, probs)
        vmc = next(w for w in rows if w.id == "VMC-01")
        assert vmc.axes is None  # update skipped on invalid axes, never truncated to 3 or -2


def test_replace_mode_does_not_resurrect_stale_physics_keys():
    shop = seed_shop()
    wcs = [
        shop.work_centers[1].model_copy(update={
            "physics": {"spindle_kw": 15.0, "fixture_min": 25.0, "stale_key": 99.0, "sub_spindle": False},
        }),
        *shop.work_centers[2:],
    ]
    s2 = shop.model_copy(update={"work_centers": [shop.work_centers[0], *wcs]})
    csv_text = (
        "id,name,kind,process_id,env_x_mm,env_y_mm,env_z_mm,"
        "labor_rate_per_hr,machine_rate_per_hr,default_setup_min,spindle_kw,fixture_min\n"
        "VMC-01,VMC,mill_3ax,PRC-MILL,762,406,508,38.97,18.29,30,18,\n"
    )
    rows_rep, probs_rep = csvio.import_csv(s2, "work_centers", csv_text, mode="replace")
    assert probs_rep == []
    phys_rep = rows_rep[0].physics or {}
    assert phys_rep.get("spindle_kw") == 18.0
    assert "fixture_min" not in phys_rep
    assert "stale_key" not in phys_rep
    assert phys_rep.get("sub_spindle") is False  # non-CSV WorkCenterData field retained

    rows_mrg, probs_mrg = csvio.import_csv(s2, "work_centers", csv_text, mode="merge")
    assert probs_mrg == []
    vmc_mrg = next(w for w in rows_mrg if w.id == "VMC-01")
    assert (vmc_mrg.physics or {}).get("fixture_min") == 25.0


def test_empty_material_cutting_class_and_carbon_item_preserve_prior_values():
    shop = seed_shop()
    mats = [
        shop.materials[0].model_copy(update={"cutting_class": "AL6061-T6", "carbon_item": "CB-AL6061"}),
        *shop.materials[1:],
    ]
    s2 = shop.model_copy(update={"materials": mats})
    csv_text = (
        "code,name,density_g_cm3,machinability,cutting_class,carbon_item\n"
        "AL6061-T6,Aluminum 6061-T6,2.7,1.0,,\n"
    )
    rows, probs = csvio.import_csv(s2, "materials", csv_text, mode="merge")
    assert probs == []
    al = rows[0]
    assert al.cutting_class == "AL6061-T6" and al.carbon_item == "CB-AL6061"

    clear_csv = (
        "code,name,density_g_cm3,machinability,cutting_class,carbon_item\n"
        "AL6061-T6,Aluminum 6061-T6,2.7,1.0,<clear>,<clear>\n"
    )
    rows_clr, probs_clr = csvio.import_csv(s2, "materials", clear_csv, mode="merge")
    assert probs_clr == []
    assert rows_clr[0].cutting_class is None and rows_clr[0].carbon_item is None


def test_normalized_raw_row_lookup_handles_unstripped_monkeypatched_rows(monkeypatch):
    shop = seed_shop()
    mats = [
        shop.materials[0].model_copy(update={"carbon_item": "CB-KEEP", "aliases": ["6061"]}),
        *shop.materials[1:],
    ]
    s2 = shop.model_copy(update={"materials": mats})
    monkeypatch.setattr(
        csvio, "_rows",
        lambda _src: [{" CODE ": " AL6061-T6 ", "aliases": "6061;AL 6061", "carbon_item": ""}],
    )
    rows, probs = csvio.import_csv(
        s2, "materials",
        "code,name,density_g_cm3,machinability\nAL6061-T6,Aluminum 6061-T6,2.7,1.0\n",
        mode="merge",
    )
    assert probs == []
    assert rows[0].carbon_item == "CB-KEEP" and rows[0].aliases == ["6061", "AL 6061"]

    # If raw row cannot be matched to parsed id/code, report explicit problem rather than silently dropping
    monkeypatch.setattr(csvio, "_rows", lambda _src: [{"code": "OTHER", "aliases": "x"}])
    _rows_miss, probs_miss = csvio.import_csv(
        s2, "materials",
        "code,name,density_g_cm3,machinability\nAL6061-T6,Aluminum 6061-T6,2.7,1.0\n",
        mode="merge",
    )
    assert any("could not match raw CSV row" in p for p in probs_miss), probs_miss
