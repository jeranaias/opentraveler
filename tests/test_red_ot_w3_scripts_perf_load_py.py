"""Regression tests for scripts/perf_load.py (OT-W3-SCRIPTS-PERF-LOAD-PY)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MOD_PATH = ROOT / "scripts" / "perf_load.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("scripts_perf_load", MOD_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["scripts_perf_load"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_sys_path_and_hooked_copy_validation(tmp_path):
    before = list(sys.path)
    pl = _load_mod()
    if str(ROOT) not in before:
        assert sys.path[0] != str(ROOT)

    bad_src = tmp_path / "no_header.step"
    bad_src.write_text("ISO-10303-21;\nDATA;\nENDSEC;\n", encoding="utf-8")
    with pytest.raises(ValueError, match="HEADER;"):
        pl.hooked_copy(bad_src, tmp_path / "out.step", "crash:sectioning")

    good_src = tmp_path / "good.step"
    good_src.write_text("ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\n", encoding="utf-8")
    with pytest.raises(ValueError, match="MFGR_TEST_HOOK"):
        pl.hooked_copy(good_src, tmp_path / "out.step", "bad token with space")

    hooked = tmp_path / "hooked.step"
    pl.hooked_copy(good_src, hooked, "crash:sectioning")
    assert "/* MFGR_TEST_HOOK=crash:sectioning */" in hooked.read_text(encoding="utf-8")


def test_main_arg_validation_pruning_provenance_isolation_and_sorting(tmp_path, monkeypatch):
    pl = _load_mod()

    # Negative n_synth rejected
    with pytest.raises(SystemExit):
        pl.main(["--n", "1", "--faceted", "2", "--out", str(tmp_path / "bad")])

    out = tmp_path / "load_out"
    parts = out / "parts"
    parts.mkdir(parents=True)
    stale = parts / "PERF-STALE-99.step"
    stale.write_text("stale", encoding="utf-8")

    seen_dirs: list[str] = []

    def _fake_run_all(fn, args, workers):
        for idx, seed, synth_root in args:
            task_dir = Path(synth_root) / f"task-{idx:04d}"
            seen_dirs.append(str(task_dir))
            if idx == 1:
                # Simulate one corrupt synth job result
                yield {"index": idx, "truth": {}}
                continue
            p_dir = task_dir / "parts"
            p_dir.mkdir(parents=True, exist_ok=True)
            step = p_dir / f"TB-{idx}.step"
            step.write_text("ISO-10303-21;\nHEADER;\nFILE_NAME('x');\nENDSEC;\nDATA;\nENDSEC;\n", encoding="utf-8")
            yield {
                "index": idx,
                "synth_dir": str(task_dir),
                "truth": {
                    "step_file": step.name,
                    "family": "plate",
                    "part_input": {"description": "Plate", "material": "AL6061-T6", "quantity": 5},
                },
            }

    import testbench.pool as pool_mod

    monkeypatch.setattr(pool_mod, "run_all", _fake_run_all)

    rc = pl.main(["--n", "5", "--faceted", "1", "--workers", "1", "--out", str(out)])
    assert rc == 1  # partial error recorded cleanly while manifest still written
    assert not stale.exists()
    assert len(set(seen_dirs)) == len(seen_dirs) == 2

    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    # Sorted globally AFTER mesh and hook entries are added
    pns = [m["part_number"] for m in manifest]
    assert pns == sorted(pns)
    assert "PERF-HOOK-CRASH" in pns and "PERF-MESH-00" in pns
    for m in manifest:
        assert not Path(m["file"]).is_absolute()
        assert m["file"].startswith("parts/")
        assert m["units"] == "mm"
        expected_sha = hashlib.sha256((out / m["file"]).read_bytes()).hexdigest()
        assert m["sha256"] == expected_sha
