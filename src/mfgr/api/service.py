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

import contextlib
import hashlib
import inspect
import logging
import os
import re
import shutil
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from mfgr import pipeline
from mfgr.api.auth import Identity
from mfgr.api.carbon import CarbonConfig, basic_release, make_backend, release_fn
from mfgr.api.store import ACTING_AUTH, NotFound, Store, content_hash, now
from mfgr.carbon.base import CarbonBackend
from mfgr.model import (Confidence, Draft, DraftStatus, PartInput, ReleaseResult, answered_questions,
                        approver_problem, open_questions)

log = logging.getLogger(__name__)

ENGINEER_CONFIRMED = "engineer confirmed"
#: audit actions that make someone an author of a draft revision (G047)
AUTHOR_ACTIONS = ("edit", "confirm", "merge_resolved", "answer")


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
ANSWER_FIELDS = {"material", "quantity", "finish", "description", "revision", "datums"}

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
_REASONED = re.compile(r"^(geometry:|the part may not be one machined body|no work center for )", re.I)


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


_files_hash_memo: dict[tuple, str] = {}


def _stat_key(p: str | None) -> tuple:
    if not p:
        return ("",)
    try:
        st = os.stat(p)
        return (p, st.st_mtime_ns, st.st_size)
    except OSError:
        return (p, None)


def drawing_files_hash(d: Draft) -> str:
    """Digest of the drawing files on disk (svg, pdf, dxf): the sheet the approver looked at.
    Remembered by the files' paths, sizes and modification times (no re-read per view)."""
    paths = [d.drawing.svg_path, d.drawing.pdf_path, d.drawing.dxf_path]
    if d.part.drawing_pdf:
        paths.append(d.part.drawing_pdf)
    key = tuple(_stat_key(p) for p in paths)
    got = _files_hash_memo.get(key)
    if got is None:
        if len(_files_hash_memo) > 4096:
            _files_hash_memo.clear()
        got = _files_hash_memo[key] = _drawing_files_hash(paths)
    return got


def _drawing_files_hash(paths: list) -> str:
    h = hashlib.sha256()
    for p in paths:
        h.update((Path(p).name if p else "").encode())
        try:
            h.update(Path(p).read_bytes() if p else b"")
        except OSError:
            h.update(b"<missing>")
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


def question_field(q: str) -> str:
    """Which part field answers a routing question. Mirrors questionField in web/src/flags.ts."""
    s = q.lower()
    if re.search(r"lot size|quantity|qty|batch", s):
        return "quantity"
    if re.search(r"finish|anodi|plating|coat|paint", s):
        return "finish"
    if re.search(r"revision|\brev\b", s):
        return "revision"
    if "description" in s:
        return "description"
    return "material"


