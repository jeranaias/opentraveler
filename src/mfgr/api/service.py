"""Review workflow: drafting, edits, answers, approval and release.

Rules enforced here (not in the UI):
- An engineer's edit makes that line ``ready=True`` with reason "engineer confirmed",
  and every changed field is written to the append-only audit table. Confirming a
  line *unchanged* needs a reason.
- Every audit row records who acted, how they were identified (local or proxy
  mode, roles), when, what changed and why.
- Approval is refused while any question is open, while a re-draft merge is
  unresolved, or while any line is flagged unless the approver accepts that line
  with a reason. Ordinary flagged lines may share one reason. Critical
  characteristics, print-required lines and the drawing itself need their own
  confirmation and their own reason. The approval is signed with the approver,
  a timestamp and a hash of the approved content.
- Answering a question re-drafts routing, inspection and drawing. Lines the
  engineer edited or confirmed keep the engineer's values; where the re-draft
  changed such a field the line is flagged with a merge (before / yours /
  re-draft) that must be resolved by keeping one value.
- Only an approved draft whose content still matches the signed hash can be released.
- A released draft is frozen: any change goes into a new revision.

Roles (reviewer, approver) are checked by the HTTP layer; see :mod:`mfgr.api.auth`.
"""

from __future__ import annotations

from collections import OrderedDict
import contextlib
from functools import lru_cache
import hashlib
import inspect
import logging
import os
import re
import shutil
import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from mfgr import pipeline
from mfgr.api.auth import Identity
from mfgr.api.carbon import CarbonConfig, basic_release, make_backend, redact_error, release_fn
from mfgr.api.store import ACTING_AUTH, NotFound, Store, content_hash, now
from mfgr.carbon.base import CarbonBackend
from mfgr.model import (Confidence, Draft, DraftStatus, PartInput, PrintSpec, ReleaseResult, answered_questions,
                        approval_hash_matches, approver_problem, open_questions)

log = logging.getLogger(__name__)

ENGINEER_CONFIRMED = "engineer confirmed"
#: audit actions that make someone an author of a draft revision (G047)
AUTHOR_ACTIONS = (
    "edit", "confirm", "merge_resolved", "answer",
    "question_answered", "drawing_attached", "drawing_detached",
)


def independent_approval_from_env(env=None) -> bool:
    """MFGR_INDEPENDENT_APPROVAL=1: the approver must not have edited, confirmed or
    answered anything in the revision they approve. Off by default."""
    v = (env if env is not None else os.environ).get("MFGR_INDEPENDENT_APPROVAL", "")
    return v.strip().lower() in ("1", "true", "yes", "on")


MERGE_REASON = "re-draft changed a value you reviewed; keep yours or take the re-draft"

OP_FIELDS = {"work_center_id", "process_id", "description", "setup_min", "run_min_per_part",
             "machine_min_per_part", "feature_ids", "inspection_characteristic_ids"}
CHAR_FIELDS = {"feature_id", "description", "nominal", "plus", "minus", "unit", "gauge",
               "sampling", "operation_seq", "critical"}
NON_NEGATIVE = {"setup_min", "run_min_per_part", "machine_min_per_part", "plus", "minus"}
# answers that change the part, and therefore the routing, inspection and drawing
PRINT_SPEC_ALIASES: dict[str, str] = {
    "orientation": "orientation",
    "print_spec.orientation": "orientation",
    "load_direction": "load_direction",
    "print_spec.load_direction": "load_direction",
    "design_load_n": "load_n",
    "print_spec.design_load_n": "load_n",
    "load_n": "load_n",
    "print_spec.load_n": "load_n",
    "infill_pct": "infill_pct",
    "print_spec.infill_pct": "infill_pct",
    "layer_height_mm": "layer_mm",
    "print_spec.layer_height_mm": "layer_mm",
    "layer_mm": "layer_mm",
    "print_spec.layer_mm": "layer_mm",
    "wall_count": "walls",
    "print_spec.wall_count": "walls",
    "walls": "walls",
    "print_spec.walls": "walls",
    "structural": "structural",
    "print_spec.structural": "structural",
    "printer": "printer",
    "print_spec.printer": "printer",
    "process": "process",
    "print_spec.process": "process",
    "supports": "supports",
    "print_spec.supports": "supports",
    "infill_pattern": "infill_pattern",
    "print_spec.infill_pattern": "infill_pattern",
    "nozzle_mm": "nozzle_mm",
    "print_spec.nozzle_mm": "nozzle_mm",
    "top_layers": "top_layers",
    "print_spec.top_layers": "top_layers",
    "bottom_layers": "bottom_layers",
    "print_spec.bottom_layers": "bottom_layers",
}
EXTENDED_PART_FIELDS = {
    "cut_dxf_path", "ply_schedule", "cure_cycle", "unit_cost", "currency",
    "facility", "kit_qty", "serialized",
}
ANSWER_FIELDS = (
    {"material", "quantity", "finish", "description", "revision", "datums", "print_spec"}
    | set(PRINT_SPEC_ALIASES)
    | EXTENDED_PART_FIELDS
)
MIN_WAIVER_REASON = 20

