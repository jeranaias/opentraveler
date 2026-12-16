"""Regression tests for OT-W2-SHOPCONF-STORE-PY.

Covers:
* REM-OT-1559: default_drafting matches mfgr.inspection.tolerances and fails loudly on ImportError
* REM-OT-1560: seed_shop disambiguates colliding finish slugs so no WC loses its Finish row
* REM-OT-1561: ShopFile.load supports readonly=True and non-fatal fallback on unwritable seed paths
* REM-OT-1557: ShopFile.load invalidates cache on same-size external writes via st_ctime_ns + st_ino
* REM-OT-1558: ShopFile.write fsyncs and publishes group/world-readable mode respecting umask
* REM-OT-1556: _rows_by_key rejects duplicate/empty keys and diff_section surfaces anomalies
"""

from __future__ import annotations

import os
import stat
import sys

import pytest

from mfgr.inspection import tolerances as tol
from mfgr.model import Material, WorkCenter
from mfgr.routing.shop import demo_shop
from mfgr.shopconf.store import (ShopConfigError, ShopFile, _rows_by_key, default_drafting, diff_section, is_empty,
                                 seed_shop)


def test_default_drafting_matches_tolerances_and_fails_loudly_on_import_error(monkeypatch):
    prof = default_drafting()
    assert len(prof.angles) == len(tol.ANGLE_STEPS)
    assert prof.bend_deg == tol.SHEET_BEND_DEG

    monkeypatch.setitem(sys.modules, "mfgr.inspection.tolerances", None)
    with pytest.raises(ShopConfigError, match="tolerances"):
        default_drafting()


def test_seed_shop_disambiguates_colliding_finish_slugs(monkeypatch):
    base = demo_shop()
    extra_wc = WorkCenter(
        id="OSP-ANOD-2", name="Outside: anodize", process_id="PRC-OSP-ANOD2",
        process_name="Anodize line 2", kind="outside", max_envelope_mm=(1000, 500, 500),
        labor_rate_per_hr=0.0, machine_rate_per_hr=0.0, default_setup_min=0.0,
    )
    monkeypatch.setattr(
        "mfgr.routing.shop.demo_shop",
        lambda: base.model_copy(update={"work_centers": [*base.work_centers, extra_wc]}),
    )
    seeded = seed_shop()
    wc_ids = [f.work_center_id for f in seeded.finishes]
    assert "OSP-ANOD" in wc_ids and "OSP-ANOD-2" in wc_ids
    assert len({f.id for f in seeded.finishes}) == len(seeded.finishes)


def test_shop_file_readonly_and_unwritable_seed_fallback(tmp_path):
    p_ro = tmp_path / "readonly" / "shop.json"
    sf_ro = ShopFile(p_ro)
    loaded_ro = sf_ro.load(readonly=True)
    assert loaded_ro.work_centers and not p_ro.exists()

    # A regular file blocking parent directory triggers OSError when attempting to mkdir/write
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("file", encoding="utf-8")
    sf_blocked = ShopFile(blocker / "shop.json")
    loaded_fb = sf_blocked.load()
    assert loaded_fb.work_centers and loaded_fb.drafting is not None


def test_shop_file_cache_invalidates_on_same_size_external_replace_with_same_mtime(tmp_path):
    p = tmp_path / "shop.json"
    sf = ShopFile(p)
    s0 = sf.load()
    # Build two equal-length distinct shop names so file byte size stays identical
    s1 = s0.model_copy(update={"name": "Alpha-Shop"})
    s2 = s0.model_copy(update={"name": "Bravo-Shop"})
    sf.write(s1)
    assert sf.load().name == "Alpha-Shop"
    st1 = p.stat()

    # Externally replace via temp file with same content length AND explicitly preserve mtime_ns
    tmp_ext = tmp_path / "ext.json"
    ShopFile(tmp_ext).write(s2)
    os.utime(tmp_ext, ns=(st1.st_atime_ns, st1.st_mtime_ns))
    os.replace(tmp_ext, p)
    assert p.stat().st_size == st1.st_size
    assert sf.load().name == "Bravo-Shop"


def test_shop_file_write_publishes_readable_permissions(tmp_path):
    p = tmp_path / "shop.json"
    sf = ShopFile(p)
    old_umask = os.umask(0o022)
    try:
        sf.write(seed_shop())
    finally:
        os.umask(old_umask)
    mode = stat.S_IMODE(p.stat().st_mode)
    assert mode == 0o644


def test_rows_by_key_and_diff_section_surface_duplicates_and_null_keys():
    with pytest.raises(ShopConfigError, match="duplicate"):
        _rows_by_key([{"id": "VMC-01", "v": 1}, {"id": "VMC-01", "v": 2}], "id")
    with pytest.raises(ShopConfigError, match="empty"):
        _rows_by_key([{"id": ""}], "id")
    with pytest.raises(ShopConfigError, match="empty"):
        _rows_by_key([{"id": None}], "id")

    base = seed_shop()
    m1 = Material(code="DUP", name="First", density_g_cm3=2.7, machinability=1.0)
    m2 = Material(code="DUP", name="Second", density_g_cm3=7.8, machinability=0.5)
    old = base.model_copy(update={"materials": [m1, m2]})
    new = base.model_copy(update={"materials": [m2]})
    d = diff_section(old, new, "materials")
    assert not is_empty(d)
    assert d["removed"] == ["DUP#dup2"]
    assert "DUP" in d["changed"]
    assert "DUP" in d["anomalies"]["old_duplicate_keys"]
