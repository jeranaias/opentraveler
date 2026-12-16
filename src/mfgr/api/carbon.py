"""Pick the Carbon backend from config and run a release through it.

Config (env):
  CARBON_BACKEND   mock | db | http          (default: mock)
  CARBON_API_URL   base URL of the Carbon API (http)
  CARBON_API_KEY   ``crbn_...`` key           (http)
  CARBON_DB_URL    Postgres DSN               (db, self-hosted test instance only)
  CARBON_APP_URL   web address of the Carbon ERP, for links to released records
                   (optional; http defaults to CARBON_API_URL)

The backends themselves live in ``mfgr.carbon`` (owned by the Carbon module).
This file only locates them. If ``mfgr.carbon`` exposes ``get_backend(name, **cfg)``
that is used; otherwise the conventional module/class names are tried. For
``mock`` a small in-memory backend is used when the Carbon package has none,
so the demo always runs end to end.
"""

from __future__ import annotations

import importlib
import inspect
import logging
import os
import re
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator
from urllib.parse import urlsplit, urlunsplit

from mfgr.carbon.base import CarbonBackend
from mfgr.model import (Characteristic, Draft, Operation, PartInput, ReleaseResult, ShopConfig,
                         approval_problems)

log = logging.getLogger(__name__)

BACKENDS = ("mock", "db", "http")

_CANDIDATES = {
    "mock": [("mfgr.carbon.mock", "MockBackend"), ("mfgr.carbon.mock_backend", "MockBackend"),
             ("mfgr.carbon", "MockBackend")],
    "db": [("mfgr.carbon.db", "DbBackend"), ("mfgr.carbon.db_backend", "DbBackend"),
           ("mfgr.carbon", "DbBackend")],
    "http": [("mfgr.carbon.http", "HttpBackend"), ("mfgr.carbon.http_backend", "HttpBackend"),
             ("mfgr.carbon", "HttpBackend")],
}


def redact_url(url: str | None) -> str | None:
    """``scheme://host[:port]/path`` with any user, password, query and fragment removed."""
    if not url:
        return None
    try:
        u = urlsplit(url.strip())
        host = u.hostname or ""
        port = u.port
    except ValueError:
        return "(unparseable URL)"
    if not u.scheme or not host:
        return "(unparseable URL)"
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port else host
    return urlunsplit((u.scheme, netloc, u.path.rstrip("/"), "", ""))


def redact_dsn(dsn: str | None) -> str | None:
    """A Postgres DSN without user or password: ``postgresql://host:port/db``. Works for URL
    DSNs and ``key=value`` DSNs."""
    if not dsn:
        return None
    dsn = dsn.strip()
    if "://" in dsn:
        return redact_url(dsn)
    kv = dict(re.findall(r"(\w+)\s*=\s*('[^']*'|\S+)", dsn))
    kv = {k: v.strip("'") for k, v in kv.items()}
    if not kv.get("host"):
        return "(unparseable DSN)"
    port = f":{kv['port']}" if kv.get("port") else ""
    return f"postgresql://{kv['host']}{port}/{kv.get('dbname', '')}".rstrip("/")


_URL_IN_TEXT_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^\s\"'<>]+)")
_KV_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|api[_-]?key|service[_-]?key|secret|token)\s*([:=])\s*('[^']*'|\"[^\"]*\"|[^\s,;)\]}]+)"
)
_KV_USER_RE = re.compile(r"(?i)\b(user)\s*(=)\s*('[^']*'|\"[^\"]*\"|[^\s,;)\]}]+)(?=\s+(?:password|host|dbname|port)\b)")
_CRBN_KEY_RE = re.compile(r"\bcrbn_[A-Za-z0-9._-]+\b")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")


