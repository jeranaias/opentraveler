"""Helpers shared by tests/test_carbon_http_*: a fast backend pointed at a mock server."""

from __future__ import annotations

import math
import random
import weakref

from mfgr.carbon.http_backend import CarbonConfigError, HttpBackend, TokenBucket

DEFAULT_RATE_PER_WINDOW = 18.0
_UNSET = object()
_RESERVED_KW = frozenset({"api_key", "bucket", "rng", "base_url"})


def default_rate(cfg=None) -> float:
    """Derive a client request rate strictly below the mock's per-window key limit."""
    if cfg is None:
        return DEFAULT_RATE_PER_WINDOW
    limit = getattr(cfg, "key_limit", 20)
    if limit >= 3:
        rate = float(limit - 2)
    elif limit == 2:
        rate = 1.0
    else:
        rate = max(0.25, float(limit) * 0.5)
    if limit > 0:
        assert rate < limit, f"derived rate {rate} must be < key_limit {limit}"
    return rate


def fast_backend(srv, *, key: str | None | object = _UNSET, auth: bool = True, rate: float | None = None,
                 per: float | None = None, timeout_s: float = 2.0, seed: int = 0, **kw) -> HttpBackend:
    """Return a context-managed HttpBackend whose token bucket tracks the mock's window.

    Prefer ``with fast_backend(srv) as be:``; a weakref finalizer closes non-context-managed
    instances when garbage-collected. Pass ``auth=False`` or ``key=""`` to exercise
    unauthenticated refusal paths.
    """
    for reserved in _RESERVED_KW:
        if reserved in kw:
            raise ValueError(f"fast_backend() does not allow reserved keyword {reserved!r}")
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        raise ValueError(f"timeout_s must be positive and finite, got {timeout_s!r}")

    cfg = srv.mock.cfg
    per = cfg.window_s if per is None else per
    if not math.isfinite(per) or per <= 0:
        raise ValueError(f"per must be positive and finite, got {per!r}")

    if rate is None:
        rate = default_rate(cfg)
    else:
        if not math.isfinite(rate) or rate <= 0:
            raise ValueError(f"rate must be positive and finite, got {rate!r}")

    if not auth or key is None or key == "":
        raise CarbonConfigError("unauthenticated backend requested (auth=False or empty key)")
    api_key = srv.key if key is _UNSET else key

    kw.setdefault("backoff_base_s", 0.002)
    kw.setdefault("backoff_cap_s", 0.05)
    kw.setdefault("max_attempts", 12)
    kw.setdefault("call_deadline_s", min(60.0, max(10.0, float(timeout_s) * 15.0)))
    be = HttpBackend(
        srv.url,
        api_key=api_key,
        bucket=TokenBucket(rate, per, 1.0),
        timeout_s=timeout_s,
        rng=random.Random(seed),
        **kw,
    )
    weakref.finalize(be, be._http.close)
    return be


def http_count(srv) -> int:
    return srv.mock.requests_snapshot()
