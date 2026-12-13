"""Geometry: STEP file -> `PartGeometry` (features, stock, GLB for the viewer).

Public API
----------
``analyze(step_path, out_dir) -> PartGeometry``
    Loads the STEP in a sandboxed subprocess (wall-clock timeout, memory cap on
    POSIX), recognizes features and writes ``<out_dir>/model.glb``.
``load_shape(step_path)`` / ``face_list(shape)``
    The same loader and face numbering, for the drawing module. Only call these on
    files that ``analyze`` already accepted, since they run in-process.

Conventions
-----------
* Face id ``i`` = ``face_list(load_shape(path))[i]``; GLB node ``face_<i>``.
* ``stock_size_mm`` = (length, width, thickness) for plate / bar_rect / sheet
  (sheet: flat blank incl. border) and (length, diameter, diameter) for bar_round.
* Feature ids ``F001``... are ordered by kind, then by lowest face id.
* Thread geometry is never inferred; holes at a metric tap-drill size carry
  ``params["tap_drill_for_M"]`` as a flag. Only a PMI callout makes a ``threaded_hole``
  (with ``thread_nominal`` and, when given, ``pitch``).
* ``Feature.params`` (mm, degrees) use the shared keys diameter, depth, length, width,
  height, angle, radius, pitch, cbore_diameter, area. Per kind:
  holes: diameter, depth (+ point_angle, tap_drill_for_M); counterbore: diameter, depth,
  cbore_diameter, cbore_depth, through; pocket: length, width, depth (+ radius = corner);
  slot / step: length, width, depth; turned_diameter: diameter, length;
  chamfer: width (= chamfer size), length (run length), angle (+ leg_a, leg_b, radial,
  diameter for conical ones); fillet: radius, angle, length; bend: radius (inside),
  angle, length, thickness; outer_profile: length, width, height, perimeter;
  planar_face: area. ``axis`` is the outward access direction for holes, pockets,
  slots and steps.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import tempfile

from mfgr.model import PartGeometry

log = logging.getLogger(__name__)

__all__ = ["GeometryError", "analyze", "load_shape", "face_list", "prepare", "scaled_timeout"]

DEFAULT_TIMEOUT_S = 120.0
DEFAULT_MAX_BYTES = 200 * 1024 * 1024
DEFAULT_MEM_MB = 8192


class GeometryError(ValueError):
    """The STEP file could not be analyzed. The message is safe to show a user."""


def _check_file(step_path: str, max_bytes: int) -> None:
    from ._sources import STEP_SUFFIXES, SUPPORTED_SUFFIXES

    if not os.path.isfile(step_path):
        raise GeometryError(f"Model file not found: {step_path}")
    size = os.path.getsize(step_path)
    if size == 0:
        raise GeometryError("Model file is empty")
    if size > max_bytes:
        raise GeometryError(f"Model file is {size / 1e6:.0f} MB; the limit is {max_bytes / 1e6:.0f} MB")
    ext = os.path.splitext(step_path)[1].lower()
    if ext not in SUPPORTED_SUFFIXES:
        raise GeometryError(
            f"unsupported model format '{ext}': supply a STEP (.step/.stp), mesh (.stl/.obj/.glb/.3mf), "
            "or flat profile (.dxf/.svg)"
        )
    if ext in STEP_SUFFIXES:
        with open(step_path, "rb") as fh:
            head = fh.read(256).lstrip(b"\xef\xbb\xbf \t\r\n")
        if not head.startswith(b"ISO-10303-21"):
            raise GeometryError("not a STEP Part 21 file (missing ISO-10303-21 header)")


#: models with more faces than this get a longer analysis timeout (faceted / mesh-derived solids)
TIMEOUT_FREE_FACES = 2000
TIMEOUT_S_PER_FACE = 0.02
MAX_TIMEOUT_S = 900.0


def face_estimate(step_path: str) -> int:
    """Faces in a STEP file, counted from its text (no geometry kernel): ADVANCED_FACE and
    FACE_SURFACE entities. 0 when the file cannot be read."""
    n = 0
    try:
        with open(step_path, "rb") as fh:
            for line in fh:
                if b"FACE" in line:
                    n += line.count(b"ADVANCED_FACE") + line.count(b"FACE_SURFACE")
    except OSError as exc:
        log.warning("face count of %s not read (%s)", step_path, exc)
    return n


def scaled_timeout(step_path: str, base: float) -> float:
    """The analysis timeout for this file: ``base``, plus TIMEOUT_S_PER_FACE for each face
    over TIMEOUT_FREE_FACES (a sewn triangle mesh of 15,000 faces needs minutes, not 120 s),
    at most MAX_TIMEOUT_S."""
    extra = max(0, face_estimate(step_path) - TIMEOUT_FREE_FACES) * TIMEOUT_S_PER_FACE
    return min(base + extra, max(base, MAX_TIMEOUT_S))


def _limits(mem_mb: int):
    def apply() -> None:  # POSIX only
        try:
            import resource

            b = mem_mb * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (b, b))
        except (ImportError, ValueError, OSError) as exc:
            # runs in the analysis child before exec: its stderr is what a crash report shows
            sys.stderr.write(f"mfgr: memory limit {mem_mb} MB not applied ({type(exc).__name__}: {exc})\n")

    return apply


def _sha256_file(path: str) -> str | None:
    import hashlib

    try:
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def analyze(
    step_path: str,
    out_dir: str,
    *,
    timeout_s: float | None = None,
    isolate: bool = True,
    thickness_mm: float | None = None,
    material: str | None = None,
) -> PartGeometry:
    import uuid

    timeout = float(timeout_s or os.environ.get("MFGR_GEOMETRY_TIMEOUT_S", DEFAULT_TIMEOUT_S))
    if not timeout_s:
        timeout = scaled_timeout(step_path, timeout)
    max_bytes = int(os.environ.get("MFGR_GEOMETRY_MAX_BYTES", DEFAULT_MAX_BYTES))
    mem_mb = int(os.environ.get("MFGR_GEOMETRY_MEM_MB", DEFAULT_MEM_MB))
    step_path = os.path.abspath(step_path)
    _check_file(step_path, max_bytes)
    os.makedirs(out_dir, exist_ok=True)

    ext = os.path.splitext(step_path)[1].lower()
    if not isolate and timeout_s is None:
        from ._analyze import analyze_in_process

        try:
            return analyze_in_process(step_path, out_dir, thickness_mm=thickness_mm, material=material)
        except Exception as exc:
            raise GeometryError(f"geometry analysis failed: {type(exc).__name__}: {exc}") from exc

    label = "STEP analysis" if ext in (".step", ".stp") else "geometry analysis"
    job_id = uuid.uuid4().hex
    expected_sha = _sha256_file(step_path)

    fd, result_path = tempfile.mkstemp(prefix=".geometry-", suffix=".json", dir=out_dir)
    os.close(fd)
    src_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    env = dict(os.environ)
    env["PYTHONPATH"] = src_root + os.pathsep + env.get("PYTHONPATH", "")
    kwargs = {}
    if os.name == "posix":
        kwargs["preexec_fn"] = _limits(mem_mb)

    cmd = [
        sys.executable,
        "-m",
        "mfgr.geometry._worker",
        step_path,
        os.path.abspath(out_dir),
        result_path,
        f"--job-id={job_id}",
    ]
    if thickness_mm is not None:
        cmd.append(f"--thickness-mm={float(thickness_mm)!r}")
    if material is not None:
        cmd.append(f"--material={material}")

    try:
        try:
            proc = subprocess.run(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=timeout,
                env=env,
                **kwargs,
            )
        except subprocess.TimeoutExpired:
            raise GeometryError(f"{label} timed out after {timeout:.0f} s") from None
        try:
            with open(result_path, encoding="utf-8") as fh:
                text = fh.read()
            payload = json.loads(text) if text.strip() else None
        except (OSError, ValueError):
            payload = None
        if not isinstance(payload, dict) or proc.returncode not in (0, 3):
            tail = (proc.stderr or b"").decode(errors="replace").strip().splitlines()[-3:]
            raise GeometryError(
                f"{label} crashed (exit code {proc.returncode})" + (f": {' | '.join(tail)}" if tail else "")
            )
        if payload.get("job_id") != job_id or payload.get("step_sha256") != expected_sha:
            raise GeometryError(f"{label} failed: stale or mismatched worker result")
        if proc.returncode != 0 and payload.get("ok"):
            raise GeometryError(f"{label} crashed (exit code {proc.returncode})")
        if not payload.get("ok"):
            raise GeometryError(f"{label} failed: {payload.get('error', 'unknown error')}")
        if "geometry" not in payload:
            raise GeometryError(f"{label} failed: worker payload missing geometry")
        return PartGeometry.model_validate(payload["geometry"])
    finally:
        for path in (result_path, f"{result_path}.tmp"):
            try:
                os.remove(path)
            except FileNotFoundError:
                log.debug("analysis result %s already removed", path)
            except OSError as exc:
                log.warning("analysis result %s not removed (%s)", path, exc)


def prepare(step_path: str, out_dir: str, mode: str, thickness: float | None = None,
            timeout_s: float | None = None) -> str:
    """Prepare a model for a process family in the sandbox (mfgr.geometry._prep): ``fuse``
    a stack of bodies into one panel, or ``thicken`` a surface shell into a solid of
    ``thickness`` mm. Returns the prepared STEP path in ``out_dir``."""
    step_path = os.path.abspath(step_path)
    _check_file(step_path, int(os.environ.get("MFGR_GEOMETRY_MAX_BYTES", DEFAULT_MAX_BYTES)))
    os.makedirs(out_dir, exist_ok=True)
    out_step = os.path.join(os.path.abspath(out_dir), f"prepared_{mode}.step")
    fd, result_path = tempfile.mkstemp(prefix=".prep-", suffix=".json", dir=out_dir)
    os.close(fd)
    mem_mb = int(os.environ.get("MFGR_GEOMETRY_MEM_MB", DEFAULT_MEM_MB))
    src_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    env = dict(os.environ)
    env["PYTHONPATH"] = src_root + os.pathsep + env.get("PYTHONPATH", "")
    timeout = float(timeout_s or scaled_timeout(step_path, float(os.environ.get("MFGR_GEOMETRY_TIMEOUT_S",
                                                                                   DEFAULT_TIMEOUT_S))))
    kwargs = {}
    if os.name == "posix":
        kwargs["preexec_fn"] = _limits(mem_mb)
    args = [sys.executable, "-m", "mfgr.geometry._prep", mode, step_path, out_step, result_path]
    if thickness is not None:
        args.append(repr(float(thickness)))
    try:
        try:
            proc = subprocess.run(
                args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=timeout,
                env=env,
                **kwargs,
            )
        except subprocess.TimeoutExpired:
            raise GeometryError(f"model preparation ({mode}) timed out after {timeout:.0f} s") from None
        try:
            with open(result_path, encoding="utf-8") as fh:
                text = fh.read()
            payload = json.loads(text) if text.strip() else None
        except (OSError, ValueError):
            payload = None
        if not isinstance(payload, dict) or proc.returncode not in (0, 3):
            tail = (proc.stderr or b"").decode(errors="replace").strip().splitlines()[-3:]
            raise GeometryError(f"model preparation ({mode}) crashed (exit code {proc.returncode})"
                                + (f": {' | '.join(tail)}" if tail else ""))
        if not payload.get("ok"):
            raise GeometryError(f"model preparation ({mode}) failed: {payload.get('error', 'unknown error')}")
        return out_step
    finally:
        for path in (result_path, f"{result_path}.tmp"):
            try:
                os.remove(path)
            except FileNotFoundError:
                log.debug("prep result %s already removed", path)
            except OSError as exc:
                log.debug("prep result %s not removed (%s)", path, exc)


def load_shape(step_path: str):
    from ._step import load_shape as _load

    return _load(step_path)


def face_list(shape) -> list:
    from ._occ import face_list as _faces

    return _faces(shape)