_WIN_ABS_RE = re.compile(r"^[A-Za-z]:[\\/]")
_UNIX_HOST_ABS_RE = re.compile(
    r"^/(?:[A-Za-z]/|Users/|home/|tmp/|var/|opt/|mnt/|root/|private/|srv/|etc/|proc/)"
)
_EMBEDDED_WIN_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z]:[\\/][^\s\"'<>|,;)\]]+)")
_EMBEDDED_UNIX_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_:/])(/(?:[A-Za-z]/|Users/|home/|tmp/|var/|opt/|mnt/|root/|private/|srv/)[^\s\"'<>|,;)\]]+)"
)
_PATH_KEYS = {
    "step_path", "source_path", "source_file", "glb_path",
    "svg_path", "pdf_path", "dxf_path", "drawing_pdf", "cut_dxf_path", "dxf_file", "mesh",
}


_WIN_ABS_EMBED_RE = re.compile(r"(?:^|[\\/])[A-Za-z]:[\\/]")


def sanitize_path_value(val: str) -> str:
    """Return a safe workspace basename for any host OS path (never leaks drive letters or host dirs)."""
    if not val:
        return val
    s = val.strip()
    if _WIN_ABS_RE.match(s) or _UNIX_HOST_ABS_RE.match(s) or "\\" in s or "/" in s:
        if "://" in s:
            scheme, _, rest = s.partition("://")
            if scheme.lower() in ("http", "https") and not _WIN_ABS_EMBED_RE.search(rest):
                return s
            tail = rest.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
            return tail or "part.step"
        if s.startswith("/blobs/") or s.startswith("/api/") or s.startswith("/files/"):
            return s
        return s.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return s


def _scrub_embedded_paths(text: str) -> str:
    if not text:
        return text
    if ":" in text or "\\" in text:
        text = _EMBEDDED_WIN_PATH_RE.sub(lambda m: sanitize_path_value(m.group(1)), text)
    if "/" in text:
        text = _EMBEDDED_UNIX_PATH_RE.sub(lambda m: sanitize_path_value(m.group(1)), text)
    return text


def sanitize_payload(obj: Any, *, key: str | None = None) -> Any:
    """Recursively strip absolute host OS paths from a serialized API payload."""
    if isinstance(obj, dict):
        return {k: sanitize_payload(v, key=k) for k, v in obj.items()}
    if isinstance(obj, list):
        return [sanitize_payload(v) for v in obj]
    if isinstance(obj, str):
        if key in _PATH_KEYS:
            return sanitize_path_value(obj)
        if _WIN_ABS_RE.match(obj) or _UNIX_HOST_ABS_RE.match(obj):
            if " " not in obj:
                return sanitize_path_value(obj)
        return _scrub_embedded_paths(obj)
    return obj


def drawing_checker_counts(gate: dict | None) -> tuple[int, int, int]:
    """Return ``(critical, major, total_failed)`` from a drawing gate dict.
    Counts both self-checks failed and linter critical + major findings; returns (0, 0, 0)
    when a shop drawing is attached or no drawing is required."""
    if not gate or gate.get("attached") or gate.get("not_required"):
        return (0, 0, 0)
    checker = gate.get("checker") or {}
    crit = int(checker.get("critical") or 0)
    maj = int(checker.get("major") or 0)
    own_failed = len(gate.get("checks_failed") or ())
    return (crit, maj, own_failed + crit + maj)


def extract_drawing_waiver(appr: dict | None, trail: list[dict] | None = None) -> dict | None:
    """Extract persisted drawing waiver metadata ({waiver_reason, waived_by, waived_at}) if present."""
    if appr:
        for item in appr.get("accepted") or []:
            if isinstance(item, dict) and item.get("ref") == "drawing_waiver":
                why = item.get("waiver_reason") or item.get("reason")
                if why:
                    return {
                        "waiver_reason": why,
                        "waived_by": item.get("waived_by") or appr.get("approved_by"),
                        "waived_at": item.get("waived_at") or appr.get("approved_at"),
                    }
    if trail:
        for row in reversed(trail):
            if row.get("action") == "release_without_drawing":
                new_v = row.get("new") if isinstance(row.get("new"), dict) else {}
                why = new_v.get("waiver_reason") or row.get("reason")
                if why:
                    return {
                        "waiver_reason": why,
                        "waived_by": new_v.get("waived_by") or row.get("actor"),
                        "waived_at": new_v.get("waived_at") or row.get("at"),
                    }
    return None

_DATUM_NOTE = re.compile(r"^\s*datums?\s+([A-Z])\s*=", re.I)


def datum_notes(d: Draft, datums) -> list[str]:
    """The part's notes with the datums the engineer named ({"A": "F012", ...}: a letter and a
    model feature) in place of any earlier note for the same letter. The inspection plan reads
    them as the print's datums ("Datum A = F012 planar face")."""
    if not isinstance(datums, dict) or not datums:
        raise Invalid("datums: send {letter: feature id}, e.g. {\"A\": \"F001\"}")
    feats = {f.id: f for f in d.geometry.features}
    named: dict[str, str] = {}
    for letter, fid in datums.items():
        L = str(letter).strip().upper()
        if not re.fullmatch(r"[A-HJ-NP-Z]", L):
            raise Invalid(f"datum letter {letter!r}: one capital letter (not I or O)")
        f = feats.get(str(fid).strip())
        if f is None:
            raise Invalid(f"datum {L}: {fid!r} is not a feature of this part")
        named[L] = f"Datum {L} = {f.id} {f.kind.value.replace('_', ' ')}"
    if len(set(v.split(" = ")[1].split()[0] for v in named.values())) < len(named):
        raise Invalid("each datum needs its own feature")
    keep = [n for n in d.part.notes if not ((m := _DATUM_NOTE.match(n)) and m.group(1).upper() in named)]
    return keep + [named[L] for L in sorted(named)]
MIN_REASON = 3

Actor = "Identity | str"


class Conflict(Exception):
    """Action not allowed in the draft's current state (HTTP 409)."""

    def __init__(self, message: str, detail: Any = None):
        super().__init__(message)
        self.detail = detail if detail is not None else message


class Invalid(ValueError):
    """Bad input (HTTP 422)."""

    def __init__(self, message: str, detail: Any = None):
        super().__init__(message)
        self.detail = detail if detail is not None else message


def _name(actor) -> str:
    return (actor.user if isinstance(actor, Identity) else actor) or ""


def clean_reason(reason: Any) -> str | None:
    r = reason.strip() if isinstance(reason, str) else ""
    return r if len(r) >= MIN_REASON else None


def needs_line_confirmation(d: Draft, ref: str) -> bool:
    """Lines that can only be accepted as drafted with their own confirmation and reason:
    critical characteristics, print-required lines, the drawing (the print itself) and the
    draft-level confirmations (each covers many lines)."""
    if ref == "drawing" or ref.startswith("confirm:"):
        return True
    kind, _, key = ref.partition(":")
    if kind == "char":
        c = next((c for c in d.inspection.characteristics if c.id == key), None)
        return bool(c and (c.critical or getattr(c, "print_required", False)))
    if kind == "op":
        o = next((o for o in d.routing.operations if str(o.seq) == key), None)
        return bool(o and getattr(o, "print_required", False))
    return False


def draft_confirmations(d: Draft) -> list[str]:
    """Draft-level decisions the approver confirms once: routing first, then inspection.
    Refs are ``confirm:<index>`` into this list."""
    return list(getattr(d.routing, "confirmations", []) or []) + list(getattr(d.inspection, "confirmations", []) or [])


def confirmed_confirmations(d: Draft) -> dict[str, dict]:
    """Draft confirmations already confirmed before approval (by a person, or by a shop review
    rule), by their text: {text: {by, at, reason, rule?}}. Stored in the draft's edits."""
    return {e["text"]: e for e in d.edits if e.get("kind") == "confirmation" and e.get("text")}


#: routing questions no part field can answer (what the geometry shows, or the route itself):
#: a reviewer answers them with a reason, recorded in the edits and printed on the traveler
_REASONED = re.compile(r"^(geometry:|the part may not be one machined body|no work center for |z-tension:)", re.I)


def reasoned_question(q: str) -> bool:
    """True for a geometry or route question answered with a reason (not by a part field)."""
    return bool(_REASONED.match(q.strip()))


def open_confirmations(d: Draft) -> list[tuple[int, str]]:
    """(index, text) of the draft confirmations still to confirm; the index is the ``confirm:<i>`` ref."""
    done = confirmed_confirmations(d)
    return [(i, c) for i, c in enumerate(draft_confirmations(d)) if c not in done]


def lint_drawing(d: Draft) -> dict:
    """The checker gate on the drawing sheet: zero critical, zero major, at most two minor
    findings from mfgr.drawing_lint. ``ok`` is None when the sheet could not be checked."""
    p = Path(d.drawing.svg_path or "")
    if not d.drawing.svg_path or not p.is_file():
        return {"ok": None, "error": "no drawing sheet to check"}
    try:
        from mfgr.drawing_lint import lint, verdict

        ok, counts = verdict(lint(p, plan=d.inspection, drawing=d.drawing, geometry=d.geometry))
        return {"ok": ok, **counts}
    except Exception as e:  # noqa: BLE001 - an unchecked sheet is reported, never passed
        return {"ok": None, "error": f"{type(e).__name__}: {e}"}


_MAX_FILES_HASH_MEMO = 256
_FILES_HASH_TTL_S = 5.0
_CHUNK_BYTES = 65536
_LARGE_FILE_BYTES = 1024 * 1024
_files_hash_lock = threading.RLock()
_files_hash_memo: OrderedDict[tuple, tuple[float, str]] = OrderedDict()


def _sample_head_tail(fh, size: int) -> str:
    """Hash bounded head+tail chunks so large files get a content-bound cache key without full read."""
    sh = hashlib.sha256()
    fh.seek(0)
    sh.update(fh.read(_CHUNK_BYTES))
    if size > _CHUNK_BYTES:
        fh.seek(max(0, size - _CHUNK_BYTES))
        sh.update(fh.read(_CHUNK_BYTES))
    return sh.hexdigest()


def _single_file_digest(p: str | None) -> tuple[str, tuple]:
    """Compute a consistent SHA-256 digest and post-check stat signature for one file path."""
    if not p:
        return "", ("",)
    path = Path(p)
    resolved = str(path.resolve(strict=False))
    try:
        st_before = os.stat(path)
    except OSError:
        missing = "missing:" + hashlib.sha256(resolved.encode("utf-8")).hexdigest()
        return missing, (resolved, None)

    if st_before.st_size <= _LARGE_FILE_BYTES:
        try:
            with path.open("rb") as fh:
                digest = hashlib.file_digest(fh, "sha256").hexdigest()
            st_after = os.stat(path)
        except OSError:
            missing = "missing:" + hashlib.sha256(resolved.encode("utf-8")).hexdigest()
            return missing, (resolved, None)
        if (st_after.st_mtime_ns, st_after.st_ctime_ns, st_after.st_size, st_after.st_ino) != (
            st_before.st_mtime_ns, st_before.st_ctime_ns, st_before.st_size, st_before.st_ino
        ):
            raise OSError("file modified during hash")
        return digest, (resolved, st_after.st_dev, st_after.st_ino, st_after.st_mtime_ns, st_after.st_size)

    try:
        with path.open("rb") as fh:
            sample = _sample_head_tail(fh, st_before.st_size)
            memo_key = (
                resolved,
                st_before.st_dev,
                st_before.st_ino,
                st_before.st_mtime_ns,
                st_before.st_ctime_ns,
                st_before.st_size,
                sample,
            )
            now_mono = time.monotonic()
            cached = _files_hash_memo.get(memo_key)
            if cached is not None and (now_mono - cached[0]) <= _FILES_HASH_TTL_S:
                _files_hash_memo.move_to_end(memo_key)
                return cached[1], memo_key
            fh.seek(0)
            fh_hash = hashlib.sha256()
            while chunk := fh.read(_CHUNK_BYTES):
                fh_hash.update(chunk)
            digest = fh_hash.hexdigest()
        st_after = os.stat(path)
    except OSError:
        missing = "missing:" + hashlib.sha256(resolved.encode("utf-8")).hexdigest()
        return missing, (resolved, None)
    if (st_after.st_mtime_ns, st_after.st_ctime_ns, st_after.st_size, st_after.st_ino) != (
        st_before.st_mtime_ns, st_before.st_ctime_ns, st_before.st_size, st_before.st_ino
    ):
        raise OSError("file modified during hash")
    _files_hash_memo[memo_key] = (time.monotonic(), digest)
    _files_hash_memo.move_to_end(memo_key)
    while len(_files_hash_memo) > _MAX_FILES_HASH_MEMO:
        _files_hash_memo.popitem(last=False)
    return digest, memo_key


def drawing_files_hash(d: Draft) -> str:
    """Consistent SHA-256 digest of the drawing files on disk (svg, pdf, dxf, shop PDF)."""
    paths = [d.drawing.svg_path, d.drawing.pdf_path, d.drawing.dxf_path]
    if d.part.drawing_pdf:
        paths.append(d.part.drawing_pdf)
    with _files_hash_lock:
        return _drawing_files_hash(paths)


def _drawing_files_hash(paths: list) -> str:
    for _attempt in range(3):
        try:
            h = hashlib.sha256()
            for p in paths:
                h.update((Path(p).name if p else "").encode("utf-8"))
                digest, _ = _single_file_digest(p)
                h.update(digest.encode("utf-8"))
            return h.hexdigest()
        except OSError:
            continue
    h = hashlib.sha256()
    for p in paths:
        h.update((Path(p).name if p else "").encode("utf-8"))
        resolved = str(Path(p).resolve(strict=False)) if p else ""
        h.update(("missing:" + hashlib.sha256(resolved.encode("utf-8")).hexdigest()).encode("utf-8"))
    return h.hexdigest()


def has_own_drawing(d: Draft) -> bool:
    """The engineer attached the shop's own drawing PDF: it is released in place of the
    generated sheet, so the generated sheet's flags and gate no longer apply."""
    return bool(d.part.drawing_pdf) and Path(d.part.drawing_pdf).is_file()


#: a routing question that only an added operation (or a corrected finish) closes
_MANUAL_OP = re.compile(r"not a process this shop routes|add the operation manually|add it as an outside operation",
                        re.I)


def manual_op_question(q: str) -> str | None:
    """The process a question asks to be added to the routing by hand, or None."""
    if not _MANUAL_OP.search(q):
        return None
    m = _QUOTED.search(q)
    return m.group(1) if m else q


def has_operation_for(d: Draft, process: str) -> bool:
    """True when an operation in the routing names this process (its description or process id)."""
    want = process.lower().strip()
    words = [w for w in re.findall(r"[a-z0-9]+", want) if len(w) > 3]
    for o in d.routing.operations:
        text = f"{o.description} {o.process_id}".lower()
        if want in text or (words and words[0] in text):
            return True
    return False


def missing_operations(d: Draft) -> list[str]:
    """Processes open questions ask for that the routing still has no operation for."""
    out = []
    for q in d.routing.questions:
        p = manual_op_question(q)
        if p is not None and not has_operation_for(d, p):
            out.append(p)
    return out


#: release flag when the approver chose "release without drawing"
DRAWING_WITHHELD = "drawing: not released; the sheet has not passed the checker gate (STEP only)"

_QUOTED = re.compile(r"'([^']+)'")

_QUESTION_FIELD_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"build orientation|re-orient|\borientation\b"), "orientation"),
    (re.compile(r"load direction|main load.*model axis"), "load_direction"),
    (re.compile(r"design load|proof load"), "design_load_n"),
    (re.compile(r"\binfill\b"), "infill_pct"),
    (re.compile(r"layer height|layer_mm"), "layer_height_mm"),
    (re.compile(r"wall count|\bwalls\b|perimeter"), "wall_count"),
    (re.compile(r"cut[_\s]?dxf|cut profile"), "cut_dxf_path"),
    (re.compile(r"ply schedule|laminate schedule"), "ply_schedule"),
    (re.compile(r"cure cycle"), "cure_cycle"),
    (re.compile(r"unit cost|unit price"), "unit_cost"),
    (re.compile(r"\bcurrency\b"), "currency"),
    (re.compile(r"\bfacility\b"), "facility"),
    (re.compile(r"kit[_\s]?qty|kit size"), "kit_qty"),
    (re.compile(r"\bserializ"), "serialized"),
    (re.compile(r"\bdatums?\b"), "datums"),
    (re.compile(r"lot size|quantity|qty|batch"), "quantity"),
    (re.compile(r"finish|anodi|plating|coat|paint|heat treat|passivat"), "finish"),
    (re.compile(r"revision|\brev\b"), "revision"),
    (re.compile(r"description"), "description"),
    (re.compile(r"\bmaterial\b|alloy|gauge|laminate|resin|\bstock\b"), "material"),
)
_QC_MAT_SHOP_RE = re.compile(r"material .* not in the shop")
_QC_FINISH_NOT_ROUTED_RE = re.compile(r"finish .* not routed")


