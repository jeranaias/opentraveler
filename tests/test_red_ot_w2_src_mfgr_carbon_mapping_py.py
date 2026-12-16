"""Regression tests for src/mfgr/carbon/mapping.py (Wave 2: REM-OT-0559..REM-OT-0564)."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.carbon import mapping as m  # noqa: E402
from mfgr.carbon.mapping import (  # noqa: E402
    MAX_MAPPING_BYTES,
    STOCK_FLAG,
    MappingConfigError,
    document_names,
    drawing_review,
    load_mapping,
    overhead_rate,
    shop_overhead,
    stock_spec,
)
from test_carbon_db_release import SHOP, make_draft  # noqa: E402


def test_load_mapping_raises_typed_error_for_missing_corrupt_or_oversized(tmp_path):
    """REM-OT-0564: Missing, corrupt, schema-invalid, or oversized mapping files raise MappingConfigError."""
    missing = tmp_path / "does_not_exist.json"
    with pytest.raises(MappingConfigError, match="does_not_exist"):
        load_mapping(missing)

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    with pytest.raises(MappingConfigError, match="bad.json"):
        load_mapping(bad_json)

    huge = tmp_path / "huge.json"
    huge.write_bytes(b" " * (MAX_MAPPING_BYTES + 16))
    with pytest.raises(MappingConfigError, match="huge.json"):
        load_mapping(huge)


def test_stock_spec_rejects_invalid_or_non_positive_dims():
    """REM-OT-0563: Non-positive, non-finite, or wrong-length stock_size_mm returns a stock flag."""
    d = make_draft("MAP-STOCK")
    for bad in ((0.0, 10.0, 10.0), (10.0, -5.0, 2.0), (math.nan, 10.0, 10.0)):
        bad_d = d.model_copy(update={"geometry": d.geometry.model_copy(update={"stock_size_mm": bad})})
        spec, flag = stock_spec(bad_d, SHOP)
        assert spec is None
        assert flag is not None and flag.startswith(STOCK_FLAG)

    # Also guard runtime-mutated / missing / short tuples
    short_geo = d.geometry.model_copy(update={"stock_size_mm": (10.0, 20.0)})  # type: ignore[arg-type]
    short_d = d.model_copy(update={"geometry": short_geo})
    spec, flag = stock_spec(short_d, SHOP)
    assert spec is None and flag is not None and flag.startswith(STOCK_FLAG)


def test_overhead_rate_and_shop_overhead_agree_for_all_inputs():
    """REM-OT-0562: shop_overhead and overhead_rate share one strict coercion rule."""
    wc = SHOP.work_centers[0]
    for bad_val, expected_shop, expected_rate in [
        ("28.5", None, 0.0),
        (True, None, 0.0),
        (-10.0, None, 0.0),
        (math.nan, None, 0.0),
        (math.inf, None, 0.0),
        (None, None, 0.0),
        (25, 25.0, 25.0),
        (0, 0.0, 0.0),
    ]:
        w = wc.model_copy(update={"physics": {"overhead_rate_per_hr": bad_val}})
        assert shop_overhead(w) == expected_shop
        assert overhead_rate(w) == expected_rate


def test_reviews_cache_is_bounded_and_handles_missing_svg_toctou(tmp_path, monkeypatch):
    """REM-OT-0560 & REM-OT-0561: _REVIEWS evicts old entries and handles OSError during stat()."""
    from mfgr.model import Confidence

    monkeypatch.setattr(m, "_REVIEWS_MAXSIZE", 3)
    m._REVIEWS.clear()

    d = make_draft("MAP-REV")
    for i in range(5):
        svg = tmp_path / f"s{i}.svg"
        svg.write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
        di = d.model_copy(
            update={
                "drawing": d.drawing.model_copy(
                    update={"svg_path": str(svg), "confidence": Confidence(score=1.0, ready=True)}
                )
            }
        )
        drawing_review(di)
    assert len(m._REVIEWS) <= 3

    # Simulate TOCTOU: is_file() returns True, then stat() raises FileNotFoundError
    svg_gone = tmp_path / "gone.svg"
    svg_gone.write_text("<svg/>", encoding="utf-8")
    d_gone = d.model_copy(
        update={
            "drawing": d.drawing.model_copy(
                update={"svg_path": str(svg_gone), "confidence": Confidence(score=1.0, ready=True)}
            )
        }
    )
    orig_stat = Path.stat

    def racing_stat(self, *args, **kwargs):
        if self.name == "gone.svg":
            raise FileNotFoundError("vanished between is_file and stat")
        return orig_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", racing_stat)
    ok, why = drawing_review(d_gone)
    assert not ok and "no drawing SVG" in why


def test_document_names_rejects_traversal_and_sanitizes_tokens(tmp_path):
    """REM-OT-0559: Untrusted part_number/revision cannot inject path traversal into document names."""
    step = tmp_path / "part.step"
    step.write_bytes(b"ISO-10303-21;")
    d = make_draft("MAP-DOC")
    evil = d.model_copy(
        update={"part": d.part.model_copy(update={"part_number": "../../etc/passwd", "step_path": str(step)})}
    )
    with pytest.raises(ValueError):
        document_names(evil, drawing_ok=False)

    evil_rev = d.model_copy(
        update={"part": d.part.model_copy(update={"revision": "..\\..\\bad", "step_path": str(step)})}
    )
    with pytest.raises(ValueError):
        document_names(evil_rev, drawing_ok=False)

    slash_part = d.model_copy(
        update={"part": d.part.model_copy(update={"part_number": "PN/100.A", "revision": "R/1", "step_path": str(step)})}
    )
    names = document_names(slash_part, drawing_ok=False)
    assert list(names) == ["PN-100-A_revR-1_model.step"]
