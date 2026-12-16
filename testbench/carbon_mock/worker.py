"""A release worker process that can be made to die mid-release.

    CARBON_API_KEY=... python -m testbench.carbon_mock.worker --url U --queue Q --draft D.json --shop S.json
        [--key-file PATH] [--die-after-response N] [--window-s W] [--lease-s L]

``--die-after-response N`` ends the process with ``os._exit`` as soon as the
N-th HTTP response arrives: the server has applied that call, the client never
learns the answer, nothing is cleaned up (like a power cut or SIGKILL).

Safety invariant for ``os._exit(9)``: ``ReleaseQueue`` runs SQLite in WAL mode
with ``isolation_level=None``, ``BEGIN IMMEDIATE ... COMMIT`` transactions, and
``PRAGMA synchronous=FULL``, so abrupt worker death never leaves partial SQLite
state — committed steps persist atomically and expired leases become claimable
by subsequent workers.
"""

from __future__ import annotations

import argparse
import math
import os
import random
import stat
import sys
import warnings
from pathlib import Path
from urllib.parse import urlparse

from mfgr.carbon.http_backend import HttpBackend, TokenBucket
from mfgr.carbon.queue import ReleaseQueue, default_worker_id, release_via_queue
from mfgr.model import Draft, ShopConfig
from testbench.carbon_mock.harness import DEFAULT_RATE_PER_WINDOW

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _validate_url(url: str, *, allow_insecure: bool) -> None:
    parsed = urlparse(url)
    host = (parsed.hostname or "").strip("[]").lower()
    if parsed.scheme == "https" and host:
        return
    if parsed.scheme == "http" and (host in _LOOPBACK_HOSTS or allow_insecure):
        return
    raise SystemExit(
        f"refusing --url {url!r}: requires https://, or http:// on loopback (pass --allow-insecure to override)"
    )


def _resolve_api_key(ap: argparse.ArgumentParser, a: argparse.Namespace) -> str:
    env_key = os.environ.get("CARBON_API_KEY", "").strip()
    if env_key:
        return env_key
    if a.key_file:
        kf = Path(a.key_file)
        st = kf.stat()
        if os.name == "posix" and (st.st_mode & (stat.S_IRWXG | stat.S_IRWXO)):
            ap.error(f"--key-file {kf} permissions must not allow group/other access (expected 0600)")
        val = kf.read_text(encoding="utf-8").strip()
        if not val:
            ap.error(f"--key-file {kf} is empty")
        return val
    if a.key:
        warnings.warn("--key on argv leaks in process listings; prefer CARBON_API_KEY or --key-file",
                      DeprecationWarning, stacklevel=2)
        return a.key
    ap.error("missing Carbon API key: set CARBON_API_KEY, pass --key-file, or pass --key")
    raise AssertionError("unreachable")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--key", default=None, help="Deprecated: prefer CARBON_API_KEY env var or --key-file")
    ap.add_argument("--key-file", default=None, help="Path to a 0600 file containing the Carbon API key")
    ap.add_argument("--allow-insecure", action="store_true", help="Allow plaintext http:// to non-loopback hosts")
    ap.add_argument("--queue", required=True)
    ap.add_argument("--draft", required=True)
    ap.add_argument("--shop", required=True)
    ap.add_argument("--die-after-response", type=int, default=0)
    ap.add_argument("--window-s", type=float, default=1.0)
    ap.add_argument("--lease-s", type=float, default=900.0)
    a = ap.parse_args(argv)

    if a.die_after_response < 0:
        ap.error("--die-after-response must be >= 0")
    if not math.isfinite(a.window_s) or a.window_s <= 0:
        ap.error("--window-s must be > 0 and finite")
    if not math.isfinite(a.lease_s) or a.lease_s <= 0:
        ap.error("--lease-s must be > 0 and finite")
    _validate_url(a.url, allow_insecure=a.allow_insecure)
    api_key = _resolve_api_key(ap, a)

    seen = [0]

    def on_response(_resp) -> None:
        seen[0] += 1
        if a.die_after_response and seen[0] >= a.die_after_response:
            os._exit(9)

    with open(a.draft, encoding="utf-8") as f:
        draft = Draft.model_validate_json(f.read())
    with open(a.shop, encoding="utf-8") as f:
        shop = ShopConfig.model_validate_json(f.read())
    q = ReleaseQueue(a.queue, lease_s=a.lease_s)
    be = HttpBackend(
        a.url,
        api_key=api_key,
        bucket=TokenBucket(DEFAULT_RATE_PER_WINDOW, a.window_s, 1),
        timeout_s=5,
        backoff_base_s=0.002,
        backoff_cap_s=0.05,
        rng=random.Random(1),
        event_hooks={"response": [on_response]},
    )
    worker_id = default_worker_id()
    release_id: int | None = None
    finished = False
    try:
        release_id = q.enqueue(draft, shop)
        print(f"started pid={os.getpid()}", flush=True)
        r = release_via_queue(q, be, release_id=release_id, worker_id=worker_id, lease_s=a.lease_s)
        finished = True
        print(f"RESULT ok={r.ok} calls={be.calls} error={r.error}", flush=True)
        return 0 if r.ok else 1
    except Exception as exc:  # noqa: BLE001 - emit structured RESULT before returning non-zero
        print(f"RESULT ok=False calls={be.calls} error={type(exc).__name__}: {exc}", flush=True)
        return 1
    finally:
        if not finished and release_id is not None:
            try:
                q.abandon(release_id, worker_id)
            except Exception as exc:  # noqa: BLE001 - teardown best effort
                print(f"WARN lease abandon failed for {release_id}: {type(exc).__name__}: {exc}",
                      file=sys.stderr, flush=True)
        be.close()
        q.close()


if __name__ == "__main__":
    sys.exit(main())
