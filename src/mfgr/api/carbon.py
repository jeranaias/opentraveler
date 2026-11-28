"""Pick the Carbon backend from config and run a release through it.

Config (env):
  CARBON_BACKEND   mock | db | http          (default: mock)
  CARBON_API_URL   base URL of the Carbon API (http)
  CARBON_API_KEY   ``crbn_...`` key           (http)
  CARBON_DB_URL    Postgres DSN               (db, self-hosted test instance only)

The backends themselves live in ``mfgr.carbon`` (owned by the Carbon module).
This file only locates them. If ``mfgr.carbon`` exposes ``get_backend(name, **cfg)``
that is used; otherwise the conventional module/class names are tried. For
``mock`` a small in-memory backend is used when the Carbon package has none,
so the demo always runs end to end.
"""

from __future__ import annotations

import importlib
import os
import uuid
from dataclasses import dataclass, field
from typing import Callable

from mfgr.carbon.base import CarbonBackend
from mfgr.model import (Characteristic, Draft, Operation, PartInput, ReleaseResult, ShopConfig,
                         approval_problems)

BACKENDS = ("mock", "db", "http")

_CANDIDATES = {
    "mock": [("mfgr.carbon.mock", "MockBackend"), ("mfgr.carbon.mock_backend", "MockBackend"),
             ("mfgr.carbon", "MockBackend")],
    "db": [("mfgr.carbon.db", "DbBackend"), ("mfgr.carbon.db_backend", "DbBackend"),
           ("mfgr.carbon", "DbBackend")],
    "http": [("mfgr.carbon.http", "HttpBackend"), ("mfgr.carbon.http_backend", "HttpBackend"),
             ("mfgr.carbon", "HttpBackend")],
}


@dataclass
class CarbonConfig:
    backend: str = "mock"
    api_url: str | None = None
    api_key: str | None = None
    db_url: str | None = None
    #: the Carbon web app (CARBON_APP_URL), for links to released parts
    app_url: str | None = None

    @classmethod
    def from_env(cls) -> "CarbonConfig":
        return cls(backend=os.environ.get("CARBON_BACKEND", "mock").strip().lower(),
                   api_url=os.environ.get("CARBON_API_URL") or None,
                   api_key=os.environ.get("CARBON_API_KEY") or None,
                   db_url=os.environ.get("CARBON_DB_URL") or os.environ.get("DATABASE_URL") or None,
                   app_url=(os.environ.get("CARBON_APP_URL") or "").strip().rstrip("/") or None)

    def public(self) -> dict:
        """Safe to show (never the key)."""
        return {"backend": self.backend, "api_url": self.api_url, "app_url": self.app_url,
                "api_key_set": bool(self.api_key), "db_url_set": bool(self.db_url)}

    def part_url(self, item_id: str | None) -> str | None:
        """Link to a released part in the Carbon web app, when its URL is configured."""
        return f"{self.app_url}/x/part/{item_id}" if self.app_url and item_id else None


def _construct(cls, cfg: CarbonConfig):
    kw = {"http": {"api_url": cfg.api_url, "api_key": cfg.api_key},
          "db": {"dsn": cfg.db_url}}.get(cfg.backend, {})
    for attempt in (kw, {k[4:] if k.startswith("api_") else k: v for k, v in kw.items()},
                    tuple(kw.values()), {}):
        try:
            return cls(*attempt) if isinstance(attempt, tuple) else cls(**attempt)
        except TypeError:
            continue
    return cls()


def make_backend(cfg: CarbonConfig) -> CarbonBackend:
    if cfg.backend not in BACKENDS:
        raise ValueError(f"CARBON_BACKEND must be one of {BACKENDS}, got {cfg.backend!r}")
    try:
        pkg = importlib.import_module("mfgr.carbon")
        factory = getattr(pkg, "get_backend", None)
        if callable(factory):
            return factory(cfg.backend, api_url=cfg.api_url, api_key=cfg.api_key, db_url=cfg.db_url)
    except ImportError:
        pass
    for mod_name, cls_name in _CANDIDATES[cfg.backend]:
        try:
            cls = getattr(importlib.import_module(mod_name), cls_name, None)
        except ImportError:
            continue
        if cls is not None:
            return _construct(cls, cfg)
    if cfg.backend == "mock":
        return InMemoryBackend()
    raise RuntimeError(f"Carbon backend {cfg.backend!r} is not available in this build")


