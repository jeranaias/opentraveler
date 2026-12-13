"""Regression tests for OT-W1-API-RUNNER-PY (REM-OT-0120)."""

from __future__ import annotations

import hashlib
import os

from mfgr.api.runner import _file_sha


def test_file_sha_detects_same_size_same_mtime_overwrite(tmp_path):
    """REM-OT-0120: _file_sha must hash file bytes rather than caching by (mtime, size)."""
    p = tmp_path / "sheet.svg"
    payload_a = b"<svg>AAAA1111</svg>"
    payload_b = b"<svg>BBBB2222</svg>"
    assert len(payload_a) == len(payload_b)

    ts_ns = 1_700_000_000_000_000_000
    p.write_bytes(payload_a)
    os.utime(p, ns=(ts_ns, ts_ns))
    sha_a = _file_sha(str(p))

    p.write_bytes(payload_b)
    os.utime(p, ns=(ts_ns, ts_ns))
    sha_b = _file_sha(str(p))

    assert sha_a == hashlib.sha256(payload_a).hexdigest()
    assert sha_b == hashlib.sha256(payload_b).hexdigest()
    assert sha_a != sha_b


def test_file_sha_missing_paths_produce_distinct_sentinels(tmp_path):
    """REM-OT-0120: distinct missing files never collide on a constant sentinel."""
    p1 = tmp_path / "missing_a.svg"
    p2 = tmp_path / "missing_b.svg"
    s1 = _file_sha(str(p1))
    s2 = _file_sha(str(p2))
    assert s1.startswith("missing:")
    assert s2.startswith("missing:")
    assert s1 != s2
    assert _file_sha(str(p1)) == s1