def question_covers(q: str, reason: str) -> bool:
    """True when a flag reason is caused by the open question (answering it re-drafts that line).
    Mirrors questionCovers in web/src/decide.ts."""
    r = reason.lower()
    field_ = question_field(q)
    if field_ == "quantity":
        return "lot quantity unknown" in r or "lot size" in r
    if field_ == "material":
        return "material unknown" in r or bool(re.search(r"material .* not in the shop", r))
    if field_ == "finish":
        names = [m.lower() for m in _QUOTED.findall(q)]
        if names:
            return any(f"'{n}'" in r for n in names)
        return bool(re.search(r"finish .* not routed", r))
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
        questions.append({"index": i, "text": q, "clears": clears, "touches": touches})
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
    _gate_cache: dict = field(default_factory=dict)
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
        return {"status": rs["status"], "decision_count": dec["count"], "flag_count": dec["flagged"],
                "question_count": len(open_questions(d)),
                "drawing_checks_failed": len(rs["gate"]["checks_failed"]), "gate_pending": pending}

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
        safe = "".join(c for c in Path(filename).name if c.isalnum() or c in "-_.") or "part.step"
        d = self.data_dir / "uploads" / sub_id
        d.mkdir(parents=True, exist_ok=True)
        return d / safe

    def startup(self) -> None:
        pooled = self._pool_wanted()
        self.store.fail_stale(submissions=not pooled)
        for row in self.store._q("SELECT id FROM drafts WHERE status=?", (DraftStatus.releasing.value,)):
            d = self.store.get_draft(row["id"])
            self.store.save_draft(d.model_copy(update={"status": DraftStatus.failed}))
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
        except Exception as e:  # noqa: BLE001 - surfaced through the submission
            self.store.set_submission(sub_id, "failed", str(e))
            return
        with self._acting(actor) as who, self.store.tx():
            self.store.insert_draft(draft)
            self.store.audit(draft.id, who, "drafted", None, None,
                             {"part": part.model_dump(mode="json"), "flags": len(flags(draft))})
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
            self.store.clear_approval(d.id)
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
                self.store.clear_approval(d.id)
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

    def answer(self, draft_id: str, answers: dict, actor) -> Draft:
        bad = set(answers) - ANSWER_FIELDS
        if bad:
            raise Invalid(f"unknown answers {sorted(bad)}; answerable: {sorted(ANSWER_FIELDS)}")
        if "quantity" in answers:
            q = answers["quantity"]
            if not isinstance(q, int) or isinstance(q, bool) or q < 1:
                raise Invalid("quantity must be a positive integer")
        with self._acting(actor) as who, self._lock, self.store.tx():
            d = self._editable(draft_id, who)
            if d.id != draft_id:
                self._copy_files(draft_id, d.id)
            if "datums" in answers:
                answers = {**{k: v for k, v in answers.items() if k != "datums"},
                           "notes": datum_notes(d, answers["datums"])}
            changed = {k: (getattr(d.part, k), v) for k, v in answers.items() if getattr(d.part, k) != v}
            part = d.part.model_copy(update={k: v for k, (_, v) in changed.items()})
            at = now()
            edits = list(d.edits)
            for k, (old, new) in changed.items():
                self.store.audit(d.id, who, "answer", f"part.{k}", old, new, at=at)
                edits.append({"at": at, "by": who, "field": f"part.{k}", "old": old, "new": new})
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
        if changed:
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
            checker = self._gate_cache.get(key)
            if checker is None:
                if len(self._gate_cache) > 256:
                    self._gate_cache.clear()
                checker = self._gate_cache[key] = self.drawing_checker(d)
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
        elif appr["content_sha256"] != content_hash(d):
            reason = "draft changed since it was approved"
        elif terms is not None and terms["files_sha256"] != drawing_files_hash(d):
            reason = "drawing files changed since it was approved"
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
        self.store.clear_approval(d.id)
        d = d.model_copy(update={"status": DraftStatus.in_review, "approved_by": None, "approved_at": None})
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
            mine = self.authors(draft_id).get(user)
            if not mine:
                return
            msg = (f"independent approval is required: {user} edited or confirmed "
                   f"{len(mine)} item(s) in this revision; another approver must approve it")
            self.store.audit(draft_id, user, "approval_refused", "status", None, None,
                             reason="independent approval: approver authored edits in this revision")
        raise Conflict(msg, {"message": msg, "independent_approval": True, "authored": mine[:50]})

    def approve(self, draft_id: str, actor, accept: list | None = None, reason: str | None = None,
                without_drawing: bool = False) -> Draft:
        """``accept``: flag refs accepted as drafted, as strings or ``{"ref", "reason",
        "confirm"}``. ``reason`` is shared by ordinary accepted lines that give none.
        Refused while the drawing's own checks fail. A drawing that passes them but not the checker
        gate is approved only with ``without_drawing``: the release then carries the STEP only."""
        user = _name(actor).strip()
        if not user:
            raise Invalid("approval needs the approver's name")
        if approver_problem(user):
            raise Invalid(approver_problem(user))
        items = normalize_accept(accept)
        shared = clean_reason(reason)
        if self.independent_approval:
            self._check_independent(draft_id, actor, user)
        with self._acting(actor), self._lock, self.store.tx():
            d = self.store.get_draft(draft_id)
            if self.store.draft_meta(draft_id)["superseded_by"]:
                raise Conflict("draft was superseded by a newer revision")
            d = self._void_stale_approval(d, user)
            if d.status not in (DraftStatus.drafted, DraftStatus.in_review):
                raise Conflict(f"cannot approve a draft that is {d.status.value}")
            gate = self.drawing_gate(d)
            withheld = not gate.get("attached") and (bool(gate["checks_failed"])
                                                     or gate["checker"].get("ok") is not True)
            if withheld and not without_drawing:
                why = ("its own checks failed: " + ", ".join(k.replace("_", " ") for k in gate["checks_failed"])
                       if gate["checks_failed"] else
                       "it has not passed the checker gate (0 critical, 0 major, at most 2 minor)")
                msg = (f"the generated drawing is not ready ({why}); release without drawing "
                       "(STEP and inspection plan) or attach the shop's own drawing PDF")
                raise Conflict(msg, {"message": msg, "drawing_gate": gate, "needs_without_drawing": True})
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
            # confirmations confirmed before approval (bulk or a review rule) are signed with it
            for i, c in enumerate(draft_confirmations(d)):
                pre = confirmed_confirmations(d).get(c)
                if pre:
                    accepted.append({"ref": f"confirm:{i}", "reason": pre.get("reason") or "", "confirmed": True,
                                     "by": pre.get("by"), "at": pre.get("at"), **({"rule": pre["rule"]} if pre.get("rule") else {})})
            self.store.record_approval(d.id, user, at, sha, accepted)
            self.store.record_approval_terms(d.id, drawing_files_hash(d), withheld)
            self.store.audit(d.id, user, "approve", "status", "in_review", "approved", at=at,
                             reason=shared)
            self.store.audit(d.id, user, "sign", "content_sha256", None, sha, at=at)
            if withheld:
                self.store.audit(d.id, user, "release_without_drawing", "drawing", None, "withheld", at=at,
                                 reason="the drawing has not passed the checker gate; the release carries the STEP only")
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
            if appr is None or appr["content_sha256"] != content_hash(d):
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
        """Background task: push the approved draft into Carbon."""
        job = self.store.get_job(job_id)
        d = self.store.get_draft(job["draft_id"])
        appr = self.store.get_approval(d.id)
        if not d.approval_sha256 and appr and appr["content_sha256"] == content_hash(d):
            d = d.model_copy(update={"approval_sha256": appr["content_sha256"]})  # approved before the field
        terms = self.store.get_approval_terms(d.id)
        without_drawing = bool(terms and terms["without_drawing"])
        # approved as "release without drawing": the sheet has not passed the checker gate, so the
        # release carries the STEP only. The signed draft goes as it is (its hash must match the
        # approval); the drawing review is made to fail for this release, so no PDF/DXF is attached.
        from mfgr.carbon.mapping import drawing_withheld

        sent = d
        self.store.set_job(job_id, "running")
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
            if without_drawing and not any(w.startswith("drawing") for w in result.warnings):
                result.warnings.append(DRAWING_WITHHELD)
        except Exception as e:  # noqa: BLE001 - reported in the job
            result = ReleaseResult(draft_id=d.id, ok=False, error=f"{type(e).__name__}: {e}")
        ok = result.ok and not result.readback_diff
        if ok and not (result.carbon_item_id and result.carbon_make_method_id):
            ok = False
            result.error = result.error or "Carbon returned no part or make-method id; nothing is released"
        with self._lock, self.store.tx():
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
        edited.add((e.get("path") or "", e["field"]))

    def carry(kind, path_fmt, old_lines, new_lines, key, fields):
        new_by = {key(x): x for x in new_lines}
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
            out[out.index(n)] = kept.model_copy(update={"confidence": conf})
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
