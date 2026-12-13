"""Download the NIST real-world golden data (US government works) into
testbench/golden/data/. Run on the test machine only; the data is gitignored and never
committed.

    python -m testbench.golden.fetch [--dest testbench/golden/data]

Sources:
- NIST MTC box assembly technical data package (CAD revisions, drawings, NC
  programs, MTConnect logs, inspection results).
- NIST MBE PMI test cases (CTC/FTC/STC/HTC): AP242 STEP with semantic PMI, and
  the test-case definition PDFs.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

SOURCES = {
    "mtc/nist-mtc-assembly_tdp.zip": "https://s3.amazonaws.com/nist-el/mfg_digitalthread/nist-mtc-assembly_tdp.zip",
    "pmi/nist-pmi-step-files.zip": "https://www.nist.gov/document/nist-pmi-step-files",
    "pmi/nist-ctc-definitions.pdf": "https://www.nist.gov/document/nist-ctc-test-case-definitions",
    "pmi/nist-ftc-definitions.pdf": "https://www.nist.gov/document/nist-ftc-test-case-definitions",
    "pmi/nist-htc-models.zip": "https://www.nist.gov/document/nist-htc-pmi-cad-models",
}

# Optional checksum/size manifest for pinned archives (keyed by rel path in SOURCES).
SOURCE_MANIFEST: dict[str, dict[str, Any]] = {}

ALLOWED_HOSTS = frozenset({"s3.amazonaws.com", "www.nist.gov", "nist.gov", "s3.us-east-1.amazonaws.com"})
DEFAULT_MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024
DEFAULT_MAX_EXTRACT_BYTES = 1024 * 1024 * 1024
DEFAULT_MAX_ZIP_DEPTH = 3

# commercial fastener models bundled in the TDP: not ours to score, skipped on extract
SKIP_PATTERNS = ("mcmaster", "mcm_")
# McMaster-Carr catalogue numbers look like 91274A118 / 90591A141
SKIP_RE = re.compile(r"(^|[^A-Za-z0-9])\d{5}A\d{2,4}", re.I)

DEFAULT_DEST = Path(__file__).resolve().parent / "data"


class _HostPinnedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, allowed_hosts: frozenset[str]):
        self.allowed_hosts = allowed_hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        host = (urlparse(newurl).hostname or "").lower()
        if urlparse(newurl).scheme not in ("http", "https") or host not in self.allowed_hosts:
            raise ValueError(f"blocked redirect to untrusted location: {newurl!r}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _validate_payload(dst: Path, expected_sha256: str | None = None,
                      expected_size: int | None = None, content_type: str | None = None) -> None:
    size = dst.stat().st_size
    if size <= 0:
        raise ValueError(f"{dst.name}: downloaded/cached file is empty")
    if expected_size is not None and size != expected_size:
        raise ValueError(f"{dst.name}: size {size} != expected {expected_size}")
    if content_type and "html" in content_type.lower():
        raise ValueError(f"{dst.name}: unexpected HTML Content-Type {content_type!r}")
    suffix = dst.suffix.lower()
    with open(dst, "rb") as f:
        head = f.read(16)
    if suffix == ".zip" and not head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x01\x02")):
        raise ValueError(f"{dst.name}: expected ZIP magic bytes, got {head[:8]!r}")
    if suffix == ".pdf" and not head.startswith(b"%PDF-"):
        raise ValueError(f"{dst.name}: expected PDF magic bytes, got {head[:8]!r}")
    if expected_sha256 is not None:
        got = _sha256_file(dst)
        if got.lower() != expected_sha256.lower():
            raise ValueError(f"{dst.name}: SHA-256 mismatch ({got} != {expected_sha256})")


def _archive_extract_dir(target: Path) -> Path:
    if target.name.lower().endswith(".zip"):
        out_dir = target.with_name(target.name[:-4])
    else:
        out_dir = target.with_name(f"{target.name}.extracted")
    if out_dir.exists() and not out_dir.is_dir():
        raise FileExistsError(f"extraction target exists and is not a directory: {out_dir}")
    return out_dir


def _download(
    url: str,
    dst: Path,
    *,
    expected_sha256: str | None = None,
    expected_size: int | None = None,
    max_bytes: int = DEFAULT_MAX_DOWNLOAD_BYTES,
    allowed_hosts: frozenset[str] = ALLOWED_HOSTS,
) -> None:
    sidecar = dst.with_name(dst.name + ".sha256")
    if expected_sha256 is None and sidecar.exists():
        expected_sha256 = sidecar.read_text(encoding="utf-8").strip().split()[0] or None
    if dst.exists():
        try:
            _validate_payload(dst, expected_sha256=expected_sha256, expected_size=expected_size)
            print(f"have {dst.name} ({dst.stat().st_size // 1024} KiB)")
            return
        except Exception as exc:  # noqa: BLE001 - invalid cached file must be invalidated
            if expected_sha256 is not None:
                raise ValueError(f"cached {dst.name} failed validation: {exc}") from exc
            dst.unlink(missing_ok=True)
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme in ("http", "https") and host not in allowed_hosts:
        raise ValueError(f"disallowed host {host!r} for {url!r}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "mfgr-testbench/0.1"})
    opener = urllib.request.build_opener(_HostPinnedRedirectHandler(allowed_hosts))
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=dst.parent, delete=False,
                                         prefix=f".{dst.name}.", suffix=".part") as tmp_file:
            tmp_path = Path(tmp_file.name)
            with opener.open(req, timeout=300) as r:
                final_url = getattr(r, "geturl", lambda: url)()
                f_parsed = urlparse(final_url) if final_url else None
                if f_parsed and f_parsed.scheme in ("http", "https") and (f_parsed.hostname or "").lower() not in allowed_hosts:
                    raise ValueError(f"redirected to disallowed host: {final_url!r}")
                headers = getattr(r, "headers", None)
                ctype = headers.get("Content-Type") if headers else None
                clen_raw = headers.get("Content-Length") if headers else None
                if clen_raw is not None:
                    try:
                        if int(clen_raw) > max_bytes:
                            raise ValueError(f"{dst.name}: Content-Length {clen_raw} exceeds cap {max_bytes}")
                    except ValueError as exc:
                        if "exceeds cap" in str(exc):
                            raise
                total = 0
                while chunk := r.read(1 << 20):
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError(f"{dst.name}: download exceeds {max_bytes} byte cap")
                    tmp_file.write(chunk)
                tmp_file.flush()
        # Validate magic bytes on tmp_path using dst's extension.
        size = tmp_path.stat().st_size
        if size <= 0:
            raise ValueError(f"{dst.name}: downloaded empty response")
        if expected_size is not None and size != expected_size:
            raise ValueError(f"{dst.name}: size {size} != expected {expected_size}")
        if ctype and "html" in ctype.lower():
            raise ValueError(f"{dst.name}: unexpected HTML Content-Type {ctype!r}")
        head = tmp_path.read_bytes()[:16] if size <= 64 else b""
        if not head:
            with open(tmp_path, "rb") as hf:
                head = hf.read(16)
        suffix = dst.suffix.lower()
        if suffix == ".zip" and not head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x01\x02")):
            raise ValueError(f"{dst.name}: expected ZIP payload, got {head[:8]!r}")
        if suffix == ".pdf" and not head.startswith(b"%PDF-"):
            raise ValueError(f"{dst.name}: expected PDF payload, got {head[:8]!r}")
        if expected_sha256 is not None:
            got = _sha256_file(tmp_path)
            if got.lower() != expected_sha256.lower():
                raise ValueError(f"{dst.name}: SHA-256 mismatch ({got} != {expected_sha256})")
        os.replace(tmp_path, dst)
        tmp_path = None
        print(f"got {dst.name} ({dst.stat().st_size // 1024} KiB)")
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _extract(
    zpath: Path,
    into: Path,
    *,
    _depth: int = 0,
    max_depth: int = DEFAULT_MAX_ZIP_DEPTH,
    max_bytes: int = DEFAULT_MAX_EXTRACT_BYTES,
    _budget: list[int] | None = None,
) -> int:
    if _depth > max_depth:
        raise ValueError(f"nested archive depth exceeded {max_depth}: {zpath}")
    budget = _budget if _budget is not None else [max_bytes]
    into_r = into.resolve()
    n = 0
    with zipfile.ZipFile(zpath) as z:
        for info in z.infolist():
            name = info.filename
            base = Path(name).name
            if (
                info.is_dir()
                or any(p in name.lower() for p in SKIP_PATTERNS)
                or SKIP_RE.search(name)
                or SKIP_RE.search(base)
            ):
                continue
            target = (into / name).resolve()
            if into_r not in target.parents:  # no path traversal
                continue
            if info.file_size > budget[0]:
                raise ValueError(f"archive member {name!r} exceeds extraction byte budget")
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with z.open(info) as src, open(target, "wb") as dst_f:
                    while chunk := src.read(1 << 20):
                        budget[0] -= len(chunk)
                        if budget[0] < 0:
                            raise ValueError(f"extraction byte budget ({max_bytes}) exceeded at {name!r}")
                        dst_f.write(chunk)
            except Exception:
                target.unlink(missing_ok=True)
                raise
            n += 1
            if name.lower().endswith(".zip"):  # nested archives (the TDP ships some)
                n += _extract(
                    target,
                    _archive_extract_dir(target),
                    _depth=_depth + 1,
                    max_depth=max_depth,
                    max_bytes=max_bytes,
                    _budget=budget,
                )
    return n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m testbench.golden.fetch")
    ap.add_argument("--dest", default=str(DEFAULT_DEST))
    ap.add_argument("--strict", action="store_true", help="abort immediately on first download/extract error")
    a = ap.parse_args(argv)
    dest = Path(a.dest)
    failures = 0
    for rel, url in SOURCES.items():
        p = dest / rel
        meta = SOURCE_MANIFEST.get(rel, {})
        try:
            _download(
                url,
                p,
                expected_sha256=meta.get("sha256"),
                expected_size=meta.get("size"),
            )
            if p.suffix.lower() == ".zip":
                if not zipfile.is_zipfile(p):
                    raise ValueError(f"{rel}: downloaded file is not a valid zip archive")
                out_dir = _archive_extract_dir(p)
                n = _extract(p, out_dir)
                print(f"  extracted {n} files -> {out_dir}")
        except Exception as e:  # noqa: BLE001 - report all failing sources clearly
            failures += 1
            print(f"FAILED {rel}: {type(e).__name__}: {e}")
            if a.strict:
                return 1
            continue
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
