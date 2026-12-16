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


_FACE_ESTIMATE_CACHE: dict[tuple[str, int, float], int] = {}


def _strip_step_comments(text: str) -> str:
    """Remove STEP Part 21 comments (* ... *) and quoted strings from text."""
    import re
    # Remove comments (* ... *) - non-greedy, handles multiline
    text = re.sub(r'\(\*.*?\*\)', '', text, flags=re.DOTALL)
    # Remove quoted strings (single quotes in STEP)
    text = re.sub(r"'[^']*'", '', text)
    return text


def face_estimate(step_path: str) -> int:
    """Faces in a STEP file, counted from its text (no geometry kernel): ADVANCED_FACE and
    FACE_SURFACE entities. 0 when the file cannot be read. Results are cached by
    (abspath, size, mtime) to avoid redundant reads."""
    try:
        st = os.stat(step_path)
        cache_key = (os.path.abspath(step_path), st.st_size, st.st_mtime)
    except OSError:
        cache_key = None
    if cache_key is not None and cache_key in _FACE_ESTIMATE_CACHE:
        return _FACE_ESTIMATE_CACHE[cache_key]
    n = 0
    try:
        with open(step_path, "rb") as fh:
            raw = fh.read()
        text = raw.decode("utf-8", errors="replace")
        text = _strip_step_comments(text)
        for line in text.splitlines():
            if "FACE" in line:
                n += line.count("ADVANCED_FACE") + line.count("FACE_SURFACE")
    except OSError as exc:
        log.warning("face count of %s not read (%s)", step_path, exc)
    if cache_key is not None:
        _FACE_ESTIMATE_CACHE[cache_key] = n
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


def _parse_env_float(name: str, default: float) -> float:
    """Parse a float environment variable, raising GeometryError on invalid values."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except (ValueError, TypeError) as exc:
        raise GeometryError(f"invalid {name} environment variable: {raw!r} ({exc})") from exc


def _parse_env_int(name: str, default: int) -> int:
    """Parse an int environment variable, raising GeometryError on invalid values."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except (ValueError, TypeError) as exc:
        raise GeometryError(f"invalid {name} environment variable: {raw!r} ({exc})") from exc


def _validate_out_dir(out_dir: str) -> str:
    """Resolve out_dir and validate it is beneath PROJECT_OUT_ROOT if set.
    Returns the resolved absolute path. Raises GeometryError on traversal."""
    resolved = os.path.realpath(out_dir)
    project_root = os.environ.get("PROJECT_OUT_ROOT")
    if project_root:
        root_resolved = os.path.realpath(project_root)
        # Check that resolved path is strictly beneath or equal to root
        try:
            if not (resolved == root_resolved or resolved.startswith(root_resolved + os.sep)):
                raise GeometryError(
                    f"out_dir {out_dir!r} resolves to {resolved!r} which is outside "
                    f"the project root {root_resolved!r} (path traversal escape)"
                )
        except (OSError, ValueError) as exc:
            raise GeometryError(f"out_dir {out_dir!r} cannot be validated: {exc}") from exc
    return resolved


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

    timeout = _parse_env_float("MFGR_GEOMETRY_TIMEOUT_S", DEFAULT_TIMEOUT_S)
    if timeout_s is not None:
        timeout = float(timeout_s)
    else:
        timeout = scaled_timeout(step_path, timeout)
    max_bytes = _parse_env_int("MFGR_GEOMETRY_MAX_BYTES", DEFAULT_MAX_BYTES)
    mem_mb = _parse_env_int("MFGR_GEOMETRY_MEM_MB", DEFAULT_MEM_MB)
    step_path = os.path.abspath(step_path)
    _check_file(step_path, max_bytes)
    out_dir = _validate_out_dir(out_dir)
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


_PREPARE_MODES = frozenset({"fuse", "thicken"})


def prepare(step_path: str, out_dir: str, mode: str, thickness: float | None = None,
            timeout_s: float | None = None) -> str:
    """Prepare a model for a process family in the sandbox (mfgr.geometry._prep): ``fuse``
    a stack of bodies into one panel, or ``thicken`` a surface shell into a solid of
    ``thickness`` mm. Returns the prepared STEP path in ``out_dir``."""
    if mode not in _PREPARE_MODES:
        raise GeometryError(
            f"invalid prepare mode {mode!r}: must be one of {sorted(_PREPARE_MODES)}"
        )
    step_path = os.path.abspath(step_path)
    max_bytes = _parse_env_int("MFGR_GEOMETRY_MAX_BYTES", DEFAULT_MAX_BYTES)
    _check_file(step_path, max_bytes)
    out_dir = _validate_out_dir(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    out_step = os.path.join(os.path.abspath(out_dir), f"prepared_{mode}.step")
    fd, result_path = tempfile.mkstemp(prefix=".prep-", suffix=".json", dir=out_dir)
    os.close(fd)
    mem_mb = _parse_env_int("MFGR_GEOMETRY_MEM_MB", DEFAULT_MEM_MB)
    src_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    env = dict(os.environ)
    env["PYTHONPATH"] = src_root + os.pathsep + env.get("PYTHONPATH", "")
    timeout = _parse_env_float("MFGR_GEOMETRY_TIMEOUT_S", DEFAULT_TIMEOUT_S)
    if timeout_s is not None:
        timeout = float(timeout_s)
    else:
        timeout = scaled_timeout(step_path, timeout)
    kwargs = {}
    if os.name == "posix":
        kwargs["preexec_fn"] = _limits(mem_mb)
    args = [sys.executable, "-m", "mfgr.geometry._prep", mode, step_path, out_step, result_path]
    if thickness is not None:
        args.append(repr(float(thickness)))
    success = False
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
        success = True
        return out_step
    finally:
        # Clean up orphan output file on failure
        if not success and os.path.exists(out_step):
            try:
                os.remove(out_step)
            except OSError as exc:
                log.debug("orphan output %s not removed (%s)", out_step, exc)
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
