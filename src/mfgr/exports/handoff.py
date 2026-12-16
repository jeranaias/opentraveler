"""Apache-2.0 Open-Core wire contract exporter: ManufacturingHandoffV1 and EvidenceEnvelopeV1.

Builds, validates, and verifies deterministic JSON envelopes for part handoffs
and routing/inspection/assembly gate runs using standalone Pydantic models with
zero runtime dependencies on external contract packages.

CLI:
    python -m mfgr.exports.handoff handoff <draft.json> --out handoff.json --artifact-dir DIR
    python -m mfgr.exports.handoff evidence --draft <draft.json> --out evidence.json --artifact-dir DIR
    python -m mfgr.exports.handoff verify <wire.json>
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import logging
import math
import re
import sys
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal, Mapping, Sequence

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

from mfgr.exports import units as U
from mfgr.model import (
    Characteristic,
    Draft,
    DraftStatus,
    Requirement,
    ShopConfig,
    approval_hash,
    approval_hash_matches,
)

log = logging.getLogger(__name__)

SAFE_TOKEN_PATTERN = r"^[A-Za-z0-9._-]{1,64}$"
SHA256_PATTERN = r"^[0-9a-f]{64}$"
_SEG = r"(?:\.[A-Za-z0-9_-]|[A-Za-z0-9_-])(?:[A-Za-z0-9_-]|\.[A-Za-z0-9_-])*"
REL_POSIX_PATTERN = rf"^{_SEG}(?:/{_SEG})*$"

SAFE_TOKEN_RE = re.compile(SAFE_TOKEN_PATTERN)
SHA256_RE = re.compile(SHA256_PATTERN)
WINDOWS_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
WINDOWS_DRIVE_ANY_RE = re.compile(r"(?:^|[\s\"'=(\[<,;])[A-Za-z]:[/\\]")
LOCAL_UNIX_PREFIXES = (
    "/home/",
    "/Users/",
    "/tmp/",
    "/var/",
    "/etc/",
    "/mnt/",
    "/data/",
    "/root/",
    "/opt/",
    "/srv/",
    "/private/",
)
# a local prefix counts only where a path starts: at the start of the text or after whitespace or
# punctuation, never inside a relative path or URL ("exports/data/x", "https://host/data/x")
LOCAL_UNIX_PATH_RE = re.compile(
    r"(?:^|[\s\"'=(\[<,;])(?:" + "|".join(re.escape(p) for p in LOCAL_UNIX_PREFIXES) + ")"
)
# producer_system: the open core, Datum, or an operator-chosen "x-" name (edited in place in v1)
PRODUCER_SYSTEM_PATTERN = r"^(datum|opentraveler|x-[a-z0-9][a-z0-9_-]{0,62})$"

MM_PER_IN = 25.4

VALID_PROCESS_FAMILIES: tuple[str, ...] = (
    "machined",
    "routed_panel",
    "printed",
    "moulded_shell",
    "wound_tube",
    "cored_control_surface",
    "buy",
    "consumable",
)

ArtifactRole = Literal[
    "input",
    "output",
    "drawing",
    "step",
    "3mf",
    "sqlite_db",
    "sqlite_wal",
    "sqlite_shm",
    "report",
]
TolUnit = Literal["mm", "in", "deg", "kg", "g", "N", "W", "min", "s", "ea", "dimensionless"]
SafeToken = Annotated[str, Field(min_length=1, max_length=64, pattern=SAFE_TOKEN_PATTERN)]
Sha256Hex = Annotated[str, Field(min_length=64, max_length=64, pattern=SHA256_PATTERN)]
RelPosixPath = Annotated[str, Field(min_length=1, max_length=240, pattern=REL_POSIX_PATTERN)]

#: the app's own placeholder identities, matched exactly. A person is never told from a
#: machine by a name prefix ("System Safety Engineer", "Botha"): the actor's explicit
#: ``kind`` ("person" or "agent") says which it is.
_NON_PERSON_EXACT = {"system", "anonymous", "unknown", "unnamed", "unnamed (local mode)"}

__all__ = [
    "AgentActor",
    "ArtifactDigest",
    "BilateralTolerance",
    "ContractActor",
    "EnvelopeFailure",
    "EvidenceEnvelopeV1",
    "HumanSignoffBinding",
    "ManufacturingHandoffV1",
    "PersonActor",
    "PrintFrameSpec",
    "StrictWireModel",
    "SymmetricTolerance",
    "TextTolerance",
    "ToleranceBand",
    "VALID_PROCESS_FAMILIES",
    "artifact_digest",
    "bilateral_to_bounds",
    "build_evidence_envelope",
    "build_manufacturing_handoff",
    "canonical_sha256",
    "collect_draft_artifacts",
    "inward_convert_mm_to_in",
    "main",
    "to_canonical_mm",
    "verify_wire_document",
    "write_evidence_envelope_json",
    "write_handoff_json",
]


def canonical_sha256(payload: Any) -> str:
    """Deterministic SHA-256 over canonical JSON (sorted keys, compact separators, finite values)."""
    raw = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _assert_all_finite(obj: Any, *, field_path: str = "payload") -> None:
    if isinstance(obj, bool):
        return
    if isinstance(obj, float) and not math.isfinite(obj):
        raise ValueError(f"non-finite number forbidden in {field_path}: {obj!r}")
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            _assert_all_finite(v, field_path=f"{field_path}.{k}")
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            _assert_all_finite(v, field_path=f"{field_path}[{i}]")


def _validate_rel_posix_path(v: str) -> str:
    if not v or not isinstance(v, str) or len(v) > 240:
        raise ValueError("path must be a 1..240 char relative POSIX path")
    norm = v.replace("\\", "/").strip()
    if WINDOWS_DRIVE_PREFIX_RE.match(norm) or norm.startswith("/"):
        raise ValueError(f"machine-local or absolute path forbidden in wire contract: {v!r}")
    p = PurePosixPath(norm)
    if ".." in p.parts or "." in p.parts:
        raise ValueError(f"path traversal segments forbidden: {v!r}")
    return str(p)


def _assert_no_local_path_leaks(obj: Any, *, field_path: str = "metadata") -> None:
    if isinstance(obj, str):
        norm = obj.replace("\\", "/")
        if (
            WINDOWS_DRIVE_PREFIX_RE.match(norm)
            or WINDOWS_DRIVE_ANY_RE.search(norm)
            or norm.startswith("//")
            or LOCAL_UNIX_PATH_RE.search(norm)
        ):
            raise ValueError(f"machine-local path leak forbidden in {field_path}: {obj!r}")
    elif isinstance(obj, Mapping):
        for k, val in obj.items():
            _assert_no_local_path_leaks(val, field_path=f"{field_path}.{k}")
    elif isinstance(obj, (list, tuple)):
        for i, val in enumerate(obj):
            _assert_no_local_path_leaks(val, field_path=f"{field_path}[{i}]")


class StrictWireModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PersonActor(StrictWireModel):
    kind: Literal["person"] = "person"
    name: str = Field(min_length=1, max_length=80)
    verified_via: Literal["proxy_header", "cli_os_user", "explicit_api_token"]

    @field_validator("name")
    @classmethod
    def _reject_machine_tokens(cls, v: str) -> str:
        s = v.strip()
        low = s.lower()
        if not s:
            raise ValueError("person actor.name cannot be blank")
        if (
            low.endswith(".py")
            or "/" in s
            or "\\" in s
            or "\x00" in s
            or low in _NON_PERSON_EXACT
        ):
            raise ValueError(f"placeholder, script or path {s!r} cannot claim kind='person'")
        return s


class AgentActor(StrictWireModel):
    kind: Literal["agent"] = "agent"
    name: str = Field(min_length=1, max_length=80)
    model: str = Field(min_length=1, max_length=80)
    verified_via: Literal["explicit_api_token", "stdio_sandbox"]

    @field_validator("name", "model")
    @classmethod
    def _non_blank(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("agent name and model must be non-blank")
        return s


ContractActor = Annotated[PersonActor | AgentActor, Field(discriminator="kind")]


class ArtifactDigest(StrictWireModel):
    rel_path: RelPosixPath
    sha256: Sha256Hex
    size_bytes: StrictInt = Field(ge=0)
    role: ArtifactRole
    exists_verified: Literal[True]

    @field_validator("rel_path")
    @classmethod
    def _rel(cls, v: str) -> str:
        return _validate_rel_posix_path(v)


class BilateralTolerance(StrictWireModel):
    mode: Literal["bilateral"] = "bilateral"
    unit: TolUnit
    plus: float = Field(ge=0.0)
    minus: float = Field(ge=0.0)

    @model_validator(mode="after")
    def _finite(self) -> "BilateralTolerance":
        if not (math.isfinite(self.plus) and math.isfinite(self.minus)):
            raise ValueError("bilateral tolerance bounds must be finite")
        return self


class SymmetricTolerance(StrictWireModel):
    mode: Literal["symmetric"] = "symmetric"
    unit: TolUnit
    abs: float | None = Field(default=None, ge=0.0)
    rel: float | None = Field(default=None, ge=0.0)

    @model_validator(mode="after")
    def _finite_and_non_empty(self) -> "SymmetricTolerance":
        for k in ("abs", "rel"):
            val = getattr(self, k)
            if val is not None and not math.isfinite(val):
                raise ValueError(f"symmetric tolerance.{k} must be finite")
        if self.abs is None and self.rel is None:
            raise ValueError("symmetric tolerance requires abs and/or rel")
        return self


class TextTolerance(StrictWireModel):
    mode: Literal["text"] = "text"
    unit: TolUnit
    text: str = Field(min_length=1, max_length=240)

    @field_validator("text")
    @classmethod
    def _non_blank_text(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("text tolerance cannot be blank whitespace")
        return s


ToleranceBand = Annotated[
    BilateralTolerance | SymmetricTolerance | TextTolerance,
    Field(discriminator="mode"),
]


class EnvelopeFailure(StrictWireModel):
    code: SafeToken
    severity: Literal["critical", "major", "minor"]
    detail: str = Field(min_length=1, max_length=500)
    metric_name: str | None = None
    observed: Any = None
    expected: Any = None

    @model_validator(mode="after")
    def _safe_fields(self) -> "EnvelopeFailure":
        _assert_all_finite(self.observed, field_path="failure.observed")
        _assert_all_finite(self.expected, field_path="failure.expected")
        _assert_no_local_path_leaks(self.detail, field_path="failure.detail")
        _assert_no_local_path_leaks(self.observed, field_path="failure.observed")
        _assert_no_local_path_leaks(self.expected, field_path="failure.expected")
        return self


class EvidenceEnvelopeV1(StrictWireModel):
    """EvidenceEnvelope v1: OpenTraveler gate results wire envelope."""

    schema_version: Literal["1.0"] = "1.0"
    envelope_id: SafeToken
    producer_system: Annotated[str, Field(pattern=PRODUCER_SYSTEM_PATTERN)]
    producer_version: SafeToken
    domain: SafeToken
    requirement_id: SafeToken | None = None
    analysis_name: SafeToken
    actor: ContractActor
    measurement_basis: Literal[
        "MEAS_PHYSICAL",
        "SIM_SOLVER_CONVERGED",
        "SIM_DES_HOLDOUT",
        "CALCULATED_EQUIVALENCE",
        "PREDICTION_ONLY",
    ]
    evidence_grade: Literal["verified", "unvalidated_extrapolation", "prediction_non_evidentiary"]
    result: Literal["pass", "fail", "marginal", "unverified"]
    n_fail: StrictInt = Field(ge=0)
    metrics: dict[str, float | int | bool | str]
    metadata: dict[str, Any] = Field(default_factory=dict)
    tolerances: dict[str, ToleranceBand] = Field(default_factory=dict)
    failures: list[EnvelopeFailure] = Field(default_factory=list)
    artifacts: list[ArtifactDigest] = Field(default_factory=list)
    sqlite_sidecar_policy: Literal["not_applicable", "hashed_or_absent_verified"]
    verified_absent_sidecars: list[RelPosixPath] = Field(default_factory=list)
    timestamp_utc: AwareDatetime

    @model_validator(mode="after")
    def _enforce_evidence_integrity(self) -> "EvidenceEnvelopeV1":
        if self.measurement_basis == "PREDICTION_ONLY":
            if self.evidence_grade != "prediction_non_evidentiary":
                raise ValueError("PREDICTION_ONLY requires evidence_grade='prediction_non_evidentiary'")
            if self.result in ("pass", "marginal"):
                raise ValueError("PREDICTION_ONLY surrogate/prediction cannot pass a requirement")
        elif self.evidence_grade == "prediction_non_evidentiary":
            raise ValueError(f"{self.measurement_basis} cannot use prediction_non_evidentiary grade")

        if self.evidence_grade == "unvalidated_extrapolation" and self.result == "pass":
            raise ValueError("unvalidated_extrapolation cannot return result='pass'")
        if self.evidence_grade == "verified" and len(self.artifacts) < 1:
            raise ValueError("evidence_grade='verified' requires at least 1 SHA-256 verified ArtifactDigest")

        for k, v in self.metrics.items():
            if isinstance(v, float) and not math.isfinite(v):
                raise ValueError(f"NaN/Inf metric forbidden on {k!r}")
        if "n_fail" in self.metrics:
            mf = self.metrics["n_fail"]
            if isinstance(mf, bool) or mf != self.n_fail:
                raise ValueError(f"metrics['n_fail']={mf!r} disagrees with top-level n_fail={self.n_fail}")
        if self.n_fail != len(self.failures):
            raise ValueError(f"n_fail={self.n_fail} disagrees with len(failures)={len(self.failures)}")
        for mk, mv in self.metrics.items():
            if (mk == "n_fail" or mk.endswith(("_blocking_fail", "_fail_count"))) and isinstance(mv, int) and not isinstance(mv, bool):
                if mv > 0 and self.result == "pass":
                    raise ValueError(f"metric {mk}={mv} forbids result='pass'")

        _assert_all_finite(self.metadata, field_path="metadata")
        _assert_no_local_path_leaks(self.metrics, field_path="metrics")
        _assert_no_local_path_leaks(self.metadata, field_path="metadata")
        _assert_no_local_path_leaks(
            {k: v.model_dump(mode="json") for k, v in self.tolerances.items()},
            field_path="tolerances",
        )

        if self.failures and self.result == "pass":
            raise ValueError("non-empty failures[] forbids result='pass'")
        if self.result == "fail" and not self.failures:
            raise ValueError("result='fail' requires at least one entry in failures[]")
        crit_or_major = [f for f in self.failures if f.severity in ("critical", "major")]
        if crit_or_major and self.result != "fail":
            raise ValueError("critical or major failures require result='fail'")

        by_path: dict[str, ArtifactDigest] = {}
        for a in self.artifacts:
            if a.rel_path in by_path:
                raise ValueError(f"duplicate ArtifactDigest.rel_path forbidden: {a.rel_path!r}")
            by_path[a.rel_path] = a

        absent_set = set(self.verified_absent_sidecars)
        for sidecar in self.verified_absent_sidecars:
            _validate_rel_posix_path(sidecar)
        db_paths = [
            a.rel_path
            for a in self.artifacts
            if a.role == "sqlite_db" or a.rel_path.lower().endswith((".db", ".sqlite", ".sqlite3"))
        ]
        if db_paths:
            if self.sqlite_sidecar_policy != "hashed_or_absent_verified":
                raise ValueError("sqlite DB artifacts require sqlite_sidecar_policy='hashed_or_absent_verified'")
            for db_p in db_paths:
                wal_p = f"{db_p}-wal"
                shm_p = f"{db_p}-shm"
                wal_ok = (wal_p in by_path and by_path[wal_p].role == "sqlite_wal") or (wal_p in absent_set)
                shm_ok = (shm_p in by_path and by_path[shm_p].role == "sqlite_shm") or (shm_p in absent_set)
                if not wal_ok:
                    raise ValueError(f"SQLite DB {db_p!r} missing sibling -wal ArtifactDigest or verified_absent_sidecars entry")
                if not shm_ok:
                    raise ValueError(f"SQLite DB {db_p!r} missing sibling -shm ArtifactDigest or verified_absent_sidecars entry")
        return self


class PrintFrameSpec(StrictWireModel):
    unit: Literal["millimeter"] = "millimeter"
    axis_frame: Literal["z_up_right_handed"] = "z_up_right_handed"
    origin_convention: Literal["xy_centered_min_z_zero"] = "xy_centered_min_z_zero"
    ot_namespace: Literal["urn:opentraveler:print-settings:1"] = "urn:opentraveler:print-settings:1"
    slicer_project_settings_mode: Literal["hydrate_from_profile", "embedded_present"] = "hydrate_from_profile"
    overhang_check_angle_deg: float = Field(default=45.0, ge=15.0, le=60.0)
    slicer_support_angle_deg: float = Field(default=45.0, ge=15.0, le=60.0)

    @model_validator(mode="after")
    def _angle_alignment(self) -> "PrintFrameSpec":
        if not (math.isfinite(self.overhang_check_angle_deg) and math.isfinite(self.slicer_support_angle_deg)):
            raise ValueError("print_frame overhang/support angles must be finite")
        if self.slicer_support_angle_deg > self.overhang_check_angle_deg + 10.0:
            raise ValueError("slicer support threshold angle cannot exceed QA overhang gate by >10 deg")
        return self


class HumanSignoffBinding(StrictWireModel):
    handoff_id: SafeToken
    signer: PersonActor
    role: Literal["approver"]
    auth_context: Literal["proxy_sso", "hardware_token", "interactive_tty"] = "proxy_sso"
    signed_at_utc: AwareDatetime
    valid_until_utc: AwareDatetime | None = None
    revoked_at_utc: AwareDatetime | None = None
    payload_sha256: Sha256Hex
    waiver_ids: list[SafeToken] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_temporal_signoff(self) -> "HumanSignoffBinding":
        if self.signer.verified_via == "cli_os_user" and self.auth_context != "interactive_tty":
            raise ValueError("cli_os_user signoff requires interactive_tty auth_context")
        if self.revoked_at_utc is not None and self.revoked_at_utc < self.signed_at_utc:
            raise ValueError("revoked_at_utc cannot precede signed_at_utc")
        if self.valid_until_utc is not None and self.valid_until_utc <= self.signed_at_utc:
            raise ValueError("valid_until_utc must be strictly after signed_at_utc")
        return self


class ManufacturingHandoffV1(StrictWireModel):
    schema_version: Literal["1.0"] = "1.0"
    handoff_id: SafeToken
    datum_issue_name: SafeToken
    datum_manifest_sha256: Sha256Hex
    shop_config_sha256: Sha256Hex | None = None
    part_number: SafeToken
    revision: SafeToken
    canonical_unit: Literal["mm", "in"]
    quantity: StrictInt = Field(ge=1)
    process_family: Literal[
        "machined",
        "routed_panel",
        "printed",
        "moulded_shell",
        "wound_tube",
        "cored_control_surface",
        "buy",
        "consumable",
    ]
    print_frame: PrintFrameSpec | None = None
    requirements: dict[str, ToleranceBand] = Field(min_length=1)
    artifacts: list[ArtifactDigest] = Field(min_length=1)
    signoff: HumanSignoffBinding

    def expected_payload_sha256(self) -> str:
        body = self.model_dump(
            mode="json",
            exclude={"signoff": {"payload_sha256", "revoked_at_utc"}},
            exclude_none=True,
        )
        return canonical_sha256(body)

    def is_authorized_at(self, now_utc: AwareDatetime) -> bool:
        if self.signoff.revoked_at_utc is not None:
            return False
        if self.signoff.valid_until_utc is not None and now_utc >= self.signoff.valid_until_utc:
            return False
        return self.signoff.payload_sha256.lower() == self.expected_payload_sha256()

    @model_validator(mode="after")
    def _check_domain_rules(self) -> "ManufacturingHandoffV1":
        if self.signoff.handoff_id != self.handoff_id:
            raise ValueError("signoff.handoff_id must match parent handoff_id")
        rel_paths = [a.rel_path for a in self.artifacts]
        if len(rel_paths) != len(set(rel_paths)):
            raise ValueError("duplicate ArtifactDigest.rel_path forbidden in ManufacturingHandoff")
        roles = {a.role for a in self.artifacts}
        if self.process_family == "printed":
            if self.canonical_unit != "mm":
                raise ValueError("printed handoffs MUST use canonical_unit='mm'")
            if self.print_frame is None:
                raise ValueError("printed handoff requires explicit PrintFrameSpec")
            if not roles.intersection({"3mf", "step"}):
                raise ValueError("printed handoff requires at least one '3mf' or 'step' primary CAD artifact")
        else:
            if self.print_frame is not None:
                raise ValueError(f"non-printed process_family={self.process_family!r} forbids print_frame")
            if self.process_family in ("machined", "routed_panel", "moulded_shell", "wound_tube", "cored_control_surface"):
                if not roles.intersection({"step", "drawing"}):
                    raise ValueError(f"{self.process_family} handoff requires at least one 'step' or 'drawing' artifact")
        for req_name, tol in self.requirements.items():
            if tol.unit in ("mm", "in") and tol.unit != self.canonical_unit:
                raise ValueError(f"unit mismatch on requirement {req_name!r}: expected {self.canonical_unit}, got {tol.unit}")
        if self.signoff.payload_sha256.lower() != self.expected_payload_sha256():
            raise ValueError("signoff.payload_sha256 does not match canonical handoff payload hash")
        return self


def to_canonical_mm(value: float, unit: Literal["mm", "in"]) -> float:
    if not math.isfinite(value):
        raise ValueError(f"non-finite dimension value: {value!r}")
    return value if unit == "mm" else value * MM_PER_IN


def bilateral_to_bounds(nominal: float, tol: ToleranceBand) -> tuple[float, float]:
    if not math.isfinite(nominal):
        raise ValueError(f"non-finite nominal: {nominal!r}")
    if isinstance(tol, BilateralTolerance):
        return (nominal - tol.minus, nominal + tol.plus)
    if isinstance(tol, SymmetricTolerance):
        band = max(tol.abs or 0.0, (tol.rel or 0.0) * abs(nominal))
        return (nominal - band, nominal + band)
    raise ValueError("text tolerance cannot convert directly to numeric bounds")


def inward_convert_mm_to_in(lower_mm: float, upper_mm: float, decimals: int = 4) -> tuple[float, float]:
    if not (math.isfinite(lower_mm) and math.isfinite(upper_mm)) or lower_mm > upper_mm:
        raise ValueError(f"invalid mm tolerance interval [{lower_mm}, {upper_mm}]")
    scale = 10**decimals
    lo_in = math.ceil((lower_mm / MM_PER_IN) * scale - 1e-9) / scale
    hi_in = math.floor((upper_mm / MM_PER_IN) * scale + 1e-9) / scale
    if lo_in > hi_in:
        raise ValueError(f"inch conversion collapses tolerance zone [{lower_mm}, {upper_mm}] mm at {decimals} dp")
    return (lo_in, hi_in)


def _producer_version() -> str:
    try:
        v = importlib.metadata.version("mfgr")
        if SAFE_TOKEN_RE.fullmatch(v):
            return v
    except importlib.metadata.PackageNotFoundError:
        log.debug("mfgr package metadata not installed; using source version 0.1.0")
    return "0.1.0"


def _file_sha256_and_size(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            total += len(chunk)
            h.update(chunk)
    return h.hexdigest(), total


def artifact_digest(
    path: str | Path,
    *,
    role: ArtifactRole,
    base_dir: str | Path | None = None,
    rel_path: str | None = None,
) -> ArtifactDigest:
    """Hash a verified existing file on disk into an ``ArtifactDigest`` with no host paths."""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"artifact file does not exist: {p.name}")
    resolved = p.resolve()
    if rel_path is not None:
        clean_rel = _validate_rel_posix_path(rel_path)
    elif base_dir is not None:
        base_resolved = Path(base_dir).resolve()
        try:
            clean_rel = _validate_rel_posix_path(resolved.relative_to(base_resolved).as_posix())
        except ValueError as exc:
            raise ValueError(f"artifact {p.name!r} escapes base_dir") from exc
    else:
        clean_rel = _validate_rel_posix_path(resolved.name)
    digest, size = _file_sha256_and_size(resolved)
    return ArtifactDigest(
        rel_path=clean_rel,
        sha256=digest,
        size_bytes=size,
        role=role,
        exists_verified=True,
    )


def collect_draft_artifacts(draft: Draft, artifact_dir: str | Path | None = None) -> list[ArtifactDigest]:
    """Collect verified CAD/drawing/3MF ``ArtifactDigest`` records strictly inside ``artifact_dir``.

    Only the part's own files: the paths the draft names (STEP, source, drawing PDF/SVG/DXF),
    resolved inside ``artifact_dir``, plus the 3MF files sitting directly beside the part's own
    STEP. Nothing is found by searching the tree, so other parts' files in a shared folder are
    never hashed into this part's handoff.
    """
    if artifact_dir is None:
        return []
    base = Path(artifact_dir).resolve()
    if not base.is_dir():
        return []

    found: dict[str, ArtifactDigest] = {}

    def _try_add(candidate: str | Path | None, role: ArtifactRole) -> Path | None:
        if not candidate:
            return None
        raw_str = str(candidate).replace("\\", "/")
        raw_p = Path(raw_str)
        if raw_p.is_absolute():
            cp = raw_p
        elif ".." not in raw_p.parts:
            cp = base / raw_p
        else:
            return None
        try:
            res = cp.resolve()
        except OSError:
            return None
        if res.is_file() and res.is_relative_to(base):
            dig = artifact_digest(res, role=role, base_dir=base)
            found.setdefault(dig.rel_path, dig)
            return res
        return None

    step_files = [_try_add(draft.part.step_path, "step"), _try_add(draft.geometry.source_file, "step")]
    for step_dir in sorted({p.parent for p in step_files if p is not None}):
        for p in sorted(step_dir.glob("*.3mf")):
            if p.is_file() and p.resolve().is_relative_to(base):
                dig = artifact_digest(p, role="3mf", base_dir=base)
                found.setdefault(dig.rel_path, dig)

    _try_add(draft.part.drawing_pdf, "drawing")
    _try_add(draft.drawing.pdf_path, "drawing")
    _try_add(draft.drawing.svg_path, "drawing")
    _try_add(draft.drawing.dxf_path, "drawing")

    return [found[k] for k in sorted(found)]


def _normalize_artifacts(
    artifacts: Sequence[ArtifactDigest | Mapping[str, Any]] | None,
    *,
    draft: Draft | None = None,
    artifact_dir: str | Path | None = None,
) -> list[ArtifactDigest]:
    if artifacts is not None:
        return [
            a if isinstance(a, ArtifactDigest) else ArtifactDigest.model_validate(a)
            for a in artifacts
        ]
    if draft is not None:
        return collect_draft_artifacts(draft, artifact_dir=artifact_dir)
    return []


def _sanitize_token(raw: str | None, *, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (raw or "").strip()).strip("-._")
    tok = (cleaned or fallback)[:64]
    if not SAFE_TOKEN_RE.fullmatch(tok):
        return fallback[:64]
    return tok


def _parse_utc_dt(val: datetime | str | None, *, label: str) -> datetime:
    if isinstance(val, datetime):
        if val.tzinfo is None or val.utcoffset() is None:
            raise ValueError(f"{label} must be timezone-aware")
        return val
    if not val or not isinstance(val, str):
        raise ValueError(f"{label} is required")
    dt = datetime.fromisoformat(val.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{label} must include a timezone offset or 'Z'")
    return dt


def _resolve_process_family(draft: Draft) -> str:
    for explicit in (draft.routing.family, draft.part.process_family):
        if explicit is not None and explicit.strip():
            fam = explicit.strip()
            if fam not in VALID_PROCESS_FAMILIES:
                raise ValueError(
                    f"invalid process_family {fam!r}; expected one of {', '.join(VALID_PROCESS_FAMILIES)}"
                )
    mb = (draft.part.make_buy or "make").strip().lower()
    if mb in ("buy", "consumable"):
        return mb
    for candidate in (draft.routing.family, draft.part.process_family):
        if candidate is not None and candidate.strip():
            return candidate.strip()
    if draft.routing.print_spec is not None or draft.part.print_spec is not None:
        return "printed"
    return "machined"


def _characteristic_to_tolerance(c: Characteristic, canonical_unit: Literal["mm", "in"]) -> ToleranceBand:
    for name, num in (("nominal", c.nominal), ("plus", c.plus), ("minus", c.minus)):
        if not math.isfinite(num):
            raise ValueError(f"non-finite {name} on characteristic {c.id!r}: {num!r}")
    if c.plus < 0.0 or c.minus < 0.0:
        raise ValueError(f"negative tolerance on characteristic {c.id!r}")

    if U.is_attribute(c):
        unit: TolUnit = c.unit if c.unit in ("deg", "kg", "ea") else canonical_unit
        text = (c.label or c.description or "GO / NO-GO").strip()[:240] or "GO / NO-GO"
        return TextTolerance(unit=unit, text=text)

    if c.unit == "mm" and canonical_unit == "in":
        req = U.requirement(c, "in")
        if abs(req.plus - req.minus) <= 1e-12 and req.plus > 0.0:
            return SymmetricTolerance(unit="in", abs=req.plus)
        return BilateralTolerance(unit="in", plus=req.plus, minus=req.minus)

    unit_out: TolUnit = c.unit  # mm, deg, kg, ea
    if abs(c.plus - c.minus) <= 1e-12 and c.plus > 0.0:
        return SymmetricTolerance(unit=unit_out, abs=float(c.plus))
    return BilateralTolerance(unit=unit_out, plus=float(c.plus), minus=float(c.minus))


def _requirement_to_tolerance(r: Requirement, canonical_unit: Literal["mm", "in"]) -> ToleranceBand:
    for name, num in (("nominal", r.nominal), ("plus", r.plus), ("minus", r.minus)):
        if not math.isfinite(num):
            raise ValueError(f"non-finite {name} on requirement {r.feature!r}: {num!r}")
    if r.plus < 0.0 or r.minus < 0.0:
        raise ValueError(f"negative tolerance on requirement {r.feature!r}")
    if r.unit == "mm" and canonical_unit == "in":
        lo_in, hi_in = inward_convert_mm_to_in(r.nominal - r.minus, r.nominal + r.plus)
        nom_in = min(max(round(r.nominal / MM_PER_IN, 4), lo_in), hi_in)
        plus_in = round(max(0.0, hi_in - nom_in), 4)
        minus_in = round(max(0.0, nom_in - lo_in), 4)
        if abs(plus_in - minus_in) <= 1e-12 and plus_in > 0.0:
            return SymmetricTolerance(unit="in", abs=plus_in)
        return BilateralTolerance(unit="in", plus=plus_in, minus=minus_in)
    unit_out: TolUnit = r.unit
    if abs(r.plus - r.minus) <= 1e-12 and r.plus > 0.0:
        return SymmetricTolerance(unit=unit_out, abs=float(r.plus))
    return BilateralTolerance(unit=unit_out, plus=float(r.plus), minus=float(r.minus))


def _build_requirements(draft: Draft, canonical_unit: Literal["mm", "in"]) -> dict[str, ToleranceBand]:
    reqs: dict[str, ToleranceBand] = {}
    for c in draft.inspection.characteristics:
        key = c.id.strip() or f"C_{len(reqs) + 1}"
        reqs[key] = _characteristic_to_tolerance(c, canonical_unit)
    if not reqs:
        for i, r in enumerate(draft.part.requirements, start=1):
            key = _sanitize_token(r.feature, fallback=f"R{i:03d}")
            if key in reqs:
                key = f"{key[:58]}_{i}"
            reqs[key] = _requirement_to_tolerance(r, canonical_unit)
    if not reqs:
        raise ValueError("ManufacturingHandoffV1 requires at least 1 inspection characteristic or part requirement")
    return reqs


def build_manufacturing_handoff(
    draft: Draft,
    *,
    handoff_id: str | None = None,
    datum_issue_name: str | None = None,
    datum_manifest_sha256: str | None = None,
    shop: ShopConfig | None = None,
    shop_config_sha256: str | None = None,
    canonical_unit: Literal["mm", "in"] = "mm",
    artifacts: Sequence[ArtifactDigest | Mapping[str, Any]] | None = None,
    artifact_dir: str | Path | None = None,
    verified_via: Literal["proxy_header", "cli_os_user", "explicit_api_token"] = "proxy_header",
    auth_context: Literal["proxy_sso", "hardware_token", "interactive_tty"] | None = None,
    signed_at_utc: datetime | str | None = None,
    valid_until_utc: datetime | str | None = None,
    waiver_ids: Sequence[str] = (),
    print_frame: PrintFrameSpec | Mapping[str, Any] | None = None,
    slicer_project_settings_mode: Literal["hydrate_from_profile", "embedded_present"] = "hydrate_from_profile",
    overhang_check_angle_deg: float = 45.0,
    slicer_support_angle_deg: float = 45.0,
) -> ManufacturingHandoffV1:
    """Build and strictly validate a deterministic ``ManufacturingHandoffV1`` payload from a ``Draft``."""
    _assert_all_finite(draft.model_dump(mode="python"), field_path="draft")

    if draft.status not in (DraftStatus.approved, DraftStatus.releasing, DraftStatus.released):
        raise ValueError(f"cannot build ManufacturingHandoffV1 from unapproved draft status={draft.status.value!r}")

    if draft.approval_sha256 and not approval_hash_matches(draft, draft.approval_sha256):
        raise ValueError("draft approval_sha256 does not match current draft content hash")

    qty = draft.part.quantity
    if isinstance(qty, bool) or not isinstance(qty, int) or qty < 1:
        raise ValueError(f"draft.part.quantity must be a positive integer, got {qty!r}")

    if canonical_unit not in ("mm", "in"):
        raise ValueError(f"canonical_unit must be 'mm' or 'in', got {canonical_unit!r}")

    process_family = _resolve_process_family(draft)
    part_number = draft.part.part_number.strip()
    revision = draft.part.revision.strip()
    eff_handoff_id = handoff_id if handoff_id is not None else _sanitize_token(
        f"handoff-{draft.id}", fallback="handoff-1"
    )
    eff_issue_name = datum_issue_name if datum_issue_name is not None else _sanitize_token(
        draft.part.project or draft.id, fallback="issue-1"
    )
    eff_manifest_sha = datum_manifest_sha256 or draft.approval_sha256 or approval_hash(draft)

    eff_shop_sha = shop_config_sha256
    if eff_shop_sha is None and shop is not None:
        eff_shop_sha = canonical_sha256(shop.model_dump(mode="json", exclude_none=True))

    eff_auth_ctx = auth_context
    if eff_auth_ctx is None:
        eff_auth_ctx = "interactive_tty" if verified_via == "cli_os_user" else "proxy_sso"

    signer = PersonActor(name=draft.approved_by or "", verified_via=verified_via)
    signed_dt = _parse_utc_dt(signed_at_utc or draft.approved_at, label="signed_at_utc")
    valid_dt = _parse_utc_dt(valid_until_utc, label="valid_until_utc") if valid_until_utc is not None else None

    eff_print_frame: PrintFrameSpec | None = None
    if process_family == "printed":
        if print_frame is not None:
            eff_print_frame = (
                print_frame if isinstance(print_frame, PrintFrameSpec) else PrintFrameSpec.model_validate(print_frame)
            )
        else:
            eff_print_frame = PrintFrameSpec(
                slicer_project_settings_mode=slicer_project_settings_mode,
                overhang_check_angle_deg=overhang_check_angle_deg,
                slicer_support_angle_deg=slicer_support_angle_deg,
            )
    elif print_frame is not None:
        raise ValueError(f"non-printed process_family={process_family!r} forbids print_frame")

    art_list = _normalize_artifacts(artifacts, draft=draft, artifact_dir=artifact_dir)
    requirements = _build_requirements(draft, canonical_unit)

    placeholder_signoff = HumanSignoffBinding(
        handoff_id=eff_handoff_id,
        signer=signer,
        role="approver",
        auth_context=eff_auth_ctx,
        signed_at_utc=signed_dt,
        valid_until_utc=valid_dt,
        revoked_at_utc=None,
        payload_sha256="0" * 64,
        waiver_ids=list(waiver_ids),
    )

    body_for_hash: dict[str, Any] = {
        "schema_version": "1.0",
        "handoff_id": eff_handoff_id,
        "datum_issue_name": eff_issue_name,
        "datum_manifest_sha256": eff_manifest_sha,
        "part_number": part_number,
        "revision": revision,
        "canonical_unit": canonical_unit,
        "quantity": qty,
        "process_family": process_family,
        "requirements": {k: v.model_dump(mode="json", exclude_none=True) for k, v in requirements.items()},
        "artifacts": [a.model_dump(mode="json", exclude_none=True) for a in art_list],
        "signoff": placeholder_signoff.model_dump(
            mode="json",
            exclude={"payload_sha256", "revoked_at_utc"},
            exclude_none=True,
        ),
    }
    if eff_shop_sha is not None:
        body_for_hash["shop_config_sha256"] = eff_shop_sha
    if eff_print_frame is not None:
        body_for_hash["print_frame"] = eff_print_frame.model_dump(mode="json", exclude_none=True)

    payload_digest = canonical_sha256(body_for_hash)
    final_signoff = HumanSignoffBinding(
        handoff_id=eff_handoff_id,
        signer=signer,
        role="approver",
        auth_context=eff_auth_ctx,
        signed_at_utc=signed_dt,
        valid_until_utc=valid_dt,
        revoked_at_utc=None,
        payload_sha256=payload_digest,
        waiver_ids=list(waiver_ids),
    )

    return ManufacturingHandoffV1(
        schema_version="1.0",
        handoff_id=eff_handoff_id,
        datum_issue_name=eff_issue_name,
        datum_manifest_sha256=eff_manifest_sha,
        shop_config_sha256=eff_shop_sha,
        part_number=part_number,
        revision=revision,
        canonical_unit=canonical_unit,
        quantity=qty,
        process_family=process_family,  # type: ignore[arg-type]
        print_frame=eff_print_frame,
        requirements=requirements,
        artifacts=art_list,
        signoff=final_signoff,
    )


def _resolve_sqlite_sidecars(
    art_list: list[ArtifactDigest],
    *,
    artifact_dir: str | Path | None,
    verified_absent_sidecars: Sequence[str] | None,
    sqlite_sidecar_policy: Literal["not_applicable", "hashed_or_absent_verified"] | None,
) -> tuple[list[ArtifactDigest], Literal["not_applicable", "hashed_or_absent_verified"], list[str]]:
    by_path = {a.rel_path: a for a in art_list}
    absent = list(verified_absent_sidecars or ())
    db_paths = [
        a.rel_path
        for a in art_list
        if a.role == "sqlite_db" or a.rel_path.lower().endswith((".db", ".sqlite", ".sqlite3"))
    ]
    if not db_paths:
        return art_list, sqlite_sidecar_policy or "not_applicable", absent

    policy: Literal["not_applicable", "hashed_or_absent_verified"] = (
        sqlite_sidecar_policy or "hashed_or_absent_verified"
    )
    if artifact_dir is not None:
        base = Path(artifact_dir).resolve()
        for db_p in db_paths:
            for suffix, role in (("-wal", "sqlite_wal"), ("-shm", "sqlite_shm")):
                rel_side = f"{db_p}{suffix}"
                if rel_side in by_path or rel_side in absent:
                    continue
                cand = (base / rel_side).resolve()
                if cand.is_relative_to(base) and cand.is_file():
                    dig = artifact_digest(cand, role=role, base_dir=base)
                    art_list.append(dig)
                    by_path[dig.rel_path] = dig
                elif not cand.exists():
                    absent.append(rel_side)
    return art_list, policy, absent


def _collect_draft_gate_failures(
    draft: Draft,
    drawing_gate: Mapping[str, Any] | None,
) -> tuple[list[EnvelopeFailure], dict[str, Any]]:
    failures: list[EnvelopeFailure] = []
    ops_ready = sum(1 for op in draft.routing.operations if op.confidence.ready)
    chars_ready = sum(1 for c in draft.inspection.characteristics if c.confidence.ready)

    for op in sorted(draft.routing.operations, key=lambda o: o.seq):
        if not op.confidence.ready:
            why = "; ".join(op.confidence.reasons) or "operation time/parameters not ready"
            failures.append(
                EnvelopeFailure(
                    code=f"ROUTING_OP_{op.seq}",
                    severity="major",
                    detail=why[:500],
                    metric_name="routing_ops_ready",
                    observed=False,
                    expected=True,
                )
            )

    for idx, q in enumerate(draft.routing.questions, start=1):
        failures.append(
            EnvelopeFailure(
                code=f"ROUTING_QUESTION_{idx}",
                severity="major",
                detail=f"open routing question: {q}"[:500],
                metric_name="open_questions",
                observed=len(draft.routing.questions),
                expected=0,
            )
        )

    for c in draft.inspection.characteristics:
        if not c.confidence.ready:
            why = "; ".join(c.confidence.reasons) or "characteristic tolerance/gauge not ready"
            failures.append(
                EnvelopeFailure(
                    code=f"INSPECTION_{_sanitize_token(c.id, fallback='CHAR')}",
                    severity="critical" if c.critical else "major",
                    detail=why[:500],
                    metric_name="inspection_chars_ready",
                    observed=False,
                    expected=True,
                )
            )

    if draft.drawing.required:
        if drawing_gate is not None:
            if not drawing_gate.get("attached") and not drawing_gate.get("not_required"):
                for chk in drawing_gate.get("checks_failed") or ():
                    failures.append(
                        EnvelopeFailure(
                            code="DRAWING_SELF_CHECK",
                            severity="major",
                            detail=f"drawing check failed: {chk}"[:500],
                        )
                    )
                checker = drawing_gate.get("checker") or {}
                crit = int(checker.get("critical") or 0)
                maj = int(checker.get("major") or 0)
                if crit > 0 or maj > 0 or checker.get("ok") is False:
                    failures.append(
                        EnvelopeFailure(
                            code="DRAWING_LINT_GATE",
                            severity="critical" if crit > 0 else "major",
                            detail=f"drawing checker failed (critical={crit}, major={maj})",
                            metric_name="drawing_checks_failed",
                            observed=crit + maj,
                            expected=0,
                        )
                    )
                elif checker.get("ok") is None and checker.get("error"):
                    failures.append(
                        EnvelopeFailure(
                            code="DRAWING_LINT_UNCHECKED",
                            severity="major",
                            detail=str(checker.get("error"))[:500],
                        )
                    )
        else:
            for chk_name, ok in sorted(draft.drawing.checks.items()):
                if not ok:
                    failures.append(
                        EnvelopeFailure(
                            code=f"DRAWING_{_sanitize_token(chk_name, fallback='CHECK')}",
                            severity="major",
                            detail=f"drawing check {chk_name!r} failed",
                            observed=False,
                            expected=True,
                        )
                    )
            if not draft.drawing.confidence.ready:
                why = "; ".join(draft.drawing.confidence.reasons) or "drawing not ready"
                failures.append(
                    EnvelopeFailure(
                        code="DRAWING_CONFIDENCE",
                        severity="major",
                        detail=why[:500],
                        observed=False,
                        expected=True,
                    )
                )

    metrics: dict[str, Any] = {
        "routing_ops_total": len(draft.routing.operations),
        "routing_ops_ready": ops_ready,
        "inspection_chars_total": len(draft.inspection.characteristics),
        "inspection_chars_ready": chars_ready,
        "open_questions": len(draft.routing.questions),
    }
    return failures, metrics


def _collect_assembly_gate_failures(
    assembly: Any,
    shop: ShopConfig | None,
    *,
    run_checks_now: bool,
) -> tuple[list[EnvelopeFailure], dict[str, Any]]:
    from mfgr.assembly.checks import run_checks

    checks = run_checks(assembly, shop) if (run_checks_now or not getattr(assembly, "checks", None)) else list(assembly.checks)
    failures: list[EnvelopeFailure] = []
    waived_count = 0
    warn_count = 0
    for chk in checks:
        if chk.ok:
            continue
        if chk.waived:
            waived_count += 1
            continue
        if chk.mode == "warn" or chk.severity in ("minor", "info"):
            warn_count += 1
            continue
        sev: Literal["critical", "major", "minor"] = "critical" if chk.severity == "critical" else "major"
        detail = "; ".join(chk.findings)[:500] or chk.name
        failures.append(
            EnvelopeFailure(
                code=_sanitize_token(chk.id, fallback="ASM_CHECK"),
                severity=sev,
                detail=detail,
                metric_name="assembly_blocking_fail",
                observed=len(chk.findings) or 1,
                expected=0,
            )
        )
    metrics: dict[str, Any] = {
        "assembly_checks_total": len(checks),
        "assembly_blocking_fail": len(failures),
        "assembly_waived_count": waived_count,
        "assembly_warn_count": warn_count,
    }
    return failures, metrics


def build_evidence_envelope(
    *,
    draft: Draft | None = None,
    assembly: Any | None = None,
    shop: ShopConfig | None = None,
    drawing_gate: Mapping[str, Any] | None = None,
    run_assembly_checks: bool = True,
    envelope_id: str | None = None,
    domain: str | None = None,
    requirement_id: str | None = None,
    analysis_name: str | None = None,
    actor: ContractActor | Mapping[str, Any] | None = None,
    measurement_basis: Literal[
        "MEAS_PHYSICAL",
        "SIM_SOLVER_CONVERGED",
        "SIM_DES_HOLDOUT",
        "CALCULATED_EQUIVALENCE",
        "PREDICTION_ONLY",
    ] = "CALCULATED_EQUIVALENCE",
    evidence_grade: Literal["verified", "unvalidated_extrapolation", "prediction_non_evidentiary"] | None = None,
    result: Literal["pass", "fail", "marginal", "unverified"] | None = None,
    metrics: Mapping[str, float | int | bool | str] | None = None,
    metadata: Mapping[str, Any] | None = None,
    tolerances: Mapping[str, ToleranceBand | Mapping[str, Any]] | None = None,
    failures: Sequence[EnvelopeFailure | Mapping[str, Any]] | None = None,
    artifacts: Sequence[ArtifactDigest | Mapping[str, Any]] | None = None,
    artifact_dir: str | Path | None = None,
    sqlite_sidecar_policy: Literal["not_applicable", "hashed_or_absent_verified"] | None = None,
    verified_absent_sidecars: Sequence[str] | None = None,
    timestamp_utc: datetime | str | None = None,
) -> EvidenceEnvelopeV1:
    """Summarize routing/inspection/assembly deterministic gate checks into ``EvidenceEnvelopeV1``."""
    if draft is not None:
        _assert_all_finite(draft.model_dump(mode="python"), field_path="draft")
    if assembly is not None:
        _assert_all_finite(assembly.model_dump(mode="python"), field_path="assembly")

    art_list = _normalize_artifacts(artifacts, draft=draft, artifact_dir=artifact_dir)
    art_list, eff_sidecar_policy, eff_absent = _resolve_sqlite_sidecars(
        list(art_list),
        artifact_dir=artifact_dir,
        verified_absent_sidecars=verified_absent_sidecars,
        sqlite_sidecar_policy=sqlite_sidecar_policy,
    )

    collected_failures: list[EnvelopeFailure] = []
    collected_metrics: dict[str, float | int | bool | str] = {}

    if draft is not None:
        df, dm = _collect_draft_gate_failures(draft, drawing_gate)
        collected_failures.extend(df)
        collected_metrics.update(dm)
    if assembly is not None:
        af, am = _collect_assembly_gate_failures(assembly, shop, run_checks_now=run_assembly_checks)
        collected_failures.extend(af)
        collected_metrics.update(am)

    if failures is not None:
        collected_failures = [
            f if isinstance(f, EnvelopeFailure) else EnvelopeFailure.model_validate(f)
            for f in failures
        ]

    if metrics is not None:
        _assert_all_finite(metrics, field_path="metrics")
        collected_metrics.update(dict(metrics))

    n_fail = len(collected_failures)
    collected_metrics["n_fail"] = n_fail

    if actor is None:
        eff_actor: ContractActor = AgentActor(
            name="opentraveler-gate",
            model="deterministic-rules-v1",
            verified_via="stdio_sandbox",
        )
    elif isinstance(actor, (PersonActor, AgentActor)):
        eff_actor = actor
    elif isinstance(actor, Mapping):
        kind = actor.get("kind")
        if kind == "person":
            eff_actor = PersonActor.model_validate(actor)
        elif kind == "agent":
            eff_actor = AgentActor.model_validate(actor)
        else:
            raise ValueError(f"actor.kind must be 'person' or 'agent', got {kind!r}")
    else:
        raise TypeError(f"invalid actor type: {type(actor).__name__}")

    eff_grade = evidence_grade
    if eff_grade is None:
        if measurement_basis == "PREDICTION_ONLY":
            eff_grade = "prediction_non_evidentiary"
        elif art_list:
            eff_grade = "verified"
        else:
            eff_grade = "unvalidated_extrapolation"

    eff_result = result
    if eff_result is None:
        if measurement_basis == "PREDICTION_ONLY":
            eff_result = "fail" if collected_failures else "unverified"
        elif collected_failures:
            eff_result = "fail"
        elif eff_grade == "unvalidated_extrapolation":
            eff_result = "unverified"
        else:
            eff_result = "pass"

    eff_meta: dict[str, Any] = {}
    if draft is not None:
        eff_meta["part_number"] = draft.part.part_number
        eff_meta["revision"] = draft.part.revision
        eff_meta["draft_id"] = draft.id
        eff_meta["draft_status"] = draft.status.value
    if assembly is not None:
        eff_meta["assembly_id"] = assembly.id
        eff_meta["assembly_root"] = assembly.root
        eff_meta["assembly_revision"] = assembly.revision
        eff_meta["assembly_status"] = assembly.status
    if metadata is not None:
        eff_meta.update(dict(metadata))

    eff_tols: dict[str, ToleranceBand] = {}
    if tolerances is not None:
        for k, v in tolerances.items():
            if isinstance(v, (BilateralTolerance, SymmetricTolerance, TextTolerance)):
                eff_tols[k] = v
            else:
                mode = v.get("mode") if isinstance(v, Mapping) else None
                if mode == "bilateral":
                    eff_tols[k] = BilateralTolerance.model_validate(v)
                elif mode == "symmetric":
                    eff_tols[k] = SymmetricTolerance.model_validate(v)
                elif mode == "text":
                    eff_tols[k] = TextTolerance.model_validate(v)
                else:
                    raise ValueError(f"invalid tolerance mode on {k!r}: {mode!r}")

    default_id_seed = draft.id if draft is not None else (assembly.id if assembly is not None else "gate")
    eff_env_id = envelope_id or _sanitize_token(f"env-{default_id_seed}", fallback="env-1")
    eff_domain = domain or (
        "assembly_gates" if (assembly is not None and draft is None) else "manufacturing_gates"
    )
    eff_analysis = analysis_name or (
        "assembly_release_gates" if (assembly is not None and draft is None) else "routing_inspection_gates"
    )
    ts = (
        _parse_utc_dt(timestamp_utc, label="timestamp_utc")
        if timestamp_utc is not None
        else datetime.now(timezone.utc)
    )

    return EvidenceEnvelopeV1(
        schema_version="1.0",
        envelope_id=eff_env_id,
        producer_system="opentraveler",
        producer_version=_producer_version(),
        domain=eff_domain,
        requirement_id=requirement_id,
        analysis_name=eff_analysis,
        actor=eff_actor,
        measurement_basis=measurement_basis,
        evidence_grade=eff_grade,
        result=eff_result,
        n_fail=n_fail,
        metrics=collected_metrics,
        metadata=eff_meta,
        tolerances=eff_tols,
        failures=collected_failures,
        artifacts=art_list,
        sqlite_sidecar_policy=eff_sidecar_policy,
        verified_absent_sidecars=eff_absent,
        timestamp_utc=ts,
    )


def write_handoff_json(handoff: ManufacturingHandoffV1, out_path: str | Path) -> Path:
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(handoff.model_dump_json(indent=2, exclude_none=True) + "\n", encoding="utf-8")
    return p


def write_evidence_envelope_json(envelope: EvidenceEnvelopeV1, out_path: str | Path) -> Path:
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(envelope.model_dump_json(indent=2, exclude_none=True) + "\n", encoding="utf-8")
    return p


def verify_wire_document(payload: str | bytes | Path | Mapping[str, Any]) -> ManufacturingHandoffV1 | EvidenceEnvelopeV1:
    """Strictly parse and verify a ``ManufacturingHandoffV1`` or ``EvidenceEnvelopeV1`` JSON document."""
    if isinstance(payload, Path):
        data = json.loads(payload.read_text(encoding="utf-8"))
    elif isinstance(payload, (str, bytes)):
        data = json.loads(payload)
    elif isinstance(payload, Mapping):
        data = dict(payload)
    else:
        raise TypeError(f"unsupported wire document type: {type(payload).__name__}")

    if not isinstance(data, dict):
        raise ValueError("wire document root must be a JSON object")
    if "handoff_id" in data and "signoff" in data:
        return ManufacturingHandoffV1.model_validate(data)
    if "envelope_id" in data and "measurement_basis" in data:
        return EvidenceEnvelopeV1.model_validate(data)
    raise ValueError("unrecognized wire contract payload (expected ManufacturingHandoffV1 or EvidenceEnvelopeV1)")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m mfgr.exports.handoff")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_h = sub.add_parser("handoff", help="Export ManufacturingHandoffV1 JSON from an approved draft.json")
    p_h.add_argument("draft", help="Path to draft.json")
    p_h.add_argument("--out", required=True, help="Output handoff JSON file path")
    p_h.add_argument("--artifact-dir", help="Directory containing STEP/3MF/drawing artifacts (default: draft parent)")
    p_h.add_argument("--shop", help="Optional ShopConfig JSON to hash into shop_config_sha256")
    p_h.add_argument("--units", choices=("mm", "in"), default="mm")
    p_h.add_argument("--handoff-id", help="Explicit SafeToken handoff_id")
    p_h.add_argument("--issue-name", help="Explicit SafeToken datum_issue_name")
    p_h.add_argument("--manifest-sha256", help="Explicit 64-hex manifest SHA-256")
    p_h.add_argument(
        "--verified-via",
        choices=("proxy_header", "cli_os_user", "explicit_api_token"),
        default="cli_os_user",
    )
    p_h.add_argument(
        "--auth-context",
        choices=("proxy_sso", "hardware_token", "interactive_tty"),
    )

    p_e = sub.add_parser("evidence", help="Export EvidenceEnvelopeV1 JSON from draft/assembly gate runs")
    p_e.add_argument("--draft", help="Optional draft.json")
    p_e.add_argument("--assembly", help="Optional assembly.json")
    p_e.add_argument("--out", required=True, help="Output evidence envelope JSON file path")
    p_e.add_argument("--artifact-dir", help="Directory containing verified artifact files")
    p_e.add_argument("--shop", help="Optional ShopConfig JSON for assembly gate checks")
    p_e.add_argument("--envelope-id", help="Explicit SafeToken envelope_id")
    p_e.add_argument("--domain", help="Envelope domain")
    p_e.add_argument("--analysis-name", help="Envelope analysis_name")
    p_e.add_argument("--actor-name", help="Optional human actor name (requires verified-via)")
    p_e.add_argument(
        "--verified-via",
        choices=("proxy_header", "cli_os_user", "explicit_api_token"),
        default="cli_os_user",
    )

    p_v = sub.add_parser("verify", help="Validate a ManufacturingHandoffV1 or EvidenceEnvelopeV1 JSON file")
    p_v.add_argument("file", help="Path to wire contract JSON file")

    args = ap.parse_args(argv)
    if args.cmd == "handoff":
        draft_path = Path(args.draft)
        d = Draft.model_validate_json(draft_path.read_text(encoding="utf-8"))
        shop = ShopConfig.model_validate_json(Path(args.shop).read_text(encoding="utf-8")) if args.shop else None
        art_dir = Path(args.artifact_dir) if args.artifact_dir else draft_path.parent
        handoff = build_manufacturing_handoff(
            d,
            handoff_id=args.handoff_id,
            datum_issue_name=args.issue_name,
            datum_manifest_sha256=args.manifest_sha256,
            shop=shop,
            canonical_unit=args.units,
            artifact_dir=art_dir,
            verified_via=args.verified_via,
            auth_context=args.auth_context,
        )
        out_p = write_handoff_json(handoff, args.out)
        print(f"handoff: {out_p} (sha256={handoff.signoff.payload_sha256})")
        return 0

    if args.cmd == "evidence":
        if not args.draft and not args.assembly:
            ap.error("evidence requires at least one of --draft or --assembly")
        d = Draft.model_validate_json(Path(args.draft).read_text(encoding="utf-8")) if args.draft else None
        asm = None
        if args.assembly:
            from mfgr.assembly.model import AssemblyDraft

            asm = AssemblyDraft.model_validate_json(Path(args.assembly).read_text(encoding="utf-8"))
        shop = ShopConfig.model_validate_json(Path(args.shop).read_text(encoding="utf-8")) if args.shop else None
        art_dir = Path(args.artifact_dir) if args.artifact_dir else (Path(args.draft).parent if args.draft else None)
        actor = PersonActor(name=args.actor_name, verified_via=args.verified_via) if args.actor_name else None
        env = build_evidence_envelope(
            draft=d,
            assembly=asm,
            shop=shop,
            envelope_id=args.envelope_id,
            domain=args.domain,
            analysis_name=args.analysis_name,
            actor=actor,
            artifact_dir=art_dir,
        )
        out_p = write_evidence_envelope_json(env, args.out)
        print(f"evidence: {out_p} (result={env.result}, n_fail={env.n_fail})")
        return 0

    if args.cmd == "verify":
        doc = verify_wire_document(Path(args.file))
        if isinstance(doc, ManufacturingHandoffV1):
            print(f"verified ManufacturingHandoffV1 handoff_id={doc.handoff_id} sha256={doc.signoff.payload_sha256}")
        else:
            print(f"verified EvidenceEnvelopeV1 envelope_id={doc.envelope_id} result={doc.result} n_fail={doc.n_fail}")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
