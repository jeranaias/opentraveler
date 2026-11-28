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
import re
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path

SOURCES = {
    "mtc/nist-mtc-assembly_tdp.zip": "https://s3.amazonaws.com/nist-el/mfg_digitalthread/nist-mtc-assembly_tdp.zip",
    "pmi/nist-pmi-step-files.zip": "https://www.nist.gov/document/nist-pmi-step-files",
    "pmi/nist-ctc-definitions.pdf": "https://www.nist.gov/document/nist-ctc-test-case-definitions",
    "pmi/nist-ftc-definitions.pdf": "https://www.nist.gov/document/nist-ftc-test-case-definitions",
    "pmi/nist-htc-models.zip": "https://www.nist.gov/document/nist-htc-pmi-cad-models",
}

# commercial fastener models bundled in the TDP: not ours to score, skipped on extract
SKIP_PATTERNS = ("mcmaster", "mcm_")
# McMaster-Carr catalogue numbers look like 91274A118 / 90591A141
SKIP_RE = re.compile(r"(^|[/\\_ -])\d{5}A\d{2,4}", re.I)

DEFAULT_DEST = Path(__file__).resolve().parent / "data"


def _download(url: str, dst: Path) -> None:
    if dst.exists() and dst.stat().st_size > 0:
        print(f"have {dst.name} ({dst.stat().st_size // 1024} KiB)")
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "mfgr-testbench/0.1"})
    tmp = dst.with_suffix(dst.suffix + ".part")
    with urllib.request.urlopen(req, timeout=300) as r, open(tmp, "wb") as f:
        shutil.copyfileobj(r, f, 1 << 20)
    tmp.replace(dst)
    print(f"got {dst.name} ({dst.stat().st_size // 1024} KiB)")


def _extract(zpath: Path, into: Path) -> int:
    n = 0
    with zipfile.ZipFile(zpath) as z:
        for info in z.infolist():
            name = info.filename
            if info.is_dir() or any(p in name.lower() for p in SKIP_PATTERNS) or SKIP_RE.search(name):
                continue
            target = (into / name).resolve()
            if into.resolve() not in target.parents:  # no path traversal
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            n += 1
            if name.lower().endswith(".zip"):  # nested archives (the TDP ships some)
                n += _extract(target, target.with_suffix(""))
    return n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m testbench.golden.fetch")
    ap.add_argument("--dest", default=str(DEFAULT_DEST))
    a = ap.parse_args(argv)
    dest = Path(a.dest)
    for rel, url in SOURCES.items():
        p = dest / rel
        try:
            _download(url, p)
        except Exception as e:  # noqa: BLE001
            print(f"FAILED {rel}: {type(e).__name__}: {e}")
            continue
        if zipfile.is_zipfile(p):
            n = _extract(p, p.with_suffix(""))
            print(f"  extracted {n} files -> {p.with_suffix('')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
