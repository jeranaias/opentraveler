"""Decisions across parts: confirm a draft confirmation before approval, confirm many lines
as drafted at once, and the shop's review rules that accept one kind of decision on every draft.

Routes (also under ``/api``):

    POST   /drafts/{id}/confirmations/{index}   {reason}: confirm draft confirmation ``confirm:<index>``
    POST   /drafts/{id}/questions/{index}/answer {reason}: answer a geometry or route question with a reason
    POST   /decisions/confirm                   {items: [{draft_id, ref}], reason}: confirm each as drafted
    GET    /shop/review-rules                   the rules, with who set them and when
    POST   /shop/review-rules                   {cause, max_gap_pct?, reason?}: add one, applied to open drafts
    DELETE /shop/review-rules/{id}              remove one (lines it confirmed stay confirmed, by name)

A bulk confirm is the same as confirming each line on its own: one ``confirm`` audit row per
line with the shared reason, and an approved draft loses its approval first. It never covers
questions, the drawing, lines with an open re-draft merge, or critical and print lines (those
take their own reason, one at a time).

Review rules cover only: the general tolerance block confirmation, time estimates with no
shop history, and time estimates whose sources disagree by at most N %. A line is confirmed by
rules only when every one of its reasons is covered, and never when it is critical, a print
line, or has an open merge. Rules never touch questions, the drawing gate or approval. Every
line a rule confirms says so: "auto-confirmed by rule <name> (set by <who> <date>)".
"""

from __future__ import annotations

import hashlib
import re
import uuid
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException

from mfgr.api import auth
from mfgr.api.auth import APPROVER, REVIEWER, Identity
from mfgr.api.service import (Conflict, Invalid, Service, answered_questions, clean_reason,
                              confirmed_confirmations, reasoned_question,
                              draft_confirmations, needs_line_confirmation, pending_merges)
from mfgr.api.store import NotFound, now
from mfgr.model import Draft, DraftStatus, ReviewRule

SHOP_ID = "shop"
OPEN = (DraftStatus.drafted, DraftStatus.in_review)
OPEN_VALUES = frozenset(s.value for s in OPEN)

RULE_LABEL = {
    "general_tolerance": "General tolerance block confirmations",
    "no_history": "Time estimates with no shop history",
    "estimate_gap": "Time estimate gaps up to {pct:g}%",
}

_GENERAL = re.compile(r"general toleranc", re.I)
_NO_HISTORY = re.compile(r"no similar past part at this work center|no history for this work center", re.I)
_GAP = re.compile(r"disagree by (\d+(?:\.\d+)?)\s*%", re.I)


def reason_cause(text: str) -> tuple[str | None, float | None]:
    """The rule-able cause of one flag reason or confirmation text, and its gap in %."""
    if _GENERAL.search(text):
        return "general_tolerance", None
    if _NO_HISTORY.search(text):
        return "no_history", None
    m = _GAP.search(text)
    if m:
        return "estimate_gap", float(m.group(1))
    return None, None


def rule_covering(rules: list[ReviewRule], text: str) -> ReviewRule | None:
    cause, pct = reason_cause(text)
    for r in rules:
        if r.cause != cause:
            continue
        if cause == "estimate_gap" and (pct is None or r.max_gap_pct is None or pct > r.max_gap_pct):
            continue
        return r
    return None


def rule_note(r: ReviewRule) -> str:
    return f"auto-confirmed by rule {r.name} (set by {r.created_by} {r.created_at[:10]})"


def _resolve_confirm_ref(d: Draft, ref: str) -> int:
    """Resolve a confirm ref to a confirmation index.

    Supports two formats:
    - ``confirm:<integer>`` -- positional index (legacy)
    - ``confirm:<sha256-hex-12>`` -- content-derived stable key (REM-OT-0083)

    Raises ``Invalid`` for malformed refs and ``NotFound`` for out-of-range
    or unrecognised refs.
    """
    raw = ref.partition(":")[2]
    if not raw:
        raise Invalid(f"bad confirmation ref: {ref}")
    try:
        idx = int(raw)
    except ValueError:
        # REM-OT-0083: try content-hash-based stable key
        confs = draft_confirmations(d)
        for i, text in enumerate(confs):
            if hashlib.sha256(text.encode()).hexdigest()[:12] == raw:
                return i
        raise Invalid(f"bad confirmation ref: {ref}") from None
    confs = draft_confirmations(d)
    if not 0 <= idx < len(confs):
        raise NotFound(f"confirmation {idx}")
    return idx


