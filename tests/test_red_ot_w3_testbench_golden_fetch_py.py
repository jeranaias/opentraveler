"""Regression tests for testbench/golden/fetch.py (REM-OT-2485..2492)."""

from __future__ import annotations

import hashlib
import io
import sys
import urllib.request
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from testbench.golden import fetch  # noqa: E402


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


def test_skip_re_and_download_validation_and_atomic_cleanup(tmp_path, monkeypatch):
    """REM-OT-2489, 2492, 2486, 2487, 2490, 2488: rejects HTML, checks SHA-256 & byte cap, cleans .part."""
    assert fetch.SKIP_RE.search("dir/x_91274A118.step")
    assert not fetch.SKIP_RE.search("CAD/nist_mtc_crada_plate.STEP")

    class _FakeResp:
        def __init__(self, data: bytes, ctype: str, url: str = "https://www.nist.gov/x.zip"):
            self._bio = io.BytesIO(data)
            self.headers = {"Content-Type": ctype, "Content-Length": str(len(data))}
            self._url = url

        def geturl(self):
            return self._url

        def read(self, n=-1):
            return self._bio.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

    class _Opener:
        def __init__(self, resp):
            self._resp = resp

        def open(self, *_a, **_kw):
            return self._resp

    dst = tmp_path / "doc.zip"
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_a: _Opener(_FakeResp(b"<html>404</html>", "text/html")))
    with pytest.raises(ValueError, match="HTML|ZIP"):
        fetch._download("https://www.nist.gov/doc.zip", dst)
    assert not list(tmp_path.glob("*.part")) and not dst.exists()

    good_zip = _make_zip_bytes({"part.txt": b"ok"})
    sha = hashlib.sha256(good_zip).hexdigest()
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_a: _Opener(_FakeResp(good_zip, "application/zip")))
    with pytest.raises(ValueError, match="exceeds.*cap"):
        fetch._download("https://www.nist.gov/doc.zip", dst, max_bytes=len(good_zip) - 1)
    assert not list(tmp_path.glob(".*.part"))

    no_len_resp = _FakeResp(good_zip, "application/zip")
    no_len_resp.headers.pop("Content-Length", None)
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_a: _Opener(no_len_resp))
    with pytest.raises(ValueError, match="byte cap"):
        fetch._download("https://www.nist.gov/doc.zip", dst, max_bytes=len(good_zip) - 1)
    assert not list(tmp_path.glob(".*.part"))

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_a: _Opener(_FakeResp(good_zip, "application/zip")))
    fetch._download("https://www.nist.gov/doc.zip", dst, expected_sha256=sha)
    assert dst.read_bytes() == good_zip
    # Cached corruption (both non-zip bytes and valid-zip tampered SHA-256) rejected loudly
    dst.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="ZIP"):
        fetch._download("https://www.nist.gov/doc.zip", dst, expected_sha256=sha)
    dst.write_bytes(_make_zip_bytes({"tampered.txt": b"evil"}))
    with pytest.raises(ValueError, match="SHA-256"):
        fetch._download("https://www.nist.gov/doc.zip", dst, expected_sha256=sha)


def test_extract_depth_budget_dotted_names_and_main_exit_code(tmp_path, monkeypatch):
    """REM-OT-2488, 2491, 2485: enforces zip depth & budget, dotted stem dirs, exits 1 on download error."""
    inner = _make_zip_bytes({"a.txt": b"hello"})
    outer = _make_zip_bytes({"v1.2.archive.zip": inner})
    zpath = tmp_path / "v1.0.bundle.zip"
    zpath.write_bytes(outer)
    ext_dir = fetch._archive_extract_dir(zpath)
    assert ext_dir.name == "v1.0.bundle"
    assert fetch._extract(zpath, ext_dir) == 2
    assert (ext_dir / "v1.2.archive" / "a.txt").read_bytes() == b"hello"

    # Depth exceeded
    with pytest.raises(ValueError, match="depth"):
        fetch._extract(zpath, tmp_path / "out2", max_depth=0)

    # Budget exceeded
    with pytest.raises(ValueError, match="budget"):
        fetch._extract(zpath, tmp_path / "out3", max_bytes=4)

    monkeypatch.setattr(fetch, "SOURCES", {"a.zip": "https://www.nist.gov/a.zip"})
    monkeypatch.setattr(fetch, "_download", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("network down")))
    assert fetch.main(["--dest", str(tmp_path)]) == 1
