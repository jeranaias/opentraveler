"""Subprocess entry: ``python -m mfgr.geometry._worker <step> <out_dir> <result.json>``.

Writes ``{"ok": true, "geometry": {...}}`` or ``{"ok": false, "error": "..."}`` to the
result file. Kept separate so an OCCT crash or hang on a hostile file cannot take
down the caller.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import sys
import traceback
import uuid
from pathlib import Path

log = logging.getLogger(__name__)

_DEFAULT_MAX_BYTES = 32 * 1024 * 1024
_MAX_ERROR_CHARS = 256
_UNIX_PATH_RE = re.compile(r"(?:/[^/\s:,'\"]+)+/([^/\s:,'\"]+)")
_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\(?:[^\\/:*?\"<>|\r\n]+\\)+([^\\/:*?\"<>|\r\n]+)")


class _WorkerParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ValueError(message)


def _sanitize_error_text(text: str, max_len: int = _MAX_ERROR_CHARS) -> str:
    cleaned = _UNIX_PATH_RE.sub(r"\1", text or "")
    cleaned = _WIN_PATH_RE.sub(r"\1", cleaned)
    cleaned = " ".join(cleaned.splitlines()).strip()
    if len(cleaned) > max_len:
        return cleaned[: max_len - 3] + "..."
    return cleaned


def _extract_result_path(raw_args: list[str]) -> Path | None:
    pos: list[str] = []
    skip_next = False
    value_flags = {"--thickness-mm", "--material", "--job-id"}
    for tok in raw_args:
        if skip_next:
            skip_next = False
            continue
        if tok in value_flags:
            skip_next = True
            continue
        if tok.startswith("-"):
            continue
        pos.append(tok)
    return Path(pos[2]) if len(pos) >= 3 else None


def _max_payload_bytes() -> int:
    raw = os.environ.get("MFGR_WORKER_MAX_BYTES") or os.environ.get("MFGR_GEOMETRY_MAX_BYTES")
    if raw is None:
        return _DEFAULT_MAX_BYTES
    val = int(raw)
    if val <= 0:
        raise ValueError(f"MFGR_WORKER_MAX_BYTES must be positive, got {val}")
    return val


def _write_json_atomic(result_path: Path, tmp_path: Path, raw_bytes: bytes) -> int | None:
    try:
        result_path.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp_path, "wb") as fh:
            fh.write(raw_bytes)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, result_path)
        return None
    except OSError as exc:
        err_payload = {
            "ok": False,
            "error": _sanitize_error_text(f"{type(exc).__name__}: {exc}"),
        }
        sys.stderr.write(json.dumps(err_payload) + "\n")
        return 4
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError as exc:
            log.debug("Failed to clean temp worker file %s: %s", tmp_path, exc)


def _prune_new_outputs(
    out_path: Path,
    preexisting: set[Path] | None,
    protected: set[Path],
) -> None:
    if not out_path.exists() or not out_path.is_dir():
        return
    keep = preexisting or set()
    for entry in list(out_path.iterdir()):
        resolved = entry.resolve()
        if resolved in keep or resolved in protected:
            continue
        try:
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry, ignore_errors=False)
            else:
                entry.unlink(missing_ok=True)
        except OSError as exc:
            log.debug("Failed to prune worker output %s: %s", entry, exc)


def main(argv: list[str]) -> int:
    prog = argv[0] if argv else "_worker"
    raw_args = argv[1:] if len(argv) > 1 else []
    parser = _WorkerParser(prog=prog, add_help=False)
    parser.add_argument("step_path")
    parser.add_argument("out_dir")
    parser.add_argument("result_path")
    parser.add_argument("--thickness-mm", type=float, default=None)
    parser.add_argument("--material", default=None)
    parser.add_argument("--job-id", default=None)
    try:
        args = parser.parse_args(raw_args)
    except (ValueError, SystemExit) as exc:
        best_result = _extract_result_path(raw_args)
        msg = _sanitize_error_text(f"usage: {prog} <step> <out_dir> <result.json> ({exc})")
        err_bytes = json.dumps({"ok": False, "error": msg}).encode("utf-8")
        if best_result is not None:
            _write_json_atomic(best_result, Path(f"{best_result}.tmp"), err_bytes)
        sys.stderr.write(json.dumps({"ok": False, "error": msg}) + "\n")
        return 2

    step_path = args.step_path
    out_dir = args.out_dir
    out_path = Path(out_dir)
    result_path = Path(args.result_path)
    tmp_path = Path(f"{args.result_path}.tmp")

    # Remove any pre-existing result before starting analysis so a subsequent crash
    # can never leave a stale payload on disk.
    for stale in (result_path, tmp_path):
        try:
            stale.unlink(missing_ok=True)
        except OSError as exc:
            log.debug("Failed to unlink stale worker path %s: %s", stale, exc)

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

    # Write a running sentinel into tmp_path (keeping result_path absent until completion).
    try:
        tmp_path.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump({"ok": False, "error": "running", "job_id": job_id, "step_sha256": step_sha256}, fh)
            fh.flush()
    except OSError as exc:
        log.debug("Could not write running marker %s: %s", tmp_path, exc)

    preexisting: set[Path] | None = None
    if out_path.is_dir():
        preexisting = {p.resolve() for p in out_path.iterdir()}

    try:
        max_bytes = _max_payload_bytes()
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
        raw_bytes = json.dumps(payload, allow_nan=False).encode("utf-8")
        if len(raw_bytes) > max_bytes:
            raise ValueError(f"result payload exceeds max bytes ({len(raw_bytes)} > {max_bytes})")
        rc = 0
    except Exception as exc:  # report, never raise across the process boundary
        log.error("worker job %s failed:\n%s", job_id, traceback.format_exc(limit=8))
        payload = {
            "ok": False,
            "job_id": job_id,
            "step_sha256": step_sha256,
            "error": _sanitize_error_text(f"{type(exc).__name__}: {exc}"),
        }
        raw_bytes = json.dumps(payload).encode("utf-8")
        rc = 3

    if rc != 0:
        protected = {result_path.resolve(), tmp_path.resolve()}
        _prune_new_outputs(out_path, preexisting, protected)

    write_rc = _write_json_atomic(result_path, tmp_path, raw_bytes)
    if write_rc is not None:
        return write_rc
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv))