def _line(d: Draft, ref: str):
    kind, _, key = ref.partition(":")
    if kind == "op":
        return next((o for o in d.routing.operations if str(o.seq) == key), None)
    if kind == "char":
        return next((c for c in d.inspection.characteristics if c.id == key), None)
    return None


class Decisions:
    def __init__(self, svc: Service):
        self.svc = svc

    # ---------- rules ----------

    def rules(self) -> list[ReviewRule]:
        return list(self.svc.shop_file.load().review_rules)

    def add_rule(self, actor, cause: str, max_gap_pct: Any = None, reason: str | None = None) -> dict:
        """Add a shop-global review rule and atomically apply it to all open drafts."""
        if cause not in RULE_LABEL:
            raise Invalid(f"a review rule covers one of {sorted(RULE_LABEL)}; failed checks, missing print data, "
                          "the drawing gate and approval are never covered")
        pct = None
        if cause == "estimate_gap":
            try:
                pct = float(max_gap_pct)
            except (TypeError, ValueError):
                raise Invalid("an estimate-gap rule needs max_gap_pct, a number of percent") from None
            if not 0 < pct <= 100:
                raise Invalid("max_gap_pct is a percent between 0 and 100")
        svc = self.svc
        with svc._acting(actor) as who, svc._lock, svc.store.tx():
            old_shop = svc.shop_file.load()
            if any(r.cause == cause and r.max_gap_pct == pct for r in old_shop.review_rules):
                raise Conflict("the shop already has this rule")
            rule = ReviewRule(id="rr_" + uuid.uuid4().hex[:8], name=RULE_LABEL[cause].format(pct=pct or 0),
                              cause=cause, max_gap_pct=pct, created_by=who, created_at=now(),
                              reason=clean_reason(reason))
            new_rules = [*old_shop.review_rules, rule]
            svc.shop_file.write(old_shop.model_copy(update={"review_rules": new_rules}))
            try:
                svc.store.audit(SHOP_ID, who, "review_rule_add", "review_rules", None, rule.model_dump(mode="json"),
                                reason=rule.reason)
                applied = self.apply_all(rules=new_rules)
                svc.store.audit(
                    SHOP_ID,
                    who,
                    "review_rule_apply",
                    "review_rule_apply",
                    rule.id,
                    {"scope": "shop", "applied": applied, "count": len(applied)},
                    reason=rule.reason,
                )
            except Exception:
                svc.shop_file.write(old_shop)
                raise
        return {"rule": rule.model_dump(mode="json"), "applied": applied}

    def delete_rule(self, actor, rule_id: str) -> dict:
        svc = self.svc
        with svc._acting(actor) as who, svc._lock, svc.store.tx():
            old_shop = svc.shop_file.load()
            rule = next((r for r in old_shop.review_rules if r.id == rule_id), None)
            if rule is None:
                raise NotFound(f"review rule {rule_id}")
            svc.shop_file.write(
                old_shop.model_copy(update={"review_rules": [r for r in old_shop.review_rules if r.id != rule_id]})
            )
            try:
                svc.store.audit(SHOP_ID, who, "review_rule_delete", "review_rules", rule.model_dump(mode="json"), None)
            except Exception:
                svc.shop_file.write(old_shop)
                raise
        return {"deleted": rule_id}

    def apply_all(self, *, rules: list[ReviewRule] | None = None) -> list[dict]:
        """Apply shop-global review rules across all open, non-superseded drafts."""
        svc = self.svc
        with svc._lock, svc.store.tx():
            active_rules = list(rules) if rules is not None else self.rules()
            if not active_rules:
                return []
            out = []
            for row in svc.store.list_drafts():
                if row["status"] in OPEN_VALUES and not svc.store.draft_meta(row["id"])["superseded_by"]:
                    refs = self.apply(row["id"], rules=active_rules, _check_open=False)
                    if refs:
                        out.append({"draft_id": row["id"], "refs": refs})
            return out

    def apply(self, draft_id: str, *, rules: list[ReviewRule] | None = None,
              _check_open: bool = True) -> list[str]:
        """Confirm what the shop's rules cover on one open draft. Returns the refs confirmed."""
        svc = self.svc
        with svc._lock, svc.store.tx():
            active_rules = list(rules) if rules is not None else self.rules()
            if not active_rules:
                return []
            d = svc.store.get_draft(draft_id)
            if _check_open and (d.status not in OPEN or svc.store.draft_meta(draft_id)["superseded_by"]):
                return []
            merged = {m["ref"] for m in pending_merges(d)}
            at, done, edits = now(), [], list(d.edits)
            pre = set(confirmed_confirmations(d))
            for i, c in enumerate(draft_confirmations(d)):
                r = rule_covering(active_rules, c) if c not in pre else None
                if r and r.cause == "general_tolerance":
                    edits.append({"kind": "confirmation", "text": c, "by": "system", "at": at,
                                  "reason": rule_note(r), "rule": r.id})
                    svc.store.audit(d.id, "system", "confirm", f"confirmations[{i}]", None, c, at=at, reason=rule_note(r))
                    pre.add(c)
                    done.append(f"confirm:{i}")
            ops, chars = list(d.routing.operations), list(d.inspection.characteristics)
            for seq_list, prefix, path in ((ops, "op", "routing.operations"), (chars, "char", "inspection.characteristics")):
                for k, ln in enumerate(seq_list):
                    key = ln.seq if prefix == "op" else ln.id
                    ref = f"{prefix}:{key}"
                    if ln.confidence.ready or ref in merged or needs_line_confirmation(d, ref):
                        continue
                    reasons = ln.confidence.reasons
                    covering = [rule_covering(active_rules, x) for x in reasons]
                    if not reasons or not all(covering):
                        continue
                    note = "; ".join(dict.fromkeys(rule_note(r) for r in covering if r))
                    conf = ln.confidence.model_copy(update={"ready": True, "reasons": [note]})
                    svc.store.audit(d.id, "system", "confirm", f"{path}[{key}].confidence",
                                    ln.confidence.model_dump(mode="json"), conf.model_dump(mode="json"), at=at, reason=note)
                    seq_list[k] = ln.model_copy(update={"confidence": conf})
                    done.append(ref)
            if not done:
                return []
            status = DraftStatus.in_review if d.status == DraftStatus.drafted else d.status
            d = d.model_copy(update={"edits": edits, "status": status,
                                     "routing": d.routing.model_copy(update={"operations": ops}),
                                     "inspection": d.inspection.model_copy(update={"characteristics": chars})})
            svc.store.save_draft(d)
            return done

    # ---------- confirming ----------

    def confirm_confirmation(self, draft_id: str, index: int, actor, reason: str | None) -> Draft:
        why = clean_reason(reason)
        if not why:
            raise Invalid("confirming a draft confirmation needs a reason (at least 3 characters)")
        svc = self.svc
        with svc._acting(actor) as who, svc._lock, svc.store.tx():
            d = svc._editable(draft_id, who)
            conf = draft_confirmations(d)
            if not 0 <= index < len(conf):
                raise NotFound(f"confirmation {index}")
            text = conf[index]
            if text in confirmed_confirmations(d):
                return d
            at = now()
            d = d.model_copy(update={"edits": [*d.edits, {"kind": "confirmation", "text": text, "by": who, "at": at,
                                                          "reason": why}]})
            svc.store.audit(d.id, who, "confirm", f"confirmations[{index}]", None, text, at=at, reason=why)
            svc.store.save_draft(d)
            return d

    def answer_question(self, draft_id: str, index: int, actor, reason: str | None) -> Draft:
        """Answer routing question ``question:<index>`` with a reason. Only geometry and route
        questions (``reasoned_question``): the others are answered by a part field, which re-drafts."""
        why = clean_reason(reason)
        if not why or len(why) < 10:
            raise Invalid("answering a question needs a reason the reviewer can read (at least 10 characters)")
        svc = self.svc
        with svc._acting(actor) as who, svc._lock, svc.store.tx():
            d = svc._editable(draft_id, who)
            qs = list(d.routing.questions)
            if not 0 <= index < len(qs):
                raise NotFound(f"question {index}")
            text = qs[index]
            if not reasoned_question(text):
                raise Invalid("this question is answered by a part field (material, quantity, finish, "
                              "description, revision or datums), not by a reason")
            if text in answered_questions(d):
                return d
            at = now()
            d = d.model_copy(update={"edits": [*d.edits, {"kind": "question_answer", "text": text, "by": who,
                                                          "at": at, "reason": why}]})
            svc.store.audit(d.id, who, "question_answered", f"routing.questions[{index}]", text, None, at=at,
                            reason=why)
            svc.store.save_draft(d)
            return d

    def bulk_confirm(self, items: list[dict], reason: str | None, actor) -> dict:
        """Confirm each {draft_id, ref} as drafted with one shared reason; one result per item."""
        if not clean_reason(reason):
            raise Invalid("a bulk confirm needs one reason (at least 3 characters), recorded on every line")
        if not isinstance(items, list):
            raise Invalid("items must be a list of {draft_id, ref}")
        out = []
        for it in items:
            if not isinstance(it, dict):
                out.append({"draft_id": "", "ref": "", "ok": False, "error": "item must be an object"})
                continue
            did, ref = str(it.get("draft_id") or ""), str(it.get("ref") or "")
            try:
                out.append({"draft_id": did, "ref": ref, "ok": True, **self._confirm_one(did, ref, reason, actor)})
            except (Conflict, Invalid, NotFound) as e:
                out.append({"draft_id": did, "ref": ref, "ok": False, "error": str(e)})
        return {"results": out, "confirmed": sum(r["ok"] for r in out)}

    def _confirm_one(self, draft_id: str, ref: str, reason: str | None, actor) -> dict:
        svc = self.svc
        with svc._acting(actor), svc._lock, svc.store.tx():
            d = svc.store.get_draft(draft_id)
            if d.status not in OPEN:
                raise Conflict(f"draft is {d.status.value}; only drafted or in-review drafts take a bulk confirm")
            if ref.startswith("confirm:"):
                try:
                    idx = _resolve_confirm_ref(d, ref)
                except ValueError as exc:
                    raise Invalid(str(exc)) from exc
                nd = self.confirm_confirmation(draft_id, idx, actor, reason)
                return {"draft": nd.id}
            if ref == "drawing" or ref.startswith("question:"):
                raise Conflict("questions and the drawing are never confirmed in bulk")
            if ref in {m["ref"] for m in pending_merges(d)}:
                raise Conflict("this line has an open re-draft merge: keep a value on the line itself")
            if needs_line_confirmation(d, ref):
                raise Conflict("critical and print lines are confirmed one at a time, with their own reason")
            ln = _line(d, ref)
            if ln is None:
                raise NotFound(ref)
            if ln.confidence.ready:
                return {"draft": d.id, "already": True}
            if ref.startswith("op:"):
                nd = svc.edit_operation(draft_id, ln.seq, {}, actor, reason)
            else:
                nd = svc.edit_characteristic(draft_id, ln.id, {}, actor, reason)
            updated = _line(nd, ref)
            if updated is None or not updated.confidence.ready:
                raise Conflict(f"line {ref} could not be confirmed")
            return {"draft": nd.id}