@lru_cache(maxsize=512)
def question_field(q: str) -> str | None:
    """Which part field answers a routing question, or None if no single part field matches.
    Never silently falls back to ``material``."""
    s = q.lower()
    for pat, field_name in _QUESTION_FIELD_RULES:
        if pat.search(s):
            return field_name
    return None


@lru_cache(maxsize=512)
def question_covers(q: str, reason: str) -> bool:
    """True when a flag reason is caused by the open question (answering it re-drafts that line).
    Mirrors questionCovers in web/src/decide.ts."""
    r = reason.lower()
    field_ = question_field(q)
    if field_ is None:
        return False
    if field_ == "quantity":
        return "lot quantity unknown" in r or "lot size" in r
    if field_ == "material":
        return "material unknown" in r or bool(_QC_MAT_SHOP_RE.search(r))
    if field_ == "finish":
        names = [m.lower() for m in _QUOTED.findall(q)]
        if names:
            return any(f"'{n}'" in r for n in names)
        return bool(_QC_FINISH_NOT_ROUTED_RE.search(r))
    if field_ == "orientation":
        return "build orientation" in r or "z-tension" in r or "across the layers" in r
    if field_ == "load_direction":
        return "load direction" in r or "z-tension" in r
    if field_ == "design_load_n":
        return "design load" in r or "proof load" in r or "coupon test" in r
    return False


def _flagged_lines(d: Draft) -> list[tuple[str, list[str]]]:
    """(ref, reasons) for every line that needs a decision: flagged ops and characteristics,
    lines with an open merge, and the drawing."""
    merged = {m["ref"] for m in pending_merges(d)}
    out = [(f"op:{o.seq}", list(o.confidence.reasons)) for o in d.routing.operations
           if not o.confidence.ready or f"op:{o.seq}" in merged]
    out += [(f"char:{c.id}", list(c.confidence.reasons)) for c in d.inspection.characteristics
            if not c.confidence.ready or f"char:{c.id}" in merged]
    if not d.drawing.confidence.ready and not has_own_drawing(d):
        out.append(("drawing", list(d.drawing.confidence.reasons)))
    return out


def open_decisions(d: Draft, gate: dict | None = None, status: str | None = None) -> dict:
    """Distinct decisions left on a draft: each open question (with the flagged lines answering it
    clears), each flagged line no question explains, and each draft confirmation. A line clears when
    every one of its reasons comes from that question. Given the drawing ``gate``
    (Service.drawing_gate), a drawing that fails it on an open draft is one more decision. Mirrors
    openDecisions in web/src/decide.ts plus the drawing term the web view adds."""
    lines = _flagged_lines(d)
    questions, absorbed = [], set()
    answered = answered_questions(d)
    for i, q in enumerate(d.routing.questions):
        if q in answered:
            continue
        clears = [ref for ref, rs in lines if rs and all(question_covers(q, r) for r in rs)]
        touches = [ref for ref, rs in lines if ref not in clears and any(question_covers(q, r) for r in rs)]
        questions.append({"index": i, "text": q, "field": question_field(q), "clears": clears, "touches": touches})
        absorbed.update(clears)
    rest = [ref for ref, _ in lines if ref not in absorbed]
    confirmations = len(open_confirmations(d))
    # the drawing is one decision while the draft is open and its checks fail or the checker gate is
    # unmet (``gate`` as Service.drawing_gate reports it); the web counts it the same way
    drawing = 0
    open_review = (status or d.status.value) in ("drafted", "in_review")
    if (gate is not None and open_review and not gate.get("attached")
            and (gate.get("checks_failed") or (gate.get("checker") or {}).get("ok") is not True)):
        drawing = 1
        # a drawing that is also flagged as a line is still one decision, not two
        rest = [ref for ref in rest if ref != "drawing"]
    return {"questions": questions, "lines": rest, "confirmations": confirmations, "drawing": drawing,
            "flagged": len(lines), "count": len(questions) + len(rest) + confirmations + drawing}


def pending_merges(d: Draft) -> list[dict]:
    return [e for e in d.edits if e.get("kind") == "merge" and not e.get("resolved")]


