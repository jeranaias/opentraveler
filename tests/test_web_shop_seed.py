"""The sample-data Shop page is generated from the backend's seed shop, so it cannot lag it."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_web_shop_seed_matches_the_backend_seed():
    spec = importlib.util.spec_from_file_location("shop_seed", ROOT / "web" / "scripts" / "shop_seed.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    have = (ROOT / "web" / "src" / "mock" / "shopSeed.ts").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert have == mod.render(), "web/src/mock/shopSeed.ts is stale: run web/scripts/shop_seed.py"