def router(svc: Service) -> APIRouter:
    api = Decisions(svc)
    r = APIRouter(dependencies=[Depends(auth.current_identity)])

    def body_of(body: dict | None) -> dict:
        return dict(body or {})

    @r.post("/drafts/{draft_id}/confirmations/{index}")
    def post_confirmation(draft_id: str, index: int, body: dict | None = Body(None),
                          ident: Identity = Depends(auth.current_identity)):
        b = body_of(body)
        who = auth.acting(ident, b.get("user"), "a confirmation", REVIEWER)
        d = api.confirm_confirmation(draft_id, index, who, b.get("reason"))
        return {"draft_id": d.id, "confirmed": f"confirm:{index}"}

    @r.post("/drafts/{draft_id}/questions/{index}/answer")
    def post_question_answer(draft_id: str, index: int, body: dict | None = Body(None),
                             ident: Identity = Depends(auth.current_identity)):
        b = body_of(body)
        who = auth.acting(ident, b.get("user"), "a question answer", REVIEWER)
        d = api.answer_question(draft_id, index, who, b.get("reason"))
        return {"draft_id": d.id, "answered": f"question:{index}"}

    @r.post("/decisions/confirm")
    def post_bulk(body: dict | None = Body(None), ident: Identity = Depends(auth.current_identity)):
        b = body_of(body)
        who = auth.acting(ident, b.get("user"), "a bulk confirm", REVIEWER)
        items = b.get("items")
        if not isinstance(items, list) or not items or not all(isinstance(i, dict) for i in items):
            raise HTTPException(422, "send {items: [{draft_id, ref}], reason}")
        return api.bulk_confirm(items, b.get("reason"), who)

    @r.get("/shop/review-rules")
    def get_rules():
        return {"rules": [x.model_dump(mode="json") for x in api.rules()]}

    @r.post("/shop/review-rules")
    def post_rule(body: dict | None = Body(None), ident: Identity = Depends(auth.current_identity)):
        b = body_of(body)
        who = auth.acting(ident, b.get("user"), "a review rule", APPROVER)
        return api.add_rule(who, str(b.get("cause") or ""), b.get("max_gap_pct"), b.get("reason"))

    @r.delete("/shop/review-rules/{rule_id}")
    def delete_rule(rule_id: str, body: dict | None = Body(None), ident: Identity = Depends(auth.current_identity)):
        b = body_of(body)
        who = auth.acting(ident, b.get("user"), "a review rule", APPROVER)
        return api.delete_rule(who, rule_id)

    return r