def release_fn() -> Callable[[Draft, CarbonBackend], ReleaseResult]:
    """``mfgr.carbon.release`` if the Carbon module provides it, else the local sequence."""
    for mod_name in ("mfgr.carbon", "mfgr.carbon.release"):
        try:
            mod = importlib.import_module(mod_name)
        except ImportError:
            continue
        fn = getattr(mod, "release", None)
        if callable(fn):
            return fn
    return basic_release


def basic_release(draft: Draft, backend: CarbonBackend, shop: ShopConfig | None = None) -> ReleaseResult:
    """The release order from ``mfgr.carbon.base``: shop, item, draft method, operations,
    inspection plan, activate last, then read back."""
    problems = approval_problems(draft)
    if problems:  # no write without a real approval, on any backend
        return ReleaseResult(draft_id=draft.id, ok=False, error="approval: " + "; ".join(problems))
    calls = 0
    try:
        if shop is None:
            from mfgr.pipeline import load_shop

            shop = load_shop()
        wc_map = backend.ensure_shop(shop); calls += 1
        item_id = backend.upsert_part(draft.part); calls += 1
        mm_id = backend.draft_make_method(item_id); calls += 1
        ops = sorted(draft.routing.operations, key=lambda o: o.seq)
        op_ids = backend.replace_operations(mm_id, ops, wc_map); calls += 1
        plan_id = backend.replace_inspection_plan(item_id, draft.inspection.characteristics); calls += 1
        backend.activate(mm_id, plan_id); calls += 1
        back = backend.read_back(item_id); calls += 1
        diff = readback_diff(draft, back, wc_map)
        return ReleaseResult(draft_id=draft.id, ok=not diff, carbon_item_id=item_id,
                             carbon_make_method_id=mm_id, carbon_operation_ids=op_ids,
                             carbon_inspection_plan_id=plan_id, calls=calls, readback_diff=diff,
                             error="read-back differs from the draft" if diff else None)
    except Exception as e:  # noqa: BLE001 - reported in the job
        return ReleaseResult(draft_id=draft.id, ok=False, calls=calls, error=f"{type(e).__name__}: {e}")


def readback_diff(draft: Draft, back: dict, wc_map: dict[str, str] | None = None) -> list[str]:
    """Compare a read-back with the draft.

    The shared read-back shape (``make_method_id`` + Carbon ids, as HttpBackend, DbBackend
    and InMemoryBackend return it) is compared with the release diff in
    ``mfgr.carbon.release``. A bare ``{"operations": [...], "characteristics": [...]}`` in
    our own ids (test fakes) gets the simple comparison below.
    """
    if "make_method_id" in back:
        from mfgr.carbon.release import diff

        return diff(draft, back, wc_map or {})
    diff: list[str] = []
    ops = back.get("operations")
    if ops is not None:
        want = [(o.seq, o.work_center_id, round(o.setup_min, 4), round(o.run_min_per_part, 4),
                 round(o.machine_min_per_part, 4)) for o in sorted(draft.routing.operations, key=lambda o: o.seq)]
        got = [(o.get("seq"), o.get("work_center_id"), round(float(o.get("setup_min", 0)), 4),
                round(float(o.get("run_min_per_part", 0)), 4),
                round(float(o.get("machine_min_per_part", 0)), 4)) for o in ops]
        if want != got:
            diff.append(f"operations differ: want {want} got {got}")
    chars = back.get("characteristics")
    if chars is not None:
        want_c = sorted((c.id, round(c.nominal, 6), round(c.plus, 6), round(c.minus, 6))
                        for c in draft.inspection.characteristics)
        got_c = sorted((c.get("id"), round(float(c.get("nominal", 0)), 6), round(float(c.get("plus", 0)), 6),
                        round(float(c.get("minus", 0)), 6)) for c in chars)
        if want_c != got_c:
            diff.append(f"characteristics differ: want {want_c} got {got_c}")
    return diff


