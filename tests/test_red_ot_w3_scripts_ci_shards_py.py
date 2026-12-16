"""Regression tests for scripts/ci_shards.py (OT-W3-SCRIPTS-CI-SHARDS-PY)."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MOD_PATH = ROOT / "scripts" / "ci_shards.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("scripts_ci_shards", MOD_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["scripts_ci_shards"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_load_raises_on_missing_or_corrupt_and_pick_dedupes(tmp_path, monkeypatch):
    cs = _load_mod()
    with pytest.raises(OSError):
        cs.load(tmp_path / "missing.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ValueError):
        cs.load(bad)

    # pick deduplicates duplicate node ids
    got = cs.pick(["a.py::t1", "a.py::t1", "b.py::t2"], 1, 1, {"a.py::t1": 5.0, "b.py::t2": 1.0})
    assert got == ["a.py::t1", "b.py::t2"]

    # CLI pick fails on corrupt/missing durations (exit 2) and on empty stdin (exit 3)
    monkeypatch.setattr(sys, "argv", ["ci_shards.py", "pick", "--shard", "1", "--of", "2", "--durations", str(bad)])
    assert cs.main() == 2

    good = tmp_path / "dur.json"
    good.write_text(json.dumps({"tests/test_exports.py::t1": 1.0}), encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", io.StringIO("not a node id\n\n"))
    monkeypatch.setattr(sys, "argv", ["ci_shards.py", "pick", "--shard", "1", "--of", "2", "--durations", str(good)])
    assert cs.main() == 3


def test_node_id_empty_classname_parts_and_update_hardening(tmp_path):
    cs = _load_mod()
    el = ET.Element("testcase", classname=".tests..test_exports", name="test_x", time="1.5")
    nid = cs.node_id(el)
    assert nid == "tests/test_exports.py::test_x"

    el_empty = ET.Element("testcase", classname="...", name="test_x")
    assert cs.node_id(el_empty) is None

    # Duplicate report path, bad time attribute, malformed XML, and entity bomb
    rep1 = tmp_path / "r1.xml"
    rep1.write_text(
        '<testsuite>'
        '<testcase classname="tests.test_exports" name="test_a" time="2.0"/>'
        '<testcase classname="tests.test_exports" name="test_b" time="not_a_float"/>'
        '</testsuite>',
        encoding="utf-8",
    )
    rep_bad = tmp_path / "bad.xml"
    rep_bad.write_text("<testsuite><unclosed>", encoding="utf-8")
    rep_bomb = tmp_path / "bomb.xml"
    rep_bomb.write_text(
        '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">]><testsuite/>',
        encoding="utf-8",
    )

    out_dur = tmp_path / "durations.json"
    rc = cs.update([str(rep1), str(rep1), str(rep_bad), str(rep_bomb)], out_dur)
    assert rc == 0
    saved = json.loads(out_dur.read_text(encoding="utf-8"))
    # Duplicate report is not summed (remains 2.0, not 4.0); invalid time becomes 0.0
    assert saved["tests/test_exports.py::test_a"] == 2.0
    assert saved["tests/test_exports.py::test_b"] == 0.0