def redact_error(text: str | None, cfg: CarbonConfig | None = None) -> str:
    """Scrub embedded credentials, DSN passwords, URL query strings, and API keys from error text."""
    if not text:
        return ""
    out = str(text)
    if cfg is not None:
        for secret in (cfg.api_key, cfg.db_url):
            if secret:
                out = out.replace(secret, "[redacted]")
        if cfg.api_url:
            clean_api = redact_url(cfg.api_url)
            if clean_api and cfg.api_url != clean_api:
                out = out.replace(cfg.api_url, clean_api)
    out = _BEARER_RE.sub("Bearer [redacted]", out)
    out = _CRBN_KEY_RE.sub("[redacted]", out)

    def _scrub_url(m: re.Match[str]) -> str:
        raw = m.group(1)
        trimmed = raw.rstrip(".,;)")
        suffix = raw[len(trimmed):]
        return (redact_url(trimmed) or "[redacted]") + suffix

    out = _URL_IN_TEXT_RE.sub(_scrub_url, out)
    out = _KV_SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted]", out)
    out = _KV_USER_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted]", out)
    return out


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
        """Safe to show (never the key, never credentials in a URL)."""
        return {"backend": self.backend, "api_url": redact_url(self.api_url), "app_url": redact_url(self.app_url),
                "api_key_set": bool(self.api_key), "db_url_set": bool(self.db_url)}

    def part_url(self, item_id: str | None) -> str | None:
        """Link to a released part in the Carbon web app, when its URL is configured."""
        base = redact_url(self.app_url)
        return f"{base}/x/part/{item_id}" if base and item_id else None

    def instance(self) -> str | None:
        """Which Carbon this config points at, with credentials removed."""
        if self.backend == "http":
            return redact_url(self.api_url)
        if self.backend == "db":
            return redact_dsn(self.db_url)
        return None

    def web_url(self) -> str | None:
        """Base address of the Carbon web app for links (no credentials), or None."""
        if self.app_url:
            return redact_url(self.app_url)
        return redact_url(self.api_url) if self.backend == "http" else None

    def target(self) -> dict:
        """Recorded on every release job: where the release went."""
        return {"backend": self.backend, "instance": self.instance(), "app_url": self.web_url()}


def _construct(cls, cfg: CarbonConfig):
    param_map: dict[str, Any] = {
        "http": {
            "base_url": cfg.api_url, "api_url": cfg.api_url, "url": cfg.api_url,
            "api_key": cfg.api_key, "key": cfg.api_key, "token": cfg.api_key,
        },
        "db": {
            "dsn": cfg.db_url, "db_url": cfg.db_url, "url": cfg.db_url,
        },
    }.get(cfg.backend, {})
    sig = inspect.signature(cls)
    kwargs: dict[str, Any] = {}
    missing: list[str] = []
    has_named = False
    has_var_kw = False
    for name, param in sig.parameters.items():
        if param.kind == inspect.Parameter.VAR_POSITIONAL:
            continue
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            has_var_kw = True
            continue
        has_named = True
        if name in param_map:
            val = param_map[name]
            blank = val is None or (isinstance(val, str) and not val.strip())
            if blank and param.default is inspect.Parameter.empty:
                missing.append(name)
            elif val is not None:
                kwargs[name] = val
        elif param.default is inspect.Parameter.empty:
            missing.append(name)
    if missing:
        raise ValueError(
            f"cannot construct {cls.__name__} for backend {cfg.backend!r}: "
            f"missing required parameter(s) {', '.join(missing)}"
        )
    if not has_named and has_var_kw:
        fallback_kw = {
            "http": {"api_url": cfg.api_url, "api_key": cfg.api_key},
            "db": {"dsn": cfg.db_url},
        }.get(cfg.backend, {})
        return cls(**{k: v for k, v in fallback_kw.items() if v is not None})
    bound = sig.bind(**kwargs)
    return cls(*bound.args, **bound.kwargs)


def make_backend(cfg: CarbonConfig) -> CarbonBackend:
    if cfg.backend not in BACKENDS:
        raise ValueError(f"CARBON_BACKEND must be one of {BACKENDS}, got {cfg.backend!r}")
    try:
        pkg = importlib.import_module("mfgr.carbon")
        factory = getattr(pkg, "get_backend", None)
        if callable(factory):
            return factory(cfg.backend, api_url=cfg.api_url, api_key=cfg.api_key, db_url=cfg.db_url)
    except ImportError as exc:
        log.info("mfgr.carbon not importable (%s): using the built-in backends", exc)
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


@contextmanager
def open_backend(cfg: CarbonConfig, factory: Callable[[CarbonConfig], CarbonBackend] | None = None) -> Iterator[CarbonBackend]:
    """Open a Carbon backend for one operation and always close it on exit if supported."""
    backend = (factory or make_backend)(cfg)
    try:
        yield backend
    finally:
        close = getattr(backend, "close", None)
        if callable(close):
            close()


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