@dataclass
class InMemoryBackend(CarbonBackend):
    """Idempotent in-memory stand-in for Carbon (demo/tests when no mock is installed).

    ``read_back`` returns the shared shape (Carbon ids, minutes, Carbon sampling columns)
    that HttpBackend and DbBackend return, so ``mfgr.carbon.release`` treats all three alike.
    """

    items: dict[tuple[str, str], str] = field(default_factory=dict)
    methods: dict[str, dict] = field(default_factory=dict)
    plans: dict[str, dict] = field(default_factory=dict)
    kinds: dict[str, str] = field(default_factory=dict)  # Carbon work-center id -> our kind
    calls: list[str] = field(default_factory=list)

    def ensure_shop(self, shop: ShopConfig) -> dict[str, str]:
        self.calls.append("ensure_shop")
        out: dict[str, str] = {}
        for wc in shop.work_centers:
            out[wc.id] = f"wc_{wc.id}"
            out[f"process:{wc.process_id}"] = f"proc_{wc.process_id}"
            self.kinds[out[wc.id]] = wc.kind
        return out

    def upsert_part(self, part: PartInput) -> str:
        self.calls.append("upsert_part")
        key = (part.part_number, part.revision)
        return self.items.setdefault(key, "item_" + uuid.uuid5(uuid.NAMESPACE_URL, "|".join(key)).hex[:10])

    def draft_make_method(self, item_id: str) -> str:
        self.calls.append("draft_make_method")
        mm = f"mm_{item_id}"
        self.methods.setdefault(mm, {"item": item_id, "ops": [], "active": False})
        return mm

    def replace_operations(self, make_method_id: str, ops: list[Operation], wc_map: dict[str, str]) -> list[str]:
        from mfgr.carbon.db_backend import operation_type_for

        self.calls.append("replace_operations")
        rows = []
        for o in sorted(ops, key=lambda o: o.seq):
            wc = wc_map.get(o.work_center_id)
            rows.append({
                "id": f"{make_method_id}_op{o.seq}", "seq": o.seq, "work_center_id": wc,
                "process_id": wc_map.get(f"process:{o.process_id}"), "description": o.description,
                "operation_type": operation_type_for(self.kinds.get(wc or "", "")),
                "inspection_document_id": None, "setup_min": o.setup_min,
                "run_min_per_part": o.run_min_per_part, "machine_min_per_part": o.machine_min_per_part,
            })
        self.methods[make_method_id]["ops"] = rows
        return [r["id"] for r in rows]

    def replace_inspection_plan(self, item_id: str, chars: list[Characteristic]) -> str:
        from mfgr.carbon.http_backend import sampling_to_carbon

        self.calls.append("replace_inspection_plan")
        pid = f"ip_{item_id}"
        self.plans[pid] = {"item": item_id, "active": False, "chars": [
            {"id": c.id, "description": c.description, "nominal": c.nominal, "plus": c.plus,
             "minus": c.minus, "unit": c.unit, "gauge_type_id": f"gauge_{c.gauge}",
             "sampling": sampling_to_carbon(c.sampling)}
            for c in chars]}
        return pid

    def activate(self, make_method_id: str, inspection_plan_id: str) -> None:
        self.calls.append("activate")
        mm = self.methods[make_method_id]
        mm["active"] = True
        self.plans[inspection_plan_id]["active"] = True
        for r in mm["ops"]:
            if r["operation_type"] == "Inspection":
                r["inspection_document_id"] = inspection_plan_id

    def read_back(self, item_id: str) -> dict:
        self.calls.append("read_back")
        mm = self.methods.get(f"mm_{item_id}")
        plan = self.plans.get(f"ip_{item_id}")
        active_mm = mm is not None and mm["active"]
        active_plan = plan is not None and plan["active"]
        ops = [dict(r) for r in mm["ops"]] if active_mm else []
        return {
            "item_id": item_id,
            "make_method_id": f"mm_{item_id}" if active_mm else None,
            "make_method_version": 1 if active_mm else None,
            "operations": [{k: v for k, v in r.items() if k != "id"} for r in ops],
            "operation_ids": [r["id"] for r in ops],
            "inspection_plan_id": f"ip_{item_id}" if active_plan else None,
            "characteristics": sorted((dict(c) for c in plan["chars"]), key=lambda c: str(c["id"]))
            if active_plan else [],
        }
