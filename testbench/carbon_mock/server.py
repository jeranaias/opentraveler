"""Run the Carbon mock on a free local port in a background thread.

    with serve(MockConfig(window_s=1.0)) as srv:
        backend = HttpBackend(srv.url, api_key=srv.key, ...)

Or standalone: ``python -m testbench.carbon_mock.server --port 8790``.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import secrets
import signal
import socket
import threading
import time
from collections.abc import Iterator

import httpx
import uvicorn

from testbench.carbon_mock.app import CarbonMock, MockConfig

COMPANY = "co_test"
log = logging.getLogger(__name__)


def _new_key() -> str:
    return f"crbn_mock_{secrets.token_hex(16)}"


def _mask_key(key: str) -> str:
    if len(key) <= 8:
        return "****"
    return f"{key[:4]}...{key[-4:]}"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _bind_loopback_socket(port: int) -> socket.socket:
    # proto must be IPPROTO_TCP: asyncio only sets TCP_NODELAY on accepted sockets whose proto
    # is IPPROTO_TCP, and with proto 0 every small response waits on Nagle + delayed ACK (~40 ms)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    if port != 0:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(2048)
    sock.setblocking(False)
    return sock


class MockServer:
    def __init__(self, mock: CarbonMock, port: int = 0, *, api_key: str | None = None):
        self.mock = mock
        self._sock: socket.socket | None = _bind_loopback_socket(port)
        self.port = int(self._sock.getsockname()[1])
        self.url = f"http://127.0.0.1:{self.port}"
        self.company = COMPANY
        self.key = api_key or _new_key()
        mock.cfg.api_keys.setdefault(self.key, self.company)
        cfg = uvicorn.Config(mock.asgi, host="127.0.0.1", port=self.port, log_level="critical",
                             access_log=False, lifespan="off", timeout_keep_alive=30)
        self._server = uvicorn.Server(cfg)
        self._thread_exc: BaseException | None = None
        self._thread_started = False
        self._thread = threading.Thread(target=self._run_server, daemon=True)

    def _run_server(self) -> None:
        try:
            sockets = [self._sock] if self._sock is not None else None
            self._server.run(sockets=sockets)
        except BaseException as exc:  # noqa: BLE001 - capture server thread startup/runtime failures
            self._thread_exc = exc

    @property
    def state(self):
        return self.mock.state

    def start(self) -> MockServer:
        if not self._thread_started:
            self._thread_started = True
            self._thread.start()
        deadline = time.monotonic() + 15
        while not self._server.started:
            if self._thread_exc is not None or time.monotonic() > deadline or not self._thread.is_alive():
                exc = self._thread_exc
                self.stop()
                if exc is not None:
                    raise RuntimeError(f"carbon mock did not start on 127.0.0.1:{self.port}: {exc!r}") from exc
                raise RuntimeError(f"carbon mock did not start on 127.0.0.1:{self.port}")
            time.sleep(0.02)
        return self

    def stop(self) -> None:
        self._server.should_exit = True
        if self._thread_started:
            self._thread.join(10)
            still_alive = self._thread.is_alive()
        else:
            still_alive = False
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError as exc:
                log.warning("closing mock socket on port %s failed: %s", self.port, exc)
        if still_alive:
            raise RuntimeError(f"carbon mock thread did not exit within 10s on 127.0.0.1:{self.port}")

    def faults(self, rates: dict[str, float] | None = None, forced: list[str | None] | None = None,
               only_ops: list[str] | None = None) -> None:
        self.mock.faults.set(rates, forced, set(only_ops) if only_ops is not None else None)

    def seed_default_shop(self) -> None:
        from testbench.carbon_mock.fixtures import seed_shop
        seed_shop(self.mock.state, self.company)


@contextlib.contextmanager
def serve(cfg: MockConfig | None = None, *, seed_shop: bool = True) -> Iterator[MockServer]:
    srv = MockServer(CarbonMock(cfg), 0)
    try:
        srv.start()
        if seed_shop:
            srv.seed_default_shop()
        yield srv
    finally:
        srv.stop()


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Carbon API mock")
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--window-s", type=float, default=60.0)
    ap.add_argument("--config", help="JSON MockConfig overrides")
    a = ap.parse_args(argv)
    try:
        over = json.loads(a.config) if a.config else {}
        if not isinstance(over, dict):
            ap.error("--config must decode to a JSON object")
        cfg = MockConfig(window_s=a.window_s, **over)
    except (ValueError, TypeError) as exc:
        ap.error(f"invalid --config / MockConfig options: {exc}")

    srv = MockServer(CarbonMock(cfg), a.port)
    stop_evt = threading.Event()
    prev_term = None
    if threading.current_thread() is threading.main_thread():
        prev_term = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, lambda *_args: stop_evt.set())
    try:
        srv.start()
        srv.seed_default_shop()
        print(f"carbon mock on {srv.url} key={_mask_key(srv.key)}", flush=True)
        while not stop_evt.is_set():
            stop_evt.wait(1.0)
    except KeyboardInterrupt:
        pass
    finally:
        if prev_term is not None:
            signal.signal(signal.SIGTERM, prev_term)
        srv.stop()


def wait_ready(url: str, timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    with httpx.Client() as client:
        while True:
            try:
                r = client.get(f"{url}/api/v1/openapi.json", timeout=1.0)
                r.raise_for_status()
                return
            except httpx.HTTPError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)


if __name__ == "__main__":
    main()