def _rollback_activation(backend: CarbonBackend, mm_id: str | None, plan_id: str | None) -> tuple[bool, int, list[str]]:
    """Best-effort compensating deactivation when read-back mismatches or fails after activate()."""
    if not mm_id and not plan_id:
        return False, 0, []
    for meth in ("deactivate", "rollback"):
        fn = getattr(backend, meth, None)
        if not callable(fn):
            continue
        try:
            try:
                fn(mm_id, plan_id)
            except TypeError:
                fn(mm_id)
            return True, 1, [f"rollback_performed: {meth}({mm_id}, {plan_id}) after read-back failure"]
        except Exception as exc:  # noqa: BLE001 - report rollback failure without masking primary error
            log.exception("Carbon %s(%s, %s) failed during rollback", meth, mm_id, plan_id)
            return False, 0, [f"rollback_failed: {redact_error(f'{type(exc).__name__}: {exc}')}"]
    return False, 0, ["rollback_unavailable: backend has no deactivate/rollback method; verify Carbon active state"]


def basic_release(draft: Draft, backend: CarbonBackend, shop: ShopConfig | None = None) -> ReleaseResult:
    """The release order from ``mfgr.carbon.base``: shop, item, draft method, operations,
    inspection plan, activate last, then read back (deactivating on read-back mismatch)."""
    problems = approval_problems(draft)
    if problems:  # no write without a real approval, on any backend
        return ReleaseResult(draft_id=draft.id, ok=False, error="approval: " + "; ".join(problems))
    calls = 0
    item_id: str | None = None
    mm_id: str | None = None
    plan_id: str | None = None
    activated = False
    warnings: list[str] = []
    try:
        if shop is None:
            from mfgr.pipeline import load_shop

            shop = load_shop()
        ctx = getattr(backend, "set_release_context", None)
        has_custom_ctx = (
            "set_release_context" in getattr(backend, "__dict__", {})
            or getattr(type(backend), "set_release_context", None) is not CarbonBackend.set_release_context
        )
        if callable(ctx) and has_custom_ctx:  # labels (balloon numbers) and the floor view come from the draft
            try:
                ctx(draft_id=draft.id, draft=draft, shop=shop)
            except NotImplementedError:
                log.debug("backend %s does not implement set_release_context", type(backend).__name__)
        wc_map = backend.ensure_shop(shop); calls += 1
        item_id = backend.upsert_part(draft.part); calls += 1
        mm_id = backend.draft_make_method(item_id); calls += 1
        ops = sorted(draft.routing.operations, key=lambda o: o.seq)
        op_ids = backend.replace_operations(mm_id, ops, wc_map); calls += 1
        plan_id = backend.replace_inspection_plan(item_id, draft.inspection.characteristics); calls += 1
        backend.activate(mm_id, plan_id); calls += 1
        activated = True
        back = backend.read_back(item_id); calls += 1
        diff = readback_diff(draft, back, wc_map)
        if diff:
            rolled_back, rb_calls, rb_notes = _rollback_activation(backend, mm_id, plan_id)
            calls += rb_calls
            warnings.extend(rb_notes)
            return ReleaseResult(
                draft_id=draft.id,
                ok=False,
                carbon_item_id=item_id,
                carbon_make_method_id=None if rolled_back else mm_id,
                carbon_operation_ids=[] if rolled_back else op_ids,
                carbon_inspection_plan_id=None if rolled_back else plan_id,
                calls=calls,
                readback_diff=diff,
                warnings=warnings,
                error="read-back differs from the draft (rollback performed)"
                if rolled_back
                else "read-back differs from the draft",
            )
        return ReleaseResult(draft_id=draft.id, ok=True, carbon_item_id=item_id,
                             carbon_make_method_id=mm_id, carbon_operation_ids=op_ids,
                             carbon_inspection_plan_id=plan_id, calls=calls, readback_diff=[], warnings=warnings)
    except Exception as e:  # noqa: BLE001 - reported in the job (redacted)
        log.exception("Carbon release failed for draft %s", draft.id)
        if activated:
            _rb_ok, rb_calls, rb_notes = _rollback_activation(backend, mm_id, plan_id)
            calls += rb_calls
            warnings.extend(rb_notes)
        return ReleaseResult(draft_id=draft.id, ok=False, carbon_item_id=item_id, calls=calls,
                             warnings=warnings, error=redact_error(f"{type(e).__name__}: {e}"))


def _num_or_none(row: dict, key: str, digits: int) -> Any:
    val = row.get(key)
    if val is None:
        return None
    try:
        return round(float(val), digits)
    except (TypeError, ValueError):
        return val


_KIND_TO_OPERATION_TYPE = {
    "outside": "Outside Processing",
    "inspect": "Inspection",
    "cmm": "Inspection",
}


def _operation_type_for(kind: str) -> str:
    return _KIND_TO_OPERATION_TYPE.get(kind, "Process")


