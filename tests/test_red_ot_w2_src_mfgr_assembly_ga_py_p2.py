"""Wave 2 regression tests for src/mfgr/assembly/ga.py Part 2 (OT-W2-ASSEMBLY-GA-PY-P2)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from mfgr.assembly import draft as D, ga


def test_write_ga_atomic_cleanup_dynamic_date_and_refresh_return_rem_ot_0323_0319_0318(tmp_path: Path) -> None:
    d, meshes, shop = ga.example_ga_platform()
    with patch.object(ga, "write_dxf", side_effect=OSError("disk full")):
        with pytest.raises(OSError, match="disk full"):
            ga.write_general_arrangement(d, meshes, tmp_path / "fail_out", shop=shop, date="2026-01-01")
    # Failed write must leave zero partial SVG/PDF/DXF/tmp files behind
    assert list((tmp_path / "fail_out").iterdir()) == []

    # Dynamic date default resolves without hardcoded 2026-01-01 when draft.created_at is absent
    d.created_at = ""
    expected_today = datetime.now(timezone.utc).date().isoformat()
    res_dyn = ga.general_arrangement_sheet(d, meshes, shop=shop)
    assert expected_today in res_dyn.summary["texts"]
    assert "2026-01-01" not in res_dyn.summary["texts"]

    # example_ga_platform assigns D.refresh(...) return value
    sentinal_marker = "REFRESHED_REV"
    def _fake_refresh(draft_arg, *args, **kwargs):
        copy_d = draft_arg.model_copy(deep=True)
        copy_d.project = sentinal_marker
        return copy_d

    with patch.object(D, "refresh", side_effect=_fake_refresh):
        d2, _, _ = ga.example_ga_platform()
    assert d2.project == sentinal_marker
