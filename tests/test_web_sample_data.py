"""The preview's sample data files start drafted and every seeded preview release
targets the in-browser mock ERP only (never claiming a real external ERP release)."""

import json
import re
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1] / "web" / "src" / "mock"
OPS_MOCK = Path(__file__).resolve().parents[1] / "web" / "src" / "ops" / "mockOps.ts"
HERO = sorted((WEB / "hero").glob("*/draft.json"))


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


def test_mock_seed_only_uses_mock_backend_and_keeps_drafted_samples():
    block = _seed_block()
    # Every seeded release in mockApi.ts and mockOps.ts must target backend: "mock" only
    for label, src in (("mockApi.ts", block), ("mockOps.ts", OPS_MOCK.read_text(encoding="utf-8"))):
        backends = re.findall(r'backend:\s*"([^"]+)"', src)
        assert backends, f"{label} should declare mock backend explicitly"
        assert set(backends) == {"mock"}, f"{label} must never claim a non-mock ERP release: {backends}"
    # At least 3 hero/demo parts remain un-seeded (drafted) for interactive review walkthroughs
    seeded_folders = set(re.findall(r"^\s*([a-z0-9_]+):\s*\{\s*status:", block, re.M))
    all_folders = {p.parent.name for p in HERO}
    assert len(all_folders - seeded_folders) >= 3, "keep at least 3 parts in drafted review state"


def test_sample_script_has_no_stages():
    src = (WEB / "sample.ts").read_text(encoding="utf-8")
    assert "SCRIPT" not in src
    for word in ("approved", "released", "in_review", "keepFlags"):
        assert f'"{word}"' not in src and f"{word}:" not in src