def _sampling_to_carbon(rule) -> dict[str, Any]:
    """Map SamplingRule onto Carbon columns without importing HTTP/DB driver modules."""
    blank: dict[str, Any] = {
        "samplingPlanType": None, "samplingSampleSize": None, "samplingPercentage": None,
        "samplingAql": None, "samplingInspectionLevel": None, "samplingSeverity": None,
    }
    if rule.kind == "all":
        return {**blank, "samplingPlanType": "All"}
    if rule.kind == "first_last":
        return {**blank, "samplingPlanType": "First", "samplingSampleSize": rule.n or 2}
    if rule.kind == "every_n":
        n = rule.n or 1
        return {**blank, "samplingPlanType": "Percentage", "samplingPercentage": round(100.0 / max(n, 1), 6)}
    if rule.kind == "aql":
        if not rule.aql:
            raise ValueError("sampling rule 'aql' needs an aql value")
        return {**blank, "samplingPlanType": "AQL", "samplingAql": rule.aql,
                "samplingInspectionLevel": "II", "samplingSeverity": "Normal"}
    raise ValueError(f"unknown sampling rule {rule.kind!r}")


def _item_key(part_number: str, revision: Any) -> tuple[str, str]:
    pn = str(part_number or "").strip()
    rev = "" if revision is None else str(revision).strip()
    return (pn, rev or "A")


