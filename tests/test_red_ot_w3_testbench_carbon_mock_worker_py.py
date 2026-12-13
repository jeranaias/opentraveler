"""Regression tests for testbench/carbon_mock/worker.py (REM-OT-2469..2476)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from testbench.carbon_mock import harness, worker  # noqa: E402
from testbench.carbon_mock.fixtures import draft, shop  # noqa: E402


def test_url_and_numeric_flag_validation_and_shared_rate(tmp_path):
    """REM-OT-2470, 2471, 2476: blocks plaintext remote http, invalid numeric flags, shares rate constant."""
    assert worker.DEFAULT_RATE_PER_WINDOW == harness.DEFAULT_RATE_PER_WINDOW
    dp, sp = tmp_path / "d.json", tmp_path / "s.json"
    dp.write_text(draft().model_dump_json(), encoding="utf-8")
    sp.write_text(shop().model_dump_json(), encoding="utf-8")
    q = str(tmp_path / "q.sqlite")

    with pytest.raises(SystemExit):
        worker.main(["--url", "http://remote.carbon.example.com/api", "--queue", q,
                     "--draft", str(dp), "--shop", str(sp)])
    with pytest.raises(SystemExit):
        worker.main(["--url", "http://127.0.0.1:8790", "--window-s", "0", "--queue", q,
                     "--draft", str(dp), "--shop", str(sp)])
    with pytest.raises(SystemExit):
        worker.main(["--url", "http://127.0.0.1:8790", "--lease-s", "-1", "--queue", q,
                     "--draft", str(dp), "--shop", str(sp)])


def test_key_resolution_and_exception_emits_result_and_releases_lease(tmp_path, monkeypatch, capsys):
    """REM-OT-2469, 2472, 2474, 2475: reads key-file/env cleanly; on exception abandons lease and prints RESULT."""
    dp, sp = tmp_path / "d.json", tmp_path / "s.json"
    dp.write_text(draft().model_dump_json(), encoding="utf-8")
    sp.write_text(shop().model_dump_json(), encoding="utf-8")
    kf = tmp_path / "api.key"
    kf.write_text("crbn_from_file\n", encoding="utf-8")
    if os.name == "posix":
        os.chmod(kf, 0o644)
        with pytest.raises(SystemExit):
            worker.main(["--url", "http://127.0.0.1:8790", "--key-file", str(kf),
                         "--queue", str(tmp_path / "q.sqlite"), "--draft", str(dp), "--shop", str(sp)])
        os.chmod(kf, 0o600)

    monkeypatch.delenv("CARBON_API_KEY", raising=False)
    q_path = str(tmp_path / "q2.sqlite")
    abandoned = []

    def boom_release(q, be, *, release_id=None, worker_id=None, lease_s=None):
        orig_abandon = q.abandon

        def spy_abandon(rid, wid):
            abandoned.append((rid, wid))
            return orig_abandon(rid, wid)

        q.abandon = spy_abandon
        raise RuntimeError("injected release failure")

    monkeypatch.setattr(worker, "release_via_queue", boom_release)
    rc = worker.main(["--url", "http://127.0.0.1:8790", "--key-file", str(kf),
                      "--queue", q_path, "--draft", str(dp), "--shop", str(sp)])
    out = capsys.readouterr().out
    assert rc == 1
    assert "RESULT ok=False" in out and "injected release failure" in out
    assert len(abandoned) == 1
