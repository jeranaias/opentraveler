"""No error passes silently (README): an ``except`` whose body is only ``pass`` fails this
test. Narrow the exception and log it, or record a reason the reviewer sees. A parse
fallback whose next line handles the other form may stay, with ``# silent-ok: <why>``
on its ``except`` line."""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
ALLOW = "# silent-ok:"


def _silent_handlers():
    for p in sorted(SRC.rglob("*.py")):
        text = p.read_text(encoding="utf-8")
        lines = text.splitlines()
        for node in ast.walk(ast.parse(text, filename=str(p))):
            if isinstance(node, ast.ExceptHandler) and all(isinstance(s, ast.Pass) for s in node.body):
                line = lines[node.lineno - 1]
                yield p.relative_to(SRC).as_posix(), node.lineno, line


def test_no_except_pass_without_a_reason():
    bad = [f"{f}:{n}: {line.strip()}" for f, n, line in _silent_handlers()
           if ALLOW not in line or not line.split(ALLOW, 1)[1].strip()]
    assert not bad, "an except that only passes hides an error; log it or record a reason:\n" + "\n".join(bad)


def test_the_allow_list_stays_short():
    allowed = [(f, n) for f, n, line in _silent_handlers() if ALLOW in line]
    assert len(allowed) <= 2, allowed  # raise only with a reason in the comment, reviewed


def test_a_failing_review_rule_step_is_recorded_on_the_draft(tmp_path):
    """A shop review rule that raises never fails the draft, but the audit trail says so."""
    from api_fakes import make_client

    _, svc, _ = make_client(tmp_path)

    def broken_rule(draft_id):
        raise RuntimeError("rule table unreadable")

    svc.after_draft.append(broken_rule)
    svc._after_draft("d-1")
    rows = [r for r in svc.store.audit_trail("d-1") if r["action"] == "review_rules_failed"]
    assert len(rows) == 1 and "broken_rule" in rows[0]["reason"] and "rule table unreadable" in rows[0]["reason"]


def test_pmi_issues_become_a_geometry_warning():
    """A PMI value the reader could not read is a warning on the geometry (every line flags it)."""
    from mfgr.geometry import _analyze
    from mfgr.geometry._step import LoadedStep

    src = Path(_analyze.__file__).read_text(encoding="utf-8")
    assert "loaded.pmi_issues" in src and "PMI partly read" in src
    assert LoadedStep(shape=None, pmi=[]).pmi_issues == []
