"""Subprocess entry: ``python -m mfgr.geometry._worker <step> <out_dir> <result.json>``.

Writes ``{"ok": true, "geometry": {...}}`` or ``{"ok": false, "error": "..."}`` to the
result file. Kept separate so an OCCT crash or hang on a hostile file cannot take
down the caller.
"""

from __future__ import annotations

import json
import sys
import traceback


def main(argv: list[str]) -> int:
    import argparse
    import hashlib
    import os
    import uuid
    from pathlib import Path

    parser = argparse.ArgumentParser(prog=argv[0] if argv else "_worker")
    parser.add_argument("step_path")
    parser.add_argument("out_dir")
    parser.add_argument("result_path")
    parser.add_argument("--thickness-mm", type=float, default=None)
    parser.add_argument("--material", default=None)
    parser.add_argument("--job-id", default=None)
    args = parser.parse_args(argv[1:])

    step_path = args.step_path
    out_dir = args.out_dir
    result_path = Path(args.result_path)
    tmp_path = Path(f"{args.result_path}.tmp")

    # Remove any pre-existing result before starting analysis so a subsequent crash
    # can never leave a stale payload on disk.
    result_path.unlink(missing_ok=True)
    tmp_path.unlink(missing_ok=True)

    job_id = args.job_id or os.environ.get("MFGR_GEOMETRY_JOB_ID") or uuid.uuid4().hex
    step_sha256: str | None = None
    try:
        digest = hashlib.sha256()
        with open(step_path, "rb") as step_fh:
            for chunk in iter(lambda: step_fh.read(65536), b""):
                digest.update(chunk)
        step_sha256 = digest.hexdigest()
    except OSError:
        step_sha256 = None

    try:
        from ._analyze import analyze_in_process

        geo = analyze_in_process(
            step_path,
            out_dir,
            thickness_mm=args.thickness_mm,
            material=args.material,
        )
        payload = {
            "ok": True,
            "job_id": job_id,
            "step_sha256": step_sha256,
            "geometry": geo.model_dump(mode="json"),
        }
        rc = 0
    except Exception as exc:  # report, never raise across the process boundary
        payload = {
            "ok": False,
            "job_id": job_id,
            "step_sha256": step_sha256,
            "error": f"{type(exc).__name__}: {exc}",
            "trace": traceback.format_exc(limit=8),
        }
        rc = 3

    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, result_path)
    finally:
        tmp_path.unlink(missing_ok=True)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv))