def readback_diff(draft: Draft, back: dict, wc_map: dict[str, str] | None = None) -> list[str]:
    """Compare a read-back with the draft.

    The shared read-back shape (``make_method_id`` + Carbon ids, as HttpBackend, DbBackend
    and InMemoryBackend return it) is compared with the release diff in
    ``mfgr.carbon.release``. A bare ``{"operations": [...], "characteristics": [...]}`` in
    our own ids or mapped ``wc_map`` ids gets the comparison below.
    """
    if "make_method_id" in back:
        from mfgr.carbon.release import diff

        return diff(draft, back, wc_map or {})
    diff: list[str] = []
    ops = back.get("operations")
    if ops is not None:
        local_ids = {o.work_center_id for o in draft.routing.operations}
        got_ids = {o.get("work_center_id") for o in ops}
        mapped_vals = set((wc_map or {}).values())
        use_mapped = bool(wc_map) and bool(got_ids & mapped_vals) and not (got_ids <= local_ids)
        want = [
            (
                o.seq,
                wc_map.get(o.work_center_id, o.work_center_id) if (wc_map and use_mapped) else o.work_center_id,
                round(o.setup_min, 4),
                round(o.run_min_per_part, 4),
                round(o.machine_min_per_part, 4),
            )
            for o in sorted(draft.routing.operations, key=lambda o: o.seq)
        ]
        got = [
            (o.get("seq"), o.get("work_center_id"), _num_or_none(o, "setup_min", 4),
             _num_or_none(o, "run_min_per_part", 4), _num_or_none(o, "machine_min_per_part", 4))
            for o in ops
        ]
        if want != got:
            diff.append(f"operations differ: want {want} got {got}")
    chars = back.get("characteristics")
    if chars is not None:
        want_c = sorted((c.id, round(c.nominal, 6), round(c.plus, 6), round(c.minus, 6))
                        for c in draft.inspection.characteristics)
        got_c = sorted(
            (str(c.get("id") or ""), _num_or_none(c, "nominal", 6),
             _num_or_none(c, "plus", 6), _num_or_none(c, "minus", 6))
            for c in chars
        )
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
    draft: Draft | None = None  # the draft being released (release context)
    item_rows: dict[str, dict] = field(default_factory=dict)  # item id -> type, replenishment, unit

    def close(self) -> None:
        """No-op close matching DbBackend and HttpBackend."""

    def __enter__(self) -> InMemoryBackend:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def set_release_context(self, *, draft: Draft | None = None, **_: object) -> None:
        if draft is not None:
            self.draft = draft

    def ensure_shop(self, shop: ShopConfig) -> dict[str, str]:
        self.calls.append("ensure_shop")
        out: dict[str, str] = {}
        for wc in shop.work_centers:
            out[wc.id] = f"wc_{wc.id}"
            out[f"process:{wc.process_id}"] = f"proc_{wc.process_id}"
            self.kinds[out[wc.id]] = wc.kind
        return out

    def _upsert_item_key(self, part_number: str, revision: Any) -> tuple[tuple[str, str], str]:
        key = _item_key(part_number, revision)
        iid = self.items.setdefault(key, "item_" + uuid.uuid5(uuid.NAMESPACE_URL, "|".join(key)).hex[:10])
        return key, iid

    def upsert_part(self, part: PartInput) -> str:
        self.calls.append("upsert_part")
        _key, iid = self._upsert_item_key(part.part_number, part.revision)
        return iid

    def draft_make_method(self, item_id: str) -> str:
        self.calls.append("draft_make_method")
        mm = f"mm_{item_id}"
        self.methods.setdefault(mm, {"item": item_id, "ops": [], "active": False})
        return mm

    def replace_operations(self, make_method_id: str, ops: list[Operation], wc_map: dict[str, str]) -> list[str]:
        self.calls.append("replace_operations")
        rows = []
        for o in sorted(ops, key=lambda o: o.seq):
            wc = wc_map.get(o.work_center_id)
            rows.append({
                "id": f"{make_method_id}_op{o.seq}", "seq": o.seq, "work_center_id": wc,
                "process_id": wc_map.get(f"process:{o.process_id}"), "description": o.description,
                "operation_type": _operation_type_for(self.kinds.get(wc or "", "")),
                "inspection_document_id": None, "setup_min": o.setup_min,
                "run_min_per_part": o.run_min_per_part, "machine_min_per_part": o.machine_min_per_part,
            })
        self.methods[make_method_id]["ops"] = rows
        return [r["id"] for r in rows]

    def replace_inspection_plan(self, item_id: str, chars: list[Characteristic]) -> str:
        self.calls.append("replace_inspection_plan")
        pid = f"ip_{item_id}"
        from mfgr.carbon.floor import char_labels, feature_description, feature_type

        labels = char_labels(self.draft) if self.draft is not None else {}
        self.plans[pid] = {"item": item_id, "active": False, "chars": [
            {"id": labels.get(c.id, c.id), "description": feature_description(c), "type": feature_type(c),
             "nominal": c.nominal, "plus": c.plus,
             "minus": c.minus, "unit": c.unit, "gauge_type_id": f"gauge_{c.gauge}",
             "sampling": _sampling_to_carbon(c.sampling)}
            for c in chars]}
        return pid

    def activate(self, make_method_id: str, inspection_plan_id: str | None) -> None:
        self.calls.append("activate")
        mm = self.methods[make_method_id]
        mm["active"] = True
        if inspection_plan_id is not None:
            self.plans[inspection_plan_id]["active"] = True
        for r in mm["ops"]:
            if r["operation_type"] == "Inspection":
                r["inspection_document_id"] = inspection_plan_id

    def deactivate(self, make_method_id: str, inspection_plan_id: str | None = None) -> None:
        """Compensating deactivation for rollback after a failed read-back."""
        self.calls.append("deactivate")
        mm = self.methods.get(make_method_id)
        if mm is not None:
            mm["active"] = False
            for r in mm.get("ops", []):
                r["inspection_document_id"] = None
        if inspection_plan_id is not None and inspection_plan_id in self.plans:
            self.plans[inspection_plan_id]["active"] = False

    # ---- assemblies ----

    def upsert_item(self, item: dict) -> str:
        self.calls.append("upsert_item")
        key, iid = self._upsert_item_key(item["part_number"], item.get("revision"))
        self.item_rows[iid] = {"part_number": key[0], "revision": key[1], "type": item.get("type", "Part"),
                               "replenishment": item.get("replenishment", "Make"), "unit": item.get("unit", "ea"),
                               "description": item.get("description", "")}
        return iid

    def replace_bom(self, make_method_id: str, lines: list[dict]) -> list[str]:
        self.calls.append("replace_bom")
        rows = [{"id": f"{make_method_id}_m{i}", **{k: ln.get(k) for k in ("item_id", "quantity", "unit",
                                                                           "method_type", "operation_seq", "find")}}
                for i, ln in enumerate(lines, start=1)]
        self.methods[make_method_id]["materials"] = rows
        return [r["id"] for r in rows]

    def replace_op_tools(self, make_method_id: str, tools: dict[int, list[str]]) -> None:
        self.calls.append("replace_op_tools")
        self.methods[make_method_id]["tools"] = {int(k): sorted(v) for k, v in tools.items() if v}

    def read_back_bom(self, item_id: str) -> dict:
        self.calls.append("read_back_bom")
        mm = self.methods.get(f"mm_{item_id}")
        if mm is None or not mm["active"]:
            return {"materials": [], "tools": {}, "items": {}}
        mats = [{k: v for k, v in r.items() if k != "id"} for r in mm.get("materials", [])]
        return {"materials": mats, "tools": dict(mm.get("tools", {})),
                "items": {r["item_id"]: self.item_rows.get(r["item_id"]) for r in mats}}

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
