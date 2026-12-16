"""Which pipeline stages are merged? Probe them without importing anything heavy
at module load, so the testbench runs (and says what is missing) on any tree."""

from __future__ import annotations

import importlib

STAGES = {
    "geometry": ("mfgr.geometry", "analyze"),
    "shop": ("mfgr.routing.shop", "demo_shop"),
    "routing": ("mfgr.routing", "draft_routing"),
    "inspection": ("mfgr.inspection", "draft_plan"),
    "drawing": ("mfgr.drawing", "draft_drawing"),
    "pipeline": ("mfgr.pipeline", "run"),
    "release": ("mfgr.carbon.queue", "release_via_queue"),
    "carbon_http": ("mfgr.carbon.http_backend", "HttpBackend"),
    "carbon_mock": ("testbench.carbon_mock.server", "serve"),
    "webhooks": ("mfgr.carbon.webhooks", "WebhookInbox"),
}

NOT_MERGED = "module not merged yet"
_PROBE_CACHE: dict[tuple[str, tuple[str, str]], tuple[object | None, str | None]] = {}


def clear_probe_cache() -> None:
    _PROBE_CACHE.clear()


def probe(name: str, *, use_cache: bool = True):
    """Return (callable_or_class, None) or (None, human-readable reason)."""
    entry = STAGES.get(name)
    if entry is None:
        return None, f"unknown stage: {name}"
    cache_key = (name, entry)
    if use_cache and cache_key in _PROBE_CACHE:
        return _PROBE_CACHE[cache_key]
    mod, attr = entry
    try:
        m = importlib.import_module(mod)
        fn = getattr(m, attr, None)
    except Exception as e:  # noqa: BLE001 - capture any import-time or lookup error as stage unavailability
        res = (None, f"{NOT_MERGED}: {mod} ({type(e).__name__}: {e})")
        if use_cache:
            _PROBE_CACHE[cache_key] = res
        return res
    if fn is None:
        res = (None, f"{NOT_MERGED}: {mod}.{attr}")
    else:
        res = (fn, None)
    if use_cache:
        _PROBE_CACHE[cache_key] = res
    return res


def verify_stages_contract() -> list[str]:
    """Assert every registered (module, attr) pair in STAGES resolves cleanly."""
    missing = []
    for name in STAGES:
        _fn, reason = probe(name, use_cache=False)
        if reason is not None:
            missing.append(f"{name}: {reason}")
    return missing


def available() -> dict[str, str | None]:
    """stage -> None if available, else the reason it is not."""
    return {k: probe(k)[1] for k in STAGES}
