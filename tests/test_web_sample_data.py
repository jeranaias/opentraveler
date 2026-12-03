"""The preview's sample data claims nothing that did not happen: every sample starts drafted,
with no seeded confirmations, answers, approvals or releases."""

import json
import re
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1] / "web" / "src" / "mock"
HERO = sorted((WEB / "hero").glob("*/draft.json"))
SEEDED = ("approve", "approved", "approval", "release", "released", "releasing", "confirm", "sign", "answer",
          "accept", "resolved", "in_review", "edit")


def test_there_is_sample_data():
    assert len(HERO) >= 8


@pytest.mark.parametrize("path", HERO, ids=lambda p: p.parent.name)
def test_sample_draft_starts_drafted(path):
    d = json.loads(path.read_text(encoding="utf-8"))
    assert d["status"] == "drafted"
    assert d.get("approved_by") is None and d.get("approved_at") is None
    assert d["edits"] == []
    # the checker verdict the preview gates approval on, as the API computes it
    c = d["drawing_checker"]
    assert "ok" in c and c["ok"] in (True, False, None)


def _seed_block() -> str:
    src = (WEB / "mockApi.ts").read_text(encoding="utf-8")
    start = src.index("/** Seed:")
    end = src.find("/* End of seed.", start)
    return src[start:end if end >= 0 else src.index("const RELEASE_STEPS", start)]


def test_mock_seed_logs_only_the_drafted_event():
    block = _seed_block()
    actions = re.findall(r'log\([^,]+,\s*"[^"]*",\s*"([^"]+)"', block)
    # sample drafts and their synthetic copies (large-list previews) log only "drafted"
    assert actions and set(actions) == {"drafted"}, actions
    for word in SEEDED:
        assert not re.search(rf'"{word}"', block), f"seed block mentions {word!r}"
    assert not re.search(r"status\s*=\s*\"(?!drafted)", block)


def test_sample_script_has_no_stages():
    src = (WEB / "sample.ts").read_text(encoding="utf-8")
    assert "SCRIPT" not in src
    for word in ("approved", "released", "in_review", "keepFlags"):
        assert f'"{word}"' not in src and f"{word}:" not in src