@dataclass
class Service:
    store: Store
    data_dir: Path
    stages: pipeline.Stages = field(default_factory=lambda: pipeline.DEFAULT_STAGES)
    carbon: CarbonConfig = field(default_factory=CarbonConfig.from_env)
    backend_factory: Callable[[CarbonConfig], CarbonBackend] = make_backend
    #: release(draft, backend) -> ReleaseResult; None = mfgr.carbon's release, else the local sequence
    release_impl: Callable[..., ReleaseResult] | None = None
    #: separation of duties: refuse approval by anyone who authored the revision (G047)
    independent_approval: bool = field(default_factory=independent_approval_from_env)
    #: drawing(draft) -> {"ok": bool | None, "critical", "major", "minor"}: the checker gate
    drawing_checker: Callable[[Draft], dict] = lint_drawing
    _lock: threading.RLock = field(default_factory=threading.RLock)
    _gate_cache: OrderedDict[Any, dict] = field(default_factory=OrderedDict)
    #: called with a draft id after the pipeline (re-)drafts it: the shop's review rules
    #: (mfgr.api.decisions) apply here, so a new or re-drafted draft gets them too
    after_draft: list = field(default_factory=list)
    #: run drafting in the supervised worker pool (mfgr.jobs): None = when the stages are the
    #: default ones and MFGR_WORKERS > 0. Starts with ``startup()``; without it work runs inline.
    use_pool: bool | None = None
    #: the pool's settings (mfgr.jobs.pool.PoolConfig; None = from the environment)
    pool_config: Any = None
    #: the module whose handlers the workers run (tests point it at fakes)
    job_tasks: str = "mfgr.jobs.tasks"
    #: the job runner, once started (mfgr.api.runner.JobRunner)
    runner: Any = field(default=None, init=False, repr=False)

    def _after_draft(self, draft_id: str) -> None:
        for fn in self.after_draft:
            try:
                fn(draft_id)
            except Exception as exc:  # noqa: BLE001 - a rule failing never fails the draft, but is seen
                name = getattr(fn, "__qualname__", None) or getattr(fn, "__name__", None) or repr(fn)
                log.warning("draft %s: after-draft step %s failed: %s: %s", draft_id, name, type(exc).__name__, exc)
                try:
                    self.store.audit(draft_id, "system", "review_rules_failed",
                                     reason=f"{name} failed ({type(exc).__name__}: {exc}); the shop's review "
                                            "rules may not be applied to this draft")
                except Exception as exc2:  # noqa: BLE001 - the audit store itself failing
                    log.warning("draft %s: could not record the failure: %s", draft_id, exc2)

    def __post_init__(self):
        self.data_dir = Path(self.data_dir)
        (self.data_dir / "drafts").mkdir(parents=True, exist_ok=True)
        (self.data_dir / "uploads").mkdir(parents=True, exist_ok=True)
        # the shop file (Shop page) and the time history, next to the drafts: drafting,
        # exports and the Carbon release all read these (mfgr.shopconf)
        from mfgr.shopconf.store import shop_file

        self.shop_file = shop_file((os.environ.get("MFGR_SHOP_CONFIG") or "").strip() or self.data_dir / "shop.json")
        self.history_path = Path((os.environ.get("MFGR_HISTORY_FILE") or "").strip() or self.data_dir / "history.jsonl")
        if self.stages.shop is pipeline.load_shop:
            self.stages = self.stages.with_(shop=self.shop_file.load)
        if self.stages.history is pipeline.load_history:
            self.stages = self.stages.with_(history=self._history)
        # the precomputed list rows (mfgr.api.index), refreshed on every draft write
        from mfgr.api.index import DraftIndex

        self.index = DraftIndex(self.store, self.index_counts, self._manifest)
        self.store.listeners.append(self.index.refresh)

    def _manifest(self, draft_id: str) -> dict | None:
        fresh = self.runner.fresh_manifest(draft_id) if self.runner is not None else None
        return fresh if fresh is not None else self.index.manifest(draft_id)

    def _pool_wanted(self) -> bool:
        if self.use_pool is not None:
            return self.use_pool
        d = pipeline.DEFAULT_STAGES
        default = all(getattr(self.stages, k) is getattr(d, k)
                      for k in ("analyze", "draft_routing", "draft_plan", "draft_drawing"))
        try:
            n = int(os.environ.get("MFGR_WORKERS", "2") or 0)
        except ValueError:
            n = 2
        return default and n > 0

    # ---------- review state (the API's views and the index rows) ----------

    def review_state(self, d: Draft, wait: bool | None = True) -> dict:
        """Status as it truly stands (an approval whose signature no longer matches the draft or its
        drawing files is void: back to in review), the drawing gate, and the open decisions, with
        the drawing counted as one while its checks fail or the checker gate is unmet. ``wait=False``
        never runs the checker on this thread (a pending verdict is reported and the check
        scheduled); ``wait=None`` only reads a verdict already in."""
        st = self.approval_state(d)
        stale = d.status.value == "approved" and st is not None and not st["valid"]
        status = "in_review" if stale else d.status.value
        gate = self.drawing_gate(d, wait=wait)
        dec = open_decisions(d, gate, status)
        return {"status": status, "stale": stale, "gate": gate, "decisions": dec,
                "without_drawing": bool(st and st["valid"] and st.get("without_drawing"))}

    def index_counts(self, d: Draft) -> dict:
        """The work left on a draft, for its index row (never waits for the checker)."""
        rs = self.review_state(d, wait=None)
        dec = rs["decisions"]
        pending = bool((rs["gate"].get("checker") or {}).get("pending"))
        if pending and self.runner is not None:  # checked in the background, at bulk priority
            self.runner.enqueue_derive(d.id, priority=0)
        crit, maj, failed = drawing_checker_counts(rs["gate"])
        return {"status": rs["status"], "decision_count": dec["count"], "flag_count": dec["flagged"],
                "question_count": len(open_questions(d)),
                "drawing_checks_critical": crit, "drawing_checks_major": maj,
                "drawing_checks_failed": failed, "gate_pending": pending}

    def draft_drawing_counts(self, d: Draft, wait: bool | None = None) -> dict[str, Any]:
        """Per-draft drawing checker counts consistent across list, detail, and summary views."""
        gate = self.drawing_gate(d, wait=wait)
        crit, maj, failed = drawing_checker_counts(gate)
        return {
            "drawing_checks_critical": crit,
            "drawing_checks_major": maj,
            "drawing_checks_failed": failed,
            "gate_pending": bool((gate.get("checker") or {}).get("pending")),
        }

    def _history(self) -> list[dict] | None:
        from mfgr.shopio.history_csv import load_history

        return load_history(self.history_path, include_edits=os.environ.get("MFGR_HISTORY_EDITS") == "1") or None

    @contextlib.contextmanager
    def _acting(self, actor):
        """Stamp every audit row written inside with how ``actor`` was identified."""
        stamp = actor.stamp() if isinstance(actor, Identity) else None
        token = ACTING_AUTH.set(stamp)
        try:
            yield _name(actor)
        finally:
            ACTING_AUTH.reset(token)

    # ---------- paths ----------

    def draft_dir(self, draft_id: str) -> Path:
        if not draft_id or any(c in draft_id for c in "/\\.") :
            raise NotFound(draft_id)
        return self.data_dir / "drafts" / draft_id

    def upload_path(self, sub_id: str, filename: str) -> Path:
        if not sub_id or any(c in sub_id for c in "/\\."):
            raise Invalid(f"invalid submission id: {sub_id!r}")
        safe = "".join(c for c in Path(filename).name if c.isalnum() or c in "-_.") or "part.step"
        root = (self.data_dir / "uploads").resolve()
        d = (root / sub_id).resolve()
        if not d.is_relative_to(root):
            raise Invalid(f"invalid submission id: {sub_id!r}")
        d.mkdir(parents=True, exist_ok=True)
        return d / safe

    def startup(self) -> None:
        pooled = self._pool_wanted()
        self.store.fail_stale(submissions=not pooled)
        with self._lock, self.store.tx():
            for row in self.store._q("SELECT id FROM drafts WHERE status=?", (DraftStatus.releasing.value,)):
                d = self.store.get_draft(row["id"])
                failed = d.model_copy(update={"status": DraftStatus.failed})
                self.store.save_draft(failed)
                self.store.audit(d.id, "system", "release_failed", "status", "releasing", "failed")
        if pooled and self.runner is None:
            from mfgr.api.runner import JobRunner
            from mfgr.jobs.pool import PoolConfig

            self.runner = JobRunner(self, self.pool_config or PoolConfig(), tasks=self.job_tasks)
            self.runner.start()
        runner = self.runner
        self.index.start_backfill(after=(lambda: runner.derive_missing()) if runner is not None else None)

    def shutdown(self) -> None:
        if self.runner is not None:
            self.runner.stop()
            self.runner = None

    # ---------- drafting ----------

    def run_submission(self, sub_id: str, part: PartInput, actor) -> None:
        """Background task: run the pipeline for an uploaded STEP file."""
        self.store.set_submission(sub_id, "running")
        try:
            draft = pipeline.run(part, self.draft_dir(sub_id), self.stages, draft_id=sub_id)
        except Exception as e:  # noqa: BLE001 - logged with traceback and surfaced cleanly
            log.exception("drafting failed for submission %s", sub_id)
            tb_lines = "".join(
                traceback.format_exception(type(e), e, e.__traceback__, limit=-4)
            ).strip().splitlines()
            tail = " | ".join(line.strip() for line in tb_lines[-3:]) if tb_lines else ""
            msg = f"{type(e).__name__}: {e}" + (f" ({tail})" if tail else "")
            self.store.set_submission(sub_id, "failed", msg[:1000])
            return
        with self._acting(actor) as who, self.store.tx():
            self.store.insert_draft(draft)
            self.store.audit(draft.id, who, "drafted", None, None,
                             {"part": sanitize_payload(part.model_dump(mode="json")), "flags": len(flags(draft))})
            self.store.set_submission(sub_id, "done")
        self._after_draft(draft.id)

    # ---------- edits ----------

    def _editable(self, draft_id: str, actor: str) -> Draft:
        """The draft to apply a change to: itself, or a new revision if it is frozen."""
        d = self.store.get_draft(draft_id)
        meta = self.store.draft_meta(draft_id)
        if meta["superseded_by"]:
            raise Conflict(f"draft {draft_id} was superseded by {meta['superseded_by'][-1]}; edit that one")
        if d.status == DraftStatus.releasing:
            raise Conflict("draft is being released; wait for the release job to finish")
        if d.status == DraftStatus.withdrawn:
            raise Conflict(f"draft {draft_id} was withdrawn; upload the part again to draft it anew")
        if d.status == DraftStatus.released:
            return self.store.new_revision(d, actor)
        if d.status == DraftStatus.approved or (d.status == DraftStatus.failed and d.approved_by):
            self.store.audit(d.id, actor, "approval_revoked", "approved_by", d.approved_by, None,
                             reason="draft changed since it was approved")
            self.store.clear_approval(d.id, actor=actor, reason="draft changed since it was approved")
            d = d.model_copy(update={"approved_by": None, "approved_at": None, "approval_sha256": None})
        return d.model_copy(update={"status": DraftStatus.in_review})

    def withdraw(self, draft_id: str, actor, reason: str | None) -> Draft:
        """Take an unreleased draft out of review (a duplicate upload, a part no longer wanted).
        Audited with its reason; an approval it had is revoked. A released (or releasing) draft is
        never withdrawn: what reached the ERP stays on record, and a change is a new revision."""
        why = clean_reason(reason)
        if not why or len(why) < 10:
            raise Invalid("withdrawing a draft needs a reason (at least 10 characters)")
        with self._acting(actor) as who, self._lock, self.store.tx():
            d = self.store.get_draft(draft_id)
            if d.status in (DraftStatus.released, DraftStatus.releasing) or self.store.last_release(draft_id):
                raise Conflict("a released draft is never withdrawn; change it in a new revision")
            if d.status == DraftStatus.withdrawn:
                return d
            if d.approved_by:
                self.store.audit(d.id, who, "approval_revoked", "approved_by", d.approved_by, None,
                                 reason="draft withdrawn")
                self.store.clear_approval(d.id, actor=who, reason="draft withdrawn")
                d = d.model_copy(update={"approved_by": None, "approved_at": None, "approval_sha256": None})
            old = d.status.value
            d = d.model_copy(update={"status": DraftStatus.withdrawn})
            self.store.audit(d.id, who, "withdraw", "status", old, DraftStatus.withdrawn.value, reason=why)
            self.store.save_draft(d)
            return d

    def _copy_files(self, src_id: str, dst_id: str) -> None:
        src, dst = self.draft_dir(src_id), self.draft_dir(dst_id)
        if src.exists() and not dst.exists():
            shutil.copytree(src, dst)

    def _confirm(self, conf: Confidence) -> Confidence:
        return conf.model_copy(update={"ready": True, "reasons": [ENGINEER_CONFIRMED]})

    def _apply_fields(self, obj, changes: dict, allowed: set[str]) -> dict:
        bad = set(changes) - allowed
        if bad:
            raise Invalid(f"fields not editable: {sorted(bad)}; editable: {sorted(allowed)}")
        for k in NON_NEGATIVE & set(changes):
            v = changes[k]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
                raise Invalid(f"{k} must be a non-negative number")
        diffs = {}
        for k, v in changes.items():
            old = getattr(obj, k)
            old_j = old.model_dump(mode="json") if hasattr(old, "model_dump") else old
            if old_j != v:
                diffs[k] = (old_j, v)
        return diffs

    def _resolve_merges(self, d: Draft, ref: str, fields: set[str] | None, who: str, at: str,
                        values: dict) -> tuple[Draft, list[dict]]:
        """Resolve the line's pending merges for ``fields`` (None = all) with the value now on
        the line. Returns the draft and the merges resolved."""
        done, edits = [], []
        for e in d.edits:
            if (e.get("kind") == "merge" and not e.get("resolved") and e["ref"] == ref
                    and (fields is None or e["field"] in fields)):
                v = values.get(e["field"])
                choice = ("engineer" if v == e["engineer"] else "redraft" if v == e["redrafted"]
                          else "other")
                e = {**e, "resolved": {"at": at, "by": who, "value": v, "choice": choice}}
                done.append(e)
            edits.append(e)
        return d.model_copy(update={"edits": edits}), done

    def _edit_line(self, d: Draft, orig_id: str, who: str, ref: str, path: str, line, changes: dict,
                   allowed: set[str], reason: str | None):
        diffs = self._apply_fields(line, changes, allowed)
        has_merge = any(e["ref"] == ref for e in pending_merges(d))
        if not diffs and not has_merge and clean_reason(reason) is None:
            raise Invalid("confirming a line unchanged needs a reason (at least "
                          f"{MIN_REASON} characters): say what you checked")
        try:
            new_line = line.model_validate({**line.model_dump(mode="json"),
                                            **{k: v for k, (_, v) in diffs.items()}})
        except Exception as e:  # pydantic validation
            raise Invalid(str(e)) from e
        at = now()
        values = new_line.model_dump(mode="json")
        # a merge is resolved by the fields sent (keep one value); a bare confirm keeps yours
        d, resolved = self._resolve_merges(d, ref, set(changes) if changes else None, who, at, values)
        still_open = any(e["ref"] == ref for e in pending_merges(d))
        conf = line.confidence
        if still_open:
            new_conf = conf.model_copy(update={"ready": False, "reasons": [MERGE_REASON]})
        else:
            new_conf = self._confirm(conf)
        new_line = new_line.model_copy(update={"confidence": new_conf})
        for m in resolved:
            self.store.audit(d.id, who, "merge_resolved", f"{path}.{m['field']}",
                             {"before": m["before"], "engineer": m["engineer"], "redrafted": m["redrafted"]},
                             m["resolved"]["value"], at=at, reason=clean_reason(reason) or
                             f"kept the {'re-drafted' if m['resolved']['choice'] == 'redraft' else 'reviewed'} value")
        return d, new_line, diffs, at

    def edit_operation(self, draft_id: str, seq: int, changes: dict, actor, reason: str | None = None) -> Draft:
        with self._acting(actor) as who, self._lock, self.store.tx():
            d = self._editable(draft_id, who)
            ops = list(d.routing.operations)
            idx = next((i for i, o in enumerate(ops) if o.seq == seq), None)
            if idx is None:
                raise NotFound(f"operation {seq}")
            op = ops[idx]
            if "work_center_id" in changes and "process_id" not in changes:
                wc = self._work_center(changes["work_center_id"])
                if wc is not None:
                    changes = {**changes, "process_id": wc.process_id}
            path = f"routing.operations[{seq}]"
            d, new_op, diffs, at = self._edit_line(d, draft_id, who, f"op:{seq}", path, op, changes,
                                                   OP_FIELDS, reason)
            ops[idx] = new_op
            d = d.model_copy(update={"routing": d.routing.model_copy(update={"operations": ops})})
            return self._record_edit(d, draft_id, who, path, diffs, op.confidence, new_op.confidence,
                                     reason, at)

    def edit_characteristic(self, draft_id: str, char_id: str, changes: dict, actor,
                            reason: str | None = None) -> Draft:
        with self._acting(actor) as who, self._lock, self.store.tx():
            d = self._editable(draft_id, who)
            chars = list(d.inspection.characteristics)
            idx = next((i for i, c in enumerate(chars) if c.id == char_id), None)
            if idx is None:
                raise NotFound(f"characteristic {char_id}")
            ch = chars[idx]
            path = f"inspection.characteristics[{char_id}]"
            d, new_ch, diffs, at = self._edit_line(d, draft_id, who, f"char:{char_id}", path, ch, changes,
                                                   CHAR_FIELDS, reason)
            chars[idx] = new_ch
            d = d.model_copy(update={"inspection": d.inspection.model_copy(update={"characteristics": chars})})
            d = self._record_edit(d, draft_id, who, path, diffs, ch.confidence, new_ch.confidence, reason, at)
            if diffs:
                d = self._redraw(d, who)
            return d

    def _record_edit(self, d: Draft, orig_id: str, actor: str, path: str, diffs: dict,
                     old_conf: Confidence, new_conf: Confidence, reason: str | None = None,
                     at: str | None = None) -> Draft:
        if d.id != orig_id:
            self._copy_files(orig_id, d.id)
        at = at or now()
        why = clean_reason(reason)
        edits = list(d.edits)
        for k, (old, new) in diffs.items():
            self.store.audit(d.id, actor, "edit", f"{path}.{k}", old, new, at=at, reason=why)
            edits.append({"at": at, "by": actor, "field": f"{path}.{k}", "old": old, "new": new,
                          **({"reason": why} if why else {})})
        if old_conf != new_conf:
            self.store.audit(d.id, actor, "confirm", f"{path}.confidence",
                             old_conf.model_dump(mode="json"), new_conf.model_dump(mode="json"), at=at,
                             reason=why or ("edited" if diffs else None))
        d = d.model_copy(update={"edits": edits})
        self.store.save_draft(d)
        return d

    def _redraw(self, d: Draft, actor: str) -> Draft:
        try:
            if self.runner is not None:  # in a worker process: a crash fails this edit, not the server
                drawing = self.runner.redraw(d)
            else:
                drawing = pipeline.redraw(d, self.draft_dir(d.id), self.stages)
        except Exception as e:  # noqa: BLE001 - keep the old drawing, flag it
            conf = d.drawing.confidence.model_copy(update={
                "ready": False, "reasons": [f"drawing not regenerated after inspection edit: {e}"]})
            drawing = d.drawing.model_copy(update={"confidence": conf})
        self.store.audit(d.id, actor, "redraw", "drawing", None, drawing.confidence.model_dump(mode="json"))
        d = d.model_copy(update={"drawing": drawing})
        self.store.save_draft(d)
        return d

    def _work_center(self, wc_id: str):
        try:
            shop = self.stages.shop()
        except Exception:  # noqa: BLE001 - shop lookup is a convenience only
            return None
        return next((w for w in shop.work_centers if w.id == wc_id), None)

    # ---------- answers ----------

    def _merge_print_spec_answers(self, current: PrintSpec | None, raw_updates: dict[str, Any]) -> PrintSpec:
        """Validate and merge flat or nested print_spec answer fields into a PrintSpec."""
        data = current.model_dump(mode="python") if current is not None else {}
        data.pop("sources", None)
        for k, v in raw_updates.items():
            if v is None or v == "":
                data[k] = None
                continue
            if k == "orientation":
                s = str(v).strip().lower()
                if s in ("x", "y", "z"):
                    s = "+" + s
                if s not in ("+x", "-x", "+y", "-y", "+z", "-z"):
                    raise Invalid("orientation must be one of +x, -x, +y, -y, +z, -z")
                data[k] = s
            elif k == "load_direction":
                if isinstance(v, (list, tuple)):
                    try:
                        vec = tuple(float(c) for c in v)
                    except (TypeError, ValueError) as exc:
                        raise Invalid("load_direction vector must contain 3 numbers") from exc
                    if len(vec) != 3 or all(abs(c) < 1e-12 for c in vec):
                        raise Invalid("load_direction vector must be a non-zero 3-vector")
                    data[k] = vec
                else:
                    s = str(v).strip().lower()
                    if s.lstrip("+-") not in ("x", "y", "z"):
                        raise Invalid("load_direction must be a model axis (x, y, z, +/-x, +/-y, +/-z) or [x, y, z]")
                    data[k] = s
            elif k in ("load_n", "layer_mm", "nozzle_mm"):
                if isinstance(v, bool):
                    raise Invalid(f"{k} must be a positive number")
                try:
                    num = float(v)
                except (TypeError, ValueError) as exc:
                    raise Invalid(f"{k} must be a positive number") from exc
                if num <= 0:
                    raise Invalid(f"{k} must be positive")
                data[k] = num
            elif k == "infill_pct":
                if isinstance(v, bool):
                    raise Invalid("infill_pct must be a number between 0 and 100")
                try:
                    num = float(v)
                except (TypeError, ValueError) as exc:
                    raise Invalid("infill_pct must be a number between 0 and 100") from exc
                if not 0.0 <= num <= 100.0:
                    raise Invalid("infill_pct must be between 0 and 100")
                data[k] = num
            elif k in ("walls", "top_layers", "bottom_layers"):
                if isinstance(v, bool):
                    raise Invalid(f"{k} must be a positive integer")
                try:
                    iv = int(v)
                except (TypeError, ValueError) as exc:
                    raise Invalid(f"{k} must be a positive integer") from exc
                if iv < 1 or (isinstance(v, float) and iv != v):
                    raise Invalid(f"{k} must be a positive integer")
                data[k] = iv
            elif k == "structural":
                if isinstance(v, bool):
                    data[k] = v
                elif isinstance(v, str) and v.strip().lower() in ("true", "1", "yes", "on"):
                    data[k] = True
                elif isinstance(v, str) and v.strip().lower() in ("false", "0", "no", "off"):
                    data[k] = False
                else:
                    raise Invalid("structural must be true or false")
            else:
                data[k] = v
        try:
            spec = PrintSpec.model_validate(data)
        except Exception as exc:  # pydantic validation
            raise Invalid(f"print_spec: {exc}") from exc
        return spec.model_copy(update={"sources": {}})

    def answer(self, draft_id: str, answers: dict, actor) -> Draft:
        bad = set(answers) - ANSWER_FIELDS
        if bad:
            raise Invalid(f"unknown answers {sorted(bad)}; answerable: {sorted(ANSWER_FIELDS)}")
        if "quantity" in answers:
            q = answers["quantity"]
            if not isinstance(q, int) or isinstance(q, bool) or q < 1:
                raise Invalid("quantity must be a positive integer")
        if "unit_cost" in answers and answers["unit_cost"] is not None:
            uc = answers["unit_cost"]
            if isinstance(uc, bool):
                raise Invalid("unit_cost must be a non-negative number")
            try:
                uc_f = float(uc)
            except (TypeError, ValueError) as exc:
                raise Invalid("unit_cost must be a non-negative number") from exc
            if uc_f < 0:
                raise Invalid("unit_cost must be non-negative")
            answers = {**answers, "unit_cost": uc_f}
        if "kit_qty" in answers and answers["kit_qty"] is not None:
            kq = answers["kit_qty"]
            if not isinstance(kq, int) or isinstance(kq, bool) or kq < 1:
                raise Invalid("kit_qty must be a positive integer")
        if "serialized" in answers and answers["serialized"] is not None:
            sv = answers["serialized"]
            if isinstance(sv, bool):
                pass
            elif isinstance(sv, str) and sv.strip().lower() in ("true", "1", "yes", "on"):
                answers = {**answers, "serialized": True}
            elif isinstance(sv, str) and sv.strip().lower() in ("false", "0", "no", "off"):
                answers = {**answers, "serialized": False}
            else:
                raise Invalid("serialized must be true or false")
        if "cut_dxf_path" in answers and answers["cut_dxf_path"]:
            raw_cut = str(answers["cut_dxf_path"]).strip()
            if "://" in raw_cut or ".." in Path(raw_cut).parts:
                raise Invalid("cut_dxf_path must not contain URL schemes or parent directory traversal")
            data_root = self.data_dir.resolve()
            raw_p = Path(raw_cut)
            if _WIN_ABS_RE.match(raw_cut) or _UNIX_HOST_ABS_RE.match(raw_cut) or raw_p.is_absolute():
                if raw_p.is_symlink() or not raw_p.resolve(strict=False).is_relative_to(data_root):
                    raise Invalid("cut_dxf_path must reside inside the data directory")
            else:
                joined = self.data_dir / raw_p
                if joined.is_symlink() or not joined.resolve(strict=False).is_relative_to(data_root):
                    raise Invalid("cut_dxf_path must not escape the data directory via symlink")
            answers = {**answers, "cut_dxf_path": sanitize_path_value(raw_cut)}

        # Separate print_spec subfields (both flat/dotted aliases and nested dict)
        ps_updates: dict[str, Any] = {}
        direct_answers: dict[str, Any] = {}
        for k, v in answers.items():
            if k == "print_spec":
                if not isinstance(v, dict):
                    raise Invalid("print_spec must be an object of print settings")
                for pk, pv in v.items():
                    canon = PRINT_SPEC_ALIASES.get(pk) or (pk if pk in PrintSpec.model_fields and pk != "sources" else None)
                    if canon is None:
                        raise Invalid(f"unknown print_spec field {pk!r}")
                    ps_updates[canon] = pv
            elif k in PRINT_SPEC_ALIASES:
                ps_updates[PRINT_SPEC_ALIASES[k]] = v
            else:
                direct_answers[k] = v

        with self._acting(actor) as who, self._lock, self.store.tx():
            d = self._editable(draft_id, who)
            if d.id != draft_id:
                self._copy_files(draft_id, d.id)
            if "datums" in direct_answers:
                direct_answers = {**{k: v for k, v in direct_answers.items() if k != "datums"},
                                  "notes": datum_notes(d, direct_answers["datums"])}
            if ps_updates:
                direct_answers["print_spec"] = self._merge_print_spec_answers(d.part.print_spec, ps_updates)
            part_model_fields = set(PartInput.model_fields)
            model_updates: dict[str, Any] = {}
            extra_updates: dict[str, Any] = {}
            for k, v in direct_answers.items():
                if k in part_model_fields:
                    model_updates[k] = v
                else:
                    extra_updates[k] = v
            # If cut_dxf_path is provided before model.py adds it, keep dxf_file in sync when unset
            if "cut_dxf_path" in extra_updates and extra_updates["cut_dxf_path"] and not d.part.dxf_file:
                model_updates.setdefault("dxf_file", extra_updates["cut_dxf_path"])

            changed = {k: (getattr(d.part, k), v) for k, v in model_updates.items() if getattr(d.part, k) != v}
            part = d.part.model_copy(update={k: v for k, (_, v) in changed.items()})
            at = now()
            edits = list(d.edits)
            for k, (old, new) in changed.items():
                old_j = old.model_dump(mode="json") if hasattr(old, "model_dump") else old
                new_j = new.model_dump(mode="json") if hasattr(new, "model_dump") else new
                self.store.audit(d.id, who, "answer", f"part.{k}", old_j, new_j, at=at)
                edits.append({"at": at, "by": who, "field": f"part.{k}", "old": old_j, "new": new_j})
            for k, v in extra_updates.items():
                self.store.audit(d.id, who, "answer", f"part.{k}", None, v, at=at)
                edits.append({"kind": "part_field", "at": at, "by": who, "field": f"part.{k}", "old": None, "new": v})
            d = d.model_copy(update={"part": part, "edits": edits})
            if changed:
                before = len(flags(d))
                prev = self._pipeline_values(d)
                new = self.redraft_draft(d)
                new = new.model_copy(update={"status": DraftStatus.in_review})
                new, carried, merges = carry_review(d, new, prev, who, at)
                if carried["char"]:
                    new = self._redraw(new, who)
                asked = [q for q in d.routing.questions if manual_op_question(q)]
                d = new
                # a question asking for an operation closes only on what the re-draft shows
                for q in asked:
                    if q in d.routing.questions:
                        continue
                    p = manual_op_question(q)
                    how = ("the routing has an operation for it" if has_operation_for(d, p)
                           else "the finish no longer asks for it; no operation was added")
                    self.store.audit(d.id, who, "question_closed", "routing.questions", q, None, at=at, reason=how)
                self.store.audit(d.id, who, "redraft", "routing,inspection,drawing",
                                 {"flags": before}, {"flags": len(flags(d)), "questions": d.routing.questions,
                                                     "kept_lines": sorted(carried["op"] + carried["char"]),
                                                     "confirmation_dropped": carried["unconfirmed"],
                                                     "merges": len(merges)}, at=at)
                for m in merges:
                    self.store.audit(d.id, who, "merge_needed", f"{m['path']}.{m['field']}",
                                     {"before": m["before"], "redrafted": m["redrafted"]}, m["engineer"], at=at,
                                     reason="re-draft after answering a question changed a reviewed value")
            self.store.save_draft(d)
        if changed or d.id != draft_id:
            if d.id != draft_id and getattr(self, "index", None) is not None:
                self.index.refresh_id(draft_id)
            self._after_draft(d.id)
            d = self.store.get_draft(d.id)
        return d

    def redraft_draft(self, d: Draft) -> Draft:
        """Routing, inspection and drawing again for ``d`` (in a worker when the pool runs)."""
        try:
            if self.runner is not None:
                return self.runner.redraft(d)
            return pipeline.redraft(d, self.draft_dir(d.id), self.stages)
        except pipeline.PipelineError as e:
            raise Conflict(f"re-draft failed: {e}") from e
        except Exception as e:
            from mfgr.jobs.pool import TaskFailed

            if isinstance(e, TaskFailed):
                raise Conflict(f"re-draft failed: {e}") from e
            raise

    def attach_drawing(self, draft_id: str, data: bytes, filename: str, actor) -> Draft:
        """The shop's own drawing PDF, released in place of the generated sheet. Empty ``data``
        removes it. An approved draft loses its approval (the released drawing changed)."""
        if data and not data.startswith(b"%PDF-"):
            raise Invalid("attach a PDF file")
        with self._acting(actor) as who, self._lock, self.store.tx():
            d = self._editable(draft_id, who)
            if d.id != draft_id:
                self._copy_files(draft_id, d.id)
            old = d.part.drawing_pdf
            path = None
            if data:
                dest = self.draft_dir(d.id) / "shop_drawing.pdf"
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
                path = str(dest.resolve())
            at = now()
            name = Path(filename).name if data else None
            self.store.audit(d.id, who, "drawing_attached" if data else "drawing_detached", "part.drawing_pdf",
                             Path(old).name if old else None, name, at=at,
                             reason=(f"the shop's own drawing {name} is released in place of the generated sheet"
                                     if data else "the generated drawing is used again"))
            edits = [*d.edits, {"at": at, "by": who, "field": "part.drawing_pdf",
                                "old": Path(old).name if old else None, "new": name}]
            d = d.model_copy(update={"part": d.part.model_copy(update={"drawing_pdf": path}), "edits": edits})
            self.store.save_draft(d)
            return d

    def _pipeline_values(self, d: Draft) -> dict:
        """What the pipeline last produced for this draft (before any engineer edit), keyed
        by line ref; read from the stage files. Missing files give an empty map."""
        out: dict[str, dict] = {}
        for stage, rows, key in (("routing", "operations", lambda o: f"op:{o['seq']}"),
                                 ("inspection", "characteristics", lambda c: f"char:{c['id']}")):
            try:
                for r in pipeline.load_stage(self.draft_dir(d.id), stage).get(rows, []):
                    out[key(r)] = r
            except FileNotFoundError:
                continue  # not drafted yet: nothing to compare against
            except (OSError, ValueError, KeyError) as exc:
                log.warning("draft %s: %s stage file unreadable (%s: %s); pipeline values for it not shown",
                            d.id, stage, type(exc).__name__, exc)
        return out

    # ---------- approval ----------

    def drawing_gate(self, d: Draft, wait: bool | None = True) -> dict:
        """What stands between this drawing and approval: its own checks (must all pass), then the
        checker gate (or an explicit release without the drawing). A bought item needs no drawing:
        its gate is open (``not_required``)."""
        if not d.drawing.required:
            return {"checks_failed": [], "checker": {"ok": True, "critical": 0, "major": 0, "minor": 0,
                                                     "note": "no drawing needed (bought item)"},
                    "attached": None, "not_required": True}
        failed = sorted(k for k, v in (d.drawing.checks or {}).items() if not v)
        svg = Path(d.drawing.svg_path or "")
        try:
            stamp = svg.stat().st_mtime_ns if d.drawing.svg_path else 0
        except OSError:
            stamp = 0
        if self.drawing_checker is lint_drawing:
            checker = self._lint_verdict(d, wait)
        else:
            key = (d.id, str(svg), stamp, content_hash(d))
            with self._lock:
                checker = self._gate_cache.get(key)
                if checker is not None:
                    self._gate_cache.move_to_end(key)
            if checker is None:
                computed = self.drawing_checker(d)
                with self._lock:
                    checker = self._gate_cache.get(key)
                    if checker is not None:
                        self._gate_cache.move_to_end(key)
                    else:
                        if len(self._gate_cache) >= 256:
                            self._gate_cache.popitem(last=False)
                        checker = self._gate_cache[key] = computed
        attached = Path(d.part.drawing_pdf).name if has_own_drawing(d) else None
        return {"checks_failed": failed, "checker": checker, "attached": attached}

    def _lint_verdict(self, d: Draft, wait: bool | None) -> dict:
        """The checker gate's verdict on the sheet, kept in the store by what it depends on (the
        sheet's bytes, plan, drawing record and geometry). With the job runner the checker runs
        in a worker: ``wait`` waits for it, else the verdict is reported pending and the index
        row is refreshed when it is in."""
        from mfgr.api.runner import gate_key

        key = gate_key(d)
        got = self.index.gate_get(key)
        if got is not None:
            return got
        if self.runner is not None:
            if not wait:
                if wait is False:
                    self.runner.gate_later(d, key)
                return {"ok": None, "pending": True, "note": "the sheet is being checked"}
            try:
                res = self.runner.gate_now(d)
            except Exception as e:  # noqa: BLE001 - an unchecked sheet is reported, never passed
                return {"ok": None, "error": f"the checker did not finish: {e}"}
        else:
            res = lint_drawing(d)
        self.index.gate_put(key, res)
        return res

    def approval_state(self, d: Draft) -> dict | None:
        """Whether the approval the draft carries still holds: the signed content hash and the
        drawing files must match. None when the draft carries no approval."""
        if not d.approved_by:
            return None
        appr = self.store.get_approval(d.id)
        terms = self.store.get_approval_terms(d.id)
        if appr is None:
            reason = "no signed approval on record"
        elif not approval_hash_matches(d, appr["content_sha256"]):
            reason = "draft changed since it was approved"
        elif terms is not None:
            with self._lock:
                cur_files_sha = drawing_files_hash(d)
            if terms["files_sha256"] != cur_files_sha:
                reason = "drawing files changed since it was approved"
            else:
                return {"valid": True, "without_drawing": bool(terms and terms["without_drawing"])}
        else:
            return {"valid": True, "without_drawing": bool(terms and terms["without_drawing"])}
        return {"valid": False, "reason": reason}

    def approval_void(self, draft_id: str, d: Draft | None = None) -> dict | None:
        """The last approval of this draft and why it no longer holds, or None. Either a recorded
        revocation (an edit, answer or re-draft after approval) or a signature that no longer
        matches the draft."""
        d = d or self.store.get_draft(draft_id)
        st = self.approval_state(d)
        if st is not None and not st["valid"]:
            return {"approved_by": d.approved_by, "approved_at": d.approved_at, "reason": st["reason"]}
        if d.approved_by:
            return None
        last_ok, void = None, None
        for row in self.store.audit_trail(draft_id):
            if row["action"] == "approve":
                last_ok, void = row, None
            elif row["action"] == "approval_revoked" and last_ok is not None:
                void = row
        if void is None:
            return None
        return {"approved_by": last_ok["actor"], "approved_at": last_ok["at"], "voided_at": void["at"],
                "voided_by": void["actor"], "reason": void.get("reason") or "draft changed after approval"}

    def _void_stale_approval(self, d: Draft, actor: str) -> Draft:
        st = self.approval_state(d)
        if d.status != DraftStatus.approved or st is None or st["valid"]:
            return d
        self.store.audit(d.id, actor, "approval_revoked", "approved_by", d.approved_by, None, reason=st["reason"])
        self.store.clear_approval(d.id, actor=actor, reason=st["reason"])
        d = d.model_copy(update={"status": DraftStatus.in_review, "approved_by": None,
                                 "approved_at": None, "approval_sha256": None})
        self.store.save_draft(d)
        return d

    def authors(self, draft_id: str) -> dict[str, list[str]]:
        """Who authored this revision: name -> the fields (or actions) they edited,
        confirmed or answered. Approval and acceptance are not authorship."""
        out: dict[str, list[str]] = {}
        for row in self.store.audit_trail(draft_id):
            if row["action"] in AUTHOR_ACTIONS and row["actor"] and row["actor"] != "system":
                what = row.get("field") or row["action"]
                lst = out.setdefault(row["actor"], [])
                if what not in lst:
                    lst.append(what)
        return out

    def _check_independent(self, draft_id: str, actor, user: str) -> None:
        """With independent approval on, refuse (409) and log the refusal when the
        approver authored any edit, confirmation or answer in this revision."""
        with self._acting(actor), self._lock:
            d = self.store.get_draft(draft_id)
            if d.status not in (DraftStatus.drafted, DraftStatus.in_review):
                return  # the normal checks report the state
            authors_by_cf = {k.strip().casefold(): v for k, v in self.authors(draft_id).items()}
            mine = authors_by_cf.get(user.strip().casefold())
            if not mine:
                return
            msg = (f"independent approval is required: {user} edited or confirmed "
                   f"{len(mine)} item(s) in this revision; another approver must approve it")
            self.store.audit(draft_id, user, "approval_refused", "status", None, None,
                             reason="independent approval: approver authored edits in this revision")
        raise Conflict(msg, {"message": msg, "independent_approval": True, "authored": mine[:50]})

    def approve(self, draft_id: str, actor, accept: list | None = None, reason: str | None = None,
                without_drawing: bool = False, waiver_reason: str | None = None) -> Draft:
        """``accept``: flag refs accepted as drafted, as strings or ``{"ref", "reason",
        "confirm"}``. ``reason`` is shared by ordinary accepted lines that give none.
        Refused while the drawing's own checks fail unless approved with ``without_drawing=True``
        and a substantive ``waiver_reason`` (>= 20 chars), which is persisted in the approval
        and audit records."""
        user = _name(actor).strip()
        if not user:
            raise Invalid("approval needs the approver's name")
        if approver_problem(user):
            raise Invalid(approver_problem(user))
        items = normalize_accept(accept)
        shared = clean_reason(reason)
        with contextlib.ExitStack() as stack:
            stack.enter_context(self._acting(actor))
            stack.enter_context(self._lock)
            if self.independent_approval:
                self._check_independent(draft_id, actor, user)
            stack.enter_context(self.store.tx())
            d = self.store.get_draft(draft_id)
            if self.store.draft_meta(draft_id)["superseded_by"]:
                raise Conflict("draft was superseded by a newer revision")
            d = self._void_stale_approval(d, user)
            d = self.store.get_draft(draft_id)
            if d.status == DraftStatus.withdrawn:
                raise Conflict(f"draft {draft_id} was withdrawn")
            if d.status not in (DraftStatus.drafted, DraftStatus.in_review):
                raise Conflict(f"cannot approve a draft that is {d.status.value}")
            gate = self.drawing_gate(d, wait=False if self.runner is not None else True)
            if gate["checker"].get("pending") and not without_drawing:
                msg = (
                    "the generated drawing is still being checked; retry shortly, release without "
                    "drawing (STEP and inspection plan), or attach the shop's own drawing PDF"
                )
                raise Conflict(
                    msg,
                    {"message": msg, "drawing_gate": gate, "pending": True, "needs_without_drawing": True},
                )
            withheld = not gate.get("attached") and (bool(gate["checks_failed"])
                                                     or gate["checker"].get("ok") is not True)
            if withheld and not without_drawing:
                why = ("its own checks failed: " + ", ".join(k.replace("_", " ") for k in gate["checks_failed"])
                       if gate["checks_failed"] else
                       "it has not passed the checker gate (0 critical, 0 major, at most 2 minor)")
                msg = (f"the generated drawing is not ready ({why}); release without drawing "
                       "(STEP and inspection plan) or attach the shop's own drawing PDF")
                raise Conflict(msg, {"message": msg, "drawing_gate": gate, "needs_without_drawing": True})
            waiver_why: str | None = None
            if withheld and without_drawing:
                waiver_why = waiver_reason.strip() if isinstance(waiver_reason, str) else ""
                if len(waiver_why) < MIN_WAIVER_REASON:
                    raise Invalid(
                        f"approving with a drawing waiver requires a waiver_reason of at least "
                        f"{MIN_WAIVER_REASON} characters",
                        {"message": f"waiver_reason must be at least {MIN_WAIVER_REASON} characters",
                         "field": "waiver_reason", "min_length": MIN_WAIVER_REASON},
                    )
                shared_raw = reason.strip() if isinstance(reason, str) else ""
                item_reasons = {
                    clean_reason(it.get("reason"))
                    for it in items.values()
                    if clean_reason(it.get("reason")) is not None
                }
                if (shared_raw and waiver_why == shared_raw) or waiver_why in item_reasons:
                    raise Invalid(
                        "waiver_reason must be distinct from the general approval or line acceptance reason",
                        {"message": "waiver_reason must explain the drawing waiver independently",
                         "field": "waiver_reason"},
                    )
            missing = missing_operations(d)
            if missing:
                msg = ("the routing has no operation for " + ", ".join(f"'{p}'" for p in missing)
                       + ": add the operation or correct the finish before approval")
                raise Conflict(msg, {"message": msg, "missing_operations": missing})
            current = flags(d)
            unknown = set(items) - {f["ref"] for f in current}
            if unknown:
                raise Invalid(f"accepted refs are not flagged lines: {sorted(unknown)}")
            open_flags = [f for f in current if f["ref"] not in items or not f["acceptable"]]
            if open_flags:
                raise Conflict("draft has flagged lines; edit them or accept them explicitly",
                               {"message": "draft has flagged lines", "flags": open_flags})
            missing_reason, unconfirmed, accepted = [], [], []
            for f in current:
                it = items[f["ref"]]
                own = clean_reason(it.get("reason"))
                if f["confirm_each"]:
                    if not it.get("confirm") or not own:
                        unconfirmed.append(f["ref"])
                        continue
                    accepted.append({"ref": f["ref"], "reason": own, "confirmed": True})
                else:
                    why = own or shared
                    if not why:
                        missing_reason.append(f["ref"])
                        continue
                    accepted.append({"ref": f["ref"], "reason": why, "confirmed": bool(it.get("confirm"))})
            if missing_reason or unconfirmed:
                parts = []
                if missing_reason:
                    parts.append(f"{len(missing_reason)} accepted line(s) need a reason")
                if unconfirmed:
                    parts.append(f"{len(unconfirmed)} critical or print line(s) need their own "
                                 "confirmation and reason")
                raise Invalid("; ".join(parts), {"message": "; ".join(parts),
                                                 "missing_reason": missing_reason,
                                                 "needs_confirmation": unconfirmed})
            at = now()
            for a in accepted:
                self.store.audit(d.id, user, "accept", a["ref"], None,
                                 "confirmed as drafted" if a["confirmed"] else "accepted as drafted",
                                 at=at, reason=a["reason"])
            d = d.model_copy(update={"status": DraftStatus.approved, "approved_by": user, "approved_at": at})
            sha = content_hash(d)
            d = d.model_copy(update={"approval_sha256": sha})  # the signature travels with the draft
            # confirmations confirmed before approval use the same draft_confirmations() index table as flags()
            seen_refs = {a["ref"] for a in accepted}
            pre_done = confirmed_confirmations(d)
            for i, c in enumerate(draft_confirmations(d)):
                ref = f"confirm:{i}"
                pre = pre_done.get(c)
                if pre and ref not in seen_refs:
                    seen_refs.add(ref)
                    accepted.append({"ref": ref, "reason": pre.get("reason") or "", "confirmed": True,
                                     "by": pre.get("by"), "at": pre.get("at"),
                                     **({"rule": pre["rule"]} if pre.get("rule") else {})})
            if withheld and waiver_why:
                accepted.append({
                    "ref": "drawing_waiver",
                    "reason": waiver_why,
                    "waiver_reason": waiver_why,
                    "waived_by": user,
                    "waived_at": at,
                    "confirmed": True,
                })
            self.store.record_approval(d.id, user, at, sha, accepted, actor=user, reason=shared or waiver_why)
            self.store.record_approval_terms(
                d.id, drawing_files_hash(d), withheld, actor=user, reason=shared or waiver_why
            )
            self.store.audit(d.id, user, "approve", "status", "in_review", "approved", at=at,
                             reason=shared or waiver_why)
            self.store.audit(d.id, user, "sign", "content_sha256", None, sha, at=at)
            if withheld:
                self.store.audit(
                    d.id, user, "release_without_drawing", "drawing", None,
                    {"status": "withheld", "waiver_reason": waiver_why, "waived_by": user, "waived_at": at},
                    at=at,
                    reason=(waiver_why
                            or "the drawing has not passed the checker gate; the release carries the STEP only"),
                )
            self.store.save_draft(d)
            return d

    # ---------- release ----------

    def request_release(self, draft_id: str, actor) -> str:
        user = _name(actor).strip()
        if not user:
            raise Invalid("release needs the requesting user's name")
        with self._acting(actor), self._lock, self.store.tx():
            d = self.store.get_draft(draft_id)
            appr = self.store.get_approval(draft_id)
            retry = d.status == DraftStatus.failed and d.approved_by
            if d.status != DraftStatus.approved and not retry:
                raise Conflict(f"only an approved draft can be released (draft is {d.status.value})")
            if appr is None or not approval_hash_matches(d, appr["content_sha256"]):
                raise Conflict("draft content no longer matches the signed approval; approve again")
            st = self.approval_state(d)
            if st is not None and not st["valid"]:
                raise Conflict(f"the signed approval no longer holds: {st['reason']}; approve again")
            after = list(d.part.release_after or [])
            waiting = sorted(set(after) - self.store.released_part_numbers(after))
            if waiting:
                raise Conflict("release order: release " + ", ".join(waiting) + f" first ({d.part.part_number} "
                               "is released after them)")
            job_id = self.store.add_job(d.id, self.carbon.backend, user, target=self.carbon.target())
            self.store.audit(d.id, user, "release_requested", "status", d.status.value, "releasing")
            self.store.save_draft(d.model_copy(update={"status": DraftStatus.releasing}))
            return job_id

    def run_release(self, job_id: str) -> None:
        """Background task: push the approved draft into Carbon (locked, idempotent, closes backend)."""
        with self._lock, self.store.tx():
            if hasattr(self.store, "claim_job"):
                job = self.store.claim_job(job_id)
            else:
                job = self.store.get_job(job_id)
                if job["state"] != "queued":
                    job = None
                else:
                    self.store.set_job(job_id, "running")
            if job is None:
                log.info("release job %s already claimed or finished; skipping duplicate run", job_id)
                return
            d = self.store.get_draft(job["draft_id"])
            appr = self.store.get_approval(d.id)
            if not d.approval_sha256 and appr and approval_hash_matches(d, appr["content_sha256"]):
                d = d.model_copy(update={"approval_sha256": appr["content_sha256"]})  # approved before the field
            terms = self.store.get_approval_terms(d.id)
            without_drawing = bool(terms and terms["without_drawing"])
            st = self.approval_state(d)
            invalid_reason: str | None = None
            if d.status != DraftStatus.releasing:
                invalid_reason = f"draft status is {d.status.value}, expected releasing"
            elif appr is None or not approval_hash_matches(d, appr["content_sha256"]):
                invalid_reason = "draft content no longer matches the signed approval"
            elif st is not None and not st["valid"]:
                invalid_reason = f"the signed approval no longer holds: {st['reason']}"
            if invalid_reason is not None:
                res = ReleaseResult(draft_id=d.id, ok=False, error=invalid_reason)
                if d.status == DraftStatus.releasing:
                    self.store.save_draft(d.model_copy(update={"status": DraftStatus.failed}))
                    self.store.audit(d.id, "system", "release_failed", "status", "releasing", "failed",
                                     reason=invalid_reason)
                self.store.set_job(job_id, "failed", res.model_dump(mode="json"), invalid_reason)
                return

        # approved as "release without drawing": the sheet has not passed the checker gate, so the
        # release carries the STEP only. The signed draft goes as it is (its hash must match the
        # approval); the drawing review is made to fail for this release, so no PDF/DXF is attached.
        from mfgr.carbon.mapping import drawing_withheld

        sent = d
        backend = None
        try:
            backend = self.backend_factory(self.carbon)
            fn = self.release_impl or release_fn()
            with drawing_withheld(without_drawing):
                if fn is basic_release:
                    result = basic_release(sent, backend, self._shop_or_none())
                elif "shop" in inspect.signature(fn).parameters:
                    result = fn(sent, backend, shop=self._shop_or_none())
                else:
                    result = fn(sent, backend)
            if not isinstance(result, ReleaseResult):
                result = ReleaseResult.model_validate(result)
            if result.error:
                result = result.model_copy(update={"error": redact_error(result.error, self.carbon)})
            if without_drawing and not any(w.startswith("drawing") for w in result.warnings):
                result.warnings.append(DRAWING_WITHHELD)
        except Exception as e:  # noqa: BLE001 - logged server-side, scrubbed before storing
            log.exception("release job %s for draft %s failed", job_id, d.id)
            result = ReleaseResult(
                draft_id=d.id,
                ok=False,
                error=redact_error(f"{type(e).__name__}: {e}", self.carbon),
            )
        finally:
            if backend is not None:
                close_fn = getattr(backend, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception:  # noqa: BLE001 - backend close errors never mask release outcome
                        log.exception("failed closing Carbon backend after release job %s", job_id)
        ok = result.ok and not result.readback_diff
        if ok and not (result.carbon_item_id and result.carbon_make_method_id):
            ok = False
            result.error = result.error or "Carbon returned no part or make-method id; nothing is released"
        with self._lock, self.store.tx():
            cur_job = self.store.get_job(job_id)
            cur_d = self.store.get_draft(d.id)
            if cur_job["state"] != "running" or cur_d.status != DraftStatus.releasing:
                log.warning(
                    "release job %s finished in unexpected state (job=%s, draft=%s)",
                    job_id, cur_job["state"], cur_d.status.value,
                )
                return
            status = DraftStatus.released if ok else DraftStatus.failed
            self.store.save_draft(d.model_copy(update={"status": status}))
            self.store.audit(d.id, "system", "released" if ok else "release_failed", "status",
                             "releasing", status.value)
            self.store.set_job(job_id, "done" if ok else "failed", result.model_dump(mode="json"),
                               None if ok else (result.error or "read-back differs from the draft"))

    def _shop_or_none(self):
        try:
            return self.stages.shop()
        except Exception:  # noqa: BLE001
            return None


# ---------- carrying review across a re-draft ----------

def _reviewed(conf: Confidence) -> bool:
    return ENGINEER_CONFIRMED in conf.reasons or MERGE_REASON in conf.reasons


def carry_review(old: Draft, new: Draft, prev: dict[str, dict], who: str, at: str
                 ) -> tuple[Draft, dict[str, list[str]], list[dict]]:
    """Keep the engineer's work when ``new`` (a re-draft of ``old``) replaces it.

    Only lines the engineer edited or confirmed in ``old`` are touched; the rest take the
    re-draft. For each field of such a line three values are compared: ``before`` (what the
    pipeline drafted last time, from the stage files in ``prev``), ``engineer`` (the value on
    the reviewed line) and ``redrafted``.

    - A field the engineer *edited* keeps the engineer's value. If the re-draft moved it
      away from both ``before`` and ``engineer``, a merge is recorded and the line stays
      flagged until the engineer keeps one value.
    - A field the engineer only *confirmed* takes the re-draft. If any such field changed,
      the confirmation no longer applies and the line returns to the pipeline's own
      confidence (listed in the redraft audit row).
    - A reviewed line whose fields all came back unchanged keeps the engineer's confirmation.
    """
    carried: dict[str, list[str]] = {"op": [], "char": [], "unconfirmed": []}
    merges: list[dict] = []
    first_old: dict[tuple[str, str], Any] = {}
    edited: set[tuple[str, str]] = set()
    for e in old.edits:
        f = e.get("field")
        if e.get("kind") or not isinstance(f, str) or "[" not in f:
            continue
        path, _, name = f.rpartition(".")
        edited.add((path, name))
        first_old.setdefault((path, name), e.get("old"))
    for e in pending_merges(old):  # unresolved from an earlier round: still the engineer's edit
        f = e.get("field")
        if isinstance(f, str) and f:
            edited.add((e.get("path") or "", f))

    def carry(kind, path_fmt, old_lines, new_lines, key, fields):
        new_by = {key(x): x for x in new_lines}
        pos_by_id = {id(x): idx for idx, x in enumerate(new_lines)}
        out = list(new_lines)
        for o in old_lines:
            if not _reviewed(o.confidence):
                continue
            k = key(o)
            ref, path = f"{kind}:{k}", path_fmt.format(k)
            n = new_by.get(k)
            if n is None:
                merges.append({"kind": "merge", "ref": ref, "path": path, "field": "*", "before": None,
                               "engineer": None, "redrafted": None, "at": at, "by": who,
                               "resolved": {"at": at, "by": "system", "value": None, "choice": "removed"},
                               "note": "line not in the re-draft"})
                continue
            ov, nv, pv = o.model_dump(mode="json"), n.model_dump(mode="json"), prev.get(ref) or {}
            keep: dict[str, Any] = {}
            line_merges, changed = [], []
            for f in sorted(fields):
                ev, rv = ov.get(f), nv.get(f)
                if (path, f) in edited:
                    bv = pv.get(f, first_old.get((path, f), ev))
                    if rv != ev:
                        keep[f] = ev
                        if rv != bv:
                            line_merges.append({"kind": "merge", "ref": ref, "path": path, "field": f,
                                                "before": bv, "engineer": ev, "redrafted": rv,
                                                "at": at, "by": who, "resolved": None})
                elif rv != ev:
                    changed.append(f)
            try:
                kept = n.model_validate({**nv, **keep})
            except Exception:  # noqa: BLE001 - engineer value no longer valid: take the re-draft
                kept, line_merges = n, []
                changed.append("*")
            if line_merges:
                conf = kept.confidence.model_copy(update={"ready": False, "reasons": [MERGE_REASON]})
            elif changed:
                conf = n.confidence
                carried["unconfirmed"].append(f"{ref}:{','.join(changed)}")
            else:
                conf = o.confidence
            out[pos_by_id[id(n)]] = kept.model_copy(update={"confidence": conf})
            carried[kind].append(ref)
            merges.extend(line_merges)
        return out

    ops = carry("op", "routing.operations[{}]", old.routing.operations, new.routing.operations,
                lambda x: str(x.seq), OP_FIELDS)
    chars = carry("char", "inspection.characteristics[{}]", old.inspection.characteristics,
                  new.inspection.characteristics, lambda x: x.id, CHAR_FIELDS)
    # unresolved merges from an earlier round are replaced by this round's records
    edits = [e for e in new.edits if not (e.get("kind") == "merge" and not e.get("resolved"))]
    n0 = len(edits)
    for i, m in enumerate(merges):
        edits.append({**m, "id": f"m{n0 + i}"})
    out = new.model_copy(update={
        "routing": new.routing.model_copy(update={"operations": ops}),
        "inspection": new.inspection.model_copy(update={"characteristics": chars}),
        "edits": edits})
    return out, carried, [m for m in merges if not m.get("resolved")]


def normalize_accept(accept: list | None) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for a in accept or []:
        if isinstance(a, str):
            out.setdefault(a, {"ref": a})
        elif isinstance(a, dict) and isinstance(a.get("ref"), str):
            out[a["ref"]] = {"ref": a["ref"], "reason": a.get("reason"), "confirm": bool(a.get("confirm"))}
        else:
            raise Invalid("accept items are flag refs or {ref, reason, confirm}")
    return out


# ---------- flags ----------

def flags(d: Draft) -> list[dict]:
    """Everything the engineer must look at before approval."""
    merges: dict[str, list[dict]] = {}
    for m in pending_merges(d):
        merges.setdefault(m["ref"], []).append(
            {"field": m["field"], "before": m["before"], "engineer": m["engineer"],
             "redrafted": m["redrafted"]})
    out: list[dict] = []
    answered = answered_questions(d)
    for q_i, q in enumerate(d.routing.questions):
        if q in answered:  # answered with a reason: shown on the traveler, not a flag
            continue
        out.append({"ref": f"question:{q_i}", "kind": "question", "label": q, "reasons": [q],
                    "acceptable": False, "confirm_each": False,
                    **({"answer_with_reason": True} if reasoned_question(q) else {})})
    # one confirmation for many lines (general tolerances, +/- locations, no shop history)
    for c_i, c in open_confirmations(d):
        out.append({"ref": f"confirm:{c_i}", "kind": "confirmation", "label": c, "reasons": [c],
                    "acceptable": True, "confirm_each": True})

    def line(ref, kind, label, conf, **extra):
        m = merges.get(ref)
        out.append({"ref": ref, "kind": kind, "label": label, "score": conf.score,
                    "reasons": conf.reasons or ["not marked ready"],
                    "acceptable": not m, "confirm_each": needs_line_confirmation(d, ref),
                    **({"merge": m} if m else {}), **extra})

    for o in d.routing.operations:
        if not o.confidence.ready or f"op:{o.seq}" in merges:
            line(f"op:{o.seq}", "operation", f"Op {o.seq} {o.description}", o.confidence, seq=o.seq)
    for c in d.inspection.characteristics:
        if not c.confidence.ready or f"char:{c.id}" in merges:
            line(f"char:{c.id}", "characteristic", f"{c.id} {c.description}", c.confidence,
                 char_id=c.id, critical=c.critical)
    if not d.drawing.confidence.ready and not has_own_drawing(d):
        line("drawing", "drawing", "Drawing", d.drawing.confidence)
    return out
