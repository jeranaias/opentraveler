"""Regression tests for REM-OT-1424: bounded chunked scanning in mfgr.jobs.precheck."""

from __future__ import annotations

import builtins
from pathlib import Path

from mfgr.jobs.precheck import precheck


def test_precheck_does_not_read_past_max_scan_bytes_on_newline_free_file(tmp_path: Path, monkeypatch) -> None:
    p = tmp_path / "single_line.step"
    payload = b"ISO-10303-21;DATA;" + (b"#1=PLANE('',#2);" * 200_000)  # ~2.8 MB with zero newlines
    p.write_bytes(payload)

    real_open = builtins.open
    read_sizes: list[int] = []

    class _TrackedFile:
        def __init__(self, inner):
            self._inner = inner

        def read(self, n: int = -1):
            data = self._inner.read(n)
            read_sizes.append(len(data))
            return data

        def readline(self, *args, **kwargs):  # pragma: no cover - must never be called
            raise AssertionError("precheck must not call unbounded readline()")

        def __iter__(self):  # pragma: no cover - must never iterate lines
            raise AssertionError("precheck must not line-iterate")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self._inner.__exit__(*args)

    def _spy_open(file, mode="r", *args, **kwargs):
        f = real_open(file, mode, *args, **kwargs)
        if Path(file) == p and "b" in mode:
            return _TrackedFile(f)
        return f

    monkeypatch.setattr(builtins, "open", _spy_open)
    pc = precheck(str(p), max_scan_bytes=4096)

    assert sum(read_sizes) <= 4096
    assert max(read_sizes) <= 4096
    assert pc.size_bytes == len(payload)
    assert pc.truncated is True
    assert pc.heavy is True


def test_precheck_bounds_memory_and_counts_entities_on_oversized_single_line(tmp_path: Path, monkeypatch) -> None:
    p = tmp_path / "huge_single_line.step"
    # > 1.2 MiB single line with valid semicolon-separated STEP entities and zero newlines
    unit = b"#1=MANIFOLD_SOLID_BREP('',#2);#2=CLOSED_SHELL('',(#3));#3=ADVANCED_FACE('',(#4),#5,.T.);#5=PLANE('',#6);"
    repeats = (1_300_000 // len(unit)) + 1
    p.write_bytes(b"ISO-10303-21;DATA;" + unit * repeats + b"ENDSEC;")

    real_open = builtins.open
    read_sizes: list[int] = []

    class _TrackedFile:
        def __init__(self, inner):
            self._inner = inner

        def read(self, n: int = -1):
            data = self._inner.read(n)
            read_sizes.append(len(data))
            return data

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self._inner.__exit__(*args)

    def _spy_open(file, mode="r", *args, **kwargs):
        f = real_open(file, mode, *args, **kwargs)
        if Path(file) == p and "b" in mode:
            return _TrackedFile(f)
        return f

    monkeypatch.setattr(builtins, "open", _spy_open)
    pc = precheck(str(p))

    assert max(read_sizes) <= (1 << 20)
    assert pc.truncated is False
    assert pc.heavy is True
    assert pc.faces == repeats
    assert pc.solids == repeats


def test_precheck_zero_max_scan_bytes_reads_zero_bytes(tmp_path: Path) -> None:
    p = tmp_path / "any.step"
    p.write_bytes(b"ISO-10303-21;DATA;#1=MANIFOLD_SOLID_BREP('',#2);ENDSEC;")
    pc = precheck(str(p), max_scan_bytes=0)
    assert pc.truncated is True
    assert pc.heavy is True
    assert pc.faces == 0 and pc.solids == 0
