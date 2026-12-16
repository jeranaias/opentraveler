"""Open-Core plugin discovery, protocol validation, and FastAPI router mounting.

Discovers optional external extensions from Python entry points under group
``mfgr.plugins`` using ``importlib.metadata.entry_points``. Core OpenTraveler
runs standalone with zero plugins installed; registered plugins are strictly
type- and schema-validated and fail closed when malformed.

Installing a package is not enough to activate it: an entry point loads only when its name
is listed in ``MFGR_PLUGINS`` (comma- or space-separated; empty or unset loads none), so a
transitive dependency cannot add code paths or HTTP routes on its own. API plugins must
expose an ``APIRouter``; it is mounted behind the same sign-in dependency as the core
routes. Whole FastAPI sub-apps are refused, because a mounted ASGI app bypasses that check.
"""

from __future__ import annotations

import importlib.metadata
import inspect
import logging
import math
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Collection, Literal, Mapping, Protocol, Sequence, runtime_checkable

log = logging.getLogger(__name__)

PLUGIN_ENTRY_POINT_GROUP = "mfgr.plugins"
PLUGIN_ALLOWLIST_ENV = "MFGR_PLUGINS"
_QUOTE_ATTRS = (
    "plugin_name",
    "plugin_version",
    "estimate_operation",
    "estimate_batch",
    "promotion_status",
)
_API_ATTRS = ("router", "api_router", "app", "get_router", "create_router", "create_app")
_NONNEG_SCALARS = {
    "p10", "p50", "p90", "setup_min", "run_min", "machine_min",
    "cycle_min", "cost", "per_part", "extended_cost",
}


class PluginError(RuntimeError):
    """Base error raised when plugin loading or execution fails closed."""


class PluginValidationError(PluginError):
    """Raised when a plugin or its prediction payload violates protocol/schema rules."""


@runtime_checkable
class MfgrQuotePluginProtocol(Protocol):
    """Protocol implemented by optional quote-band estimation plugins."""

    plugin_name: str
    plugin_version: str

    def estimate_operation(self, operation: Mapping[str, Any]) -> dict[str, Any]: ...

    def estimate_batch(self, operations: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]: ...

    def promotion_status(self) -> dict[str, Any]: ...


@dataclass(frozen=True)
class PluginDiagnostic:
    entry_point: str
    value: str
    kind: Literal["quote", "api", "quote+api", "unknown"]
    status: Literal["loaded", "rejected", "not_allowed"]
    plugin_name: str | None = None
    plugin_version: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class ApiPluginMount:
    entry_point: str
    kind: Literal["router", "app"]
    target: Any
    prefix: str | None = None
    plugin_name: str | None = None
    plugin_version: str | None = None


@dataclass
class PluginRegistry:
    quote_plugins: dict[str, MfgrQuotePluginProtocol] = field(default_factory=dict)
    entry_point_to_quote: dict[str, str] = field(default_factory=dict)
    api_mounts: list[ApiPluginMount] = field(default_factory=list)
    diagnostics: list[PluginDiagnostic] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)

    def status_summary(self) -> dict[str, Any]:
        """Return a JSON-safe summary of discovered plugins and load diagnostics."""
        quote_items = []
        for name in sorted(self.quote_plugins):
            plugin = self.quote_plugins[name]
            promo: dict[str, Any] | None = None
            promo_err: str | None = None
            try:
                promo = validate_promotion_status(plugin.promotion_status(), plugin_name=name)
            except Exception as exc:  # noqa: BLE001 - surface plugin error without crashing status endpoint
                promo_err = f"{type(exc).__name__}: {exc}"
            quote_items.append({
                "plugin_name": name,
                "plugin_version": plugin.plugin_version,
                "promotion_status": promo,
                "promotion_error": promo_err,
            })
        return {
            "group": PLUGIN_ENTRY_POINT_GROUP,
            "quote_plugins": quote_items,
            "api_mounts": [
                {
                    "entry_point": m.entry_point,
                    "kind": m.kind,
                    "prefix": m.prefix,
                    "plugin_name": m.plugin_name,
                    "plugin_version": m.plugin_version,
                }
                for m in self.api_mounts
            ],
            "errors": dict(sorted(self.errors.items())),
            "diagnostics": [
                {
                    "entry_point": d.entry_point,
                    "kind": d.kind,
                    "status": d.status,
                    "plugin_name": d.plugin_name,
                    "plugin_version": d.plugin_version,
                    "error": d.error,
                }
                for d in self.diagnostics
            ],
        }


def allowed_plugins(environ: Mapping[str, str] | None = None) -> frozenset[str]:
    """Entry-point names listed in ``MFGR_PLUGINS``; empty or unset means none."""
    raw = (os.environ if environ is None else environ).get(PLUGIN_ALLOWLIST_ENV, "") or ""
    return frozenset(n for n in raw.replace(",", " ").split() if n)


def _env_strict() -> bool:
    return os.environ.get("MFGR_PLUGINS_STRICT", "").strip().lower() in ("1", "true", "yes", "on")


def _assert_finite_mapping(obj: Any, *, path: str = "payload") -> None:
    if isinstance(obj, bool):
        return
    if isinstance(obj, float) and not math.isfinite(obj):
        raise PluginValidationError(f"non-finite float forbidden at {path}: {obj!r}")
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            _assert_finite_mapping(v, path=f"{path}.{k}")
    elif isinstance(obj, (list, tuple)):
        for idx, v in enumerate(obj):
            _assert_finite_mapping(v, path=f"{path}[{idx}]")


def _check_finite_number(val: Any, *, label: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise PluginValidationError(f"{label} must be a finite number, got {type(val).__name__}")
    f = float(val)
    if not math.isfinite(f):
        raise PluginValidationError(f"{label} must be finite, got {val!r}")
    if f < 0.0:
        raise PluginValidationError(f"{label} must be non-negative, got {f}")
    return f


def _validate_band_triple(p10: Any, p50: Any, p90: Any, *, label: str) -> None:
    v10 = _check_finite_number(p10, label=f"{label}.p10")
    v50 = _check_finite_number(p50, label=f"{label}.p50")
    v90 = _check_finite_number(p90, label=f"{label}.p90")
    if not (v10 <= v50 <= v90):
        raise PluginValidationError(
            f"{label} percentiles must satisfy p10 <= p50 <= p90, got ({v10}, {v50}, {v90})"
        )


def validate_quote_estimate(raw: Any, *, plugin_name: str = "<plugin>") -> dict[str, Any]:
    """Strictly validate one quote estimate payload returned by a plugin."""
    if not isinstance(raw, Mapping):
        raise PluginValidationError(
            f"plugin {plugin_name!r} must return a mapping, got {type(raw).__name__}"
        )
    _assert_finite_mapping(raw, path=plugin_name)
    out = dict(raw)
    band_count = 0

    for k in _NONNEG_SCALARS:
        if k in out and out[k] is not None:
            _check_finite_number(out[k], label=f"{plugin_name}.{k}")

    if any(k in out for k in ("p10", "p50", "p90")):
        for k in ("p10", "p50", "p90"):
            if k not in out:
                raise PluginValidationError(f"plugin {plugin_name!r} partial percentile band missing {k!r}")
        _validate_band_triple(out["p10"], out["p50"], out["p90"], label=plugin_name)
        band_count += 1

    prefixes: set[str] = set()
    for key in out:
        if isinstance(key, str) and key.endswith(("_p10", "_p50", "_p90")):
            prefixes.add(key[:-4])
    for pref in sorted(prefixes):
        keys = (f"{pref}_p10", f"{pref}_p50", f"{pref}_p90")
        for k in keys:
            if k not in out:
                raise PluginValidationError(f"plugin {plugin_name!r} partial band missing {k!r}")
        _validate_band_triple(out[keys[0]], out[keys[1]], out[keys[2]], label=f"{plugin_name}.{pref}")
        band_count += 1

    for key, val in out.items():
        if isinstance(val, Mapping) and any(k in val for k in ("p10", "p50", "p90")):
            for k in ("p10", "p50", "p90"):
                if k not in val:
                    raise PluginValidationError(f"plugin {plugin_name!r}.{key} missing {k!r}")
            _validate_band_triple(val["p10"], val["p50"], val["p90"], label=f"{plugin_name}.{key}")
            band_count += 1

    if band_count == 0:
        raise PluginValidationError(
            f"plugin {plugin_name!r} estimate missing required P10/P50/P90 band keys"
        )
    return out


def validate_promotion_status(raw: Any, *, plugin_name: str = "<plugin>") -> dict[str, Any]:
    """Validate ``promotion_status()`` returns a finite JSON-safe mapping."""
    if not isinstance(raw, Mapping):
        raise PluginValidationError(
            f"plugin {plugin_name!r}.promotion_status() must return a mapping, got {type(raw).__name__}"
        )
    _assert_finite_mapping(raw, path=f"{plugin_name}.promotion_status")
    return dict(raw)


def _check_callable_arity(fn: Any, min_positional: int, *, label: str) -> None:
    if not callable(fn):
        raise PluginValidationError(f"{label} must be callable")
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError) as exc:
        raise PluginValidationError(f"{label} signature could not be inspected: {exc}") from exc
    if min_positional == 0:
        try:
            sig.bind()
        except TypeError as exc:
            raise PluginValidationError(f"{label} must accept zero arguments: {exc}") from exc
        return
    positional = [
        p for p in sig.parameters.values()
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
    if not has_varargs and len(positional) < min_positional:
        raise PluginValidationError(f"{label} must accept at least {min_positional} positional argument(s)")


def validate_quote_plugin(plugin: Any, *, entry_point_name: str = "<plugin>") -> MfgrQuotePluginProtocol:
    """Strictly validate that ``plugin`` satisfies ``MfgrQuotePluginProtocol``."""
    if not isinstance(plugin, MfgrQuotePluginProtocol):
        missing = [a for a in _QUOTE_ATTRS if not hasattr(plugin, a)]
        raise PluginValidationError(
            f"entry point {entry_point_name!r} does not satisfy MfgrQuotePluginProtocol (missing {missing})"
        )
    pname = getattr(plugin, "plugin_name", None)
    if not isinstance(pname, str) or not pname.strip() or len(pname.strip()) > 64:
        raise PluginValidationError(
            f"entry point {entry_point_name!r} plugin_name must be a 1..64 char string, got {pname!r}"
        )
    pver = getattr(plugin, "plugin_version", None)
    if not isinstance(pver, str) or not pver.strip() or len(pver.strip()) > 64:
        raise PluginValidationError(
            f"entry point {entry_point_name!r} plugin_version must be a 1..64 char string, got {pver!r}"
        )
    _check_callable_arity(plugin.estimate_operation, 1, label=f"{pname}.estimate_operation")
    _check_callable_arity(plugin.estimate_batch, 1, label=f"{pname}.estimate_batch")
    _check_callable_arity(plugin.promotion_status, 0, label=f"{pname}.promotion_status")
    return plugin


def _fastapi_types() -> tuple[type, type]:
    from fastapi import APIRouter, FastAPI

    return APIRouter, FastAPI


def _accepts_single_arg(fn: Callable[..., Any]) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    required = [
        p for p in sig.parameters.values()
        if p.default is inspect.Parameter.empty
        and p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    return len(required) == 1


def _call_factory(fn: Callable[..., Any], *, service: Any) -> Any:
    if service is not None and _accepts_single_arg(fn):
        return fn(service)
    return fn()


def _materialize_entry_point(raw: Any, *, service: Any) -> Any:
    api_router_cls, fastapi_cls = _fastapi_types()
    if isinstance(raw, (api_router_cls, fastapi_cls)):
        return raw
    if inspect.isclass(raw):
        return _call_factory(raw, service=service)
    if callable(raw) and not any(hasattr(raw, attr) for attr in ("estimate_operation", "router", "api_router", "app")):
        return _call_factory(raw, service=service)
    return raw


def _refuse_sub_app(ep_name: str, where: str) -> None:
    raise PluginValidationError(
        f"entry point {ep_name!r}: {where} is a FastAPI sub-app; sub-apps are not mounted because they "
        "would bypass sign-in. Expose an APIRouter (router/api_router/get_router/create_router) instead"
    )


def _extract_api_mount(ep_name: str, obj: Any, *, service: Any) -> ApiPluginMount | None:
    api_router_cls, fastapi_cls = _fastapi_types()
    pname = getattr(obj, "plugin_name", None) if isinstance(getattr(obj, "plugin_name", None), str) else None
    pver = getattr(obj, "plugin_version", None) if isinstance(getattr(obj, "plugin_version", None), str) else None
    raw_prefix = getattr(obj, "mount_prefix", None) or getattr(obj, "prefix", None)
    if raw_prefix is not None and (not isinstance(raw_prefix, str) or not raw_prefix.startswith("/")):
        raise PluginValidationError(f"entry point {ep_name!r} invalid mount prefix: {raw_prefix!r}")

    if isinstance(obj, api_router_cls):
        return ApiPluginMount(
            entry_point=ep_name, kind="router", target=obj, prefix=obj.prefix or raw_prefix,
            plugin_name=pname, plugin_version=pver,
        )
    if isinstance(obj, fastapi_cls):
        _refuse_sub_app(ep_name, "the entry point")

    for attr in ("router", "api_router"):
        if hasattr(obj, attr):
            val = getattr(obj, attr)
            if not isinstance(val, api_router_cls):
                raise PluginValidationError(
                    f"entry point {ep_name!r}.{attr} must be an APIRouter, got {type(val).__name__}"
                )
            return ApiPluginMount(
                entry_point=ep_name, kind="router", target=val, prefix=val.prefix or raw_prefix,
                plugin_name=pname, plugin_version=pver,
            )

    if hasattr(obj, "app"):
        _refuse_sub_app(ep_name, ".app")

    for method in ("get_router", "create_router"):
        if hasattr(obj, method):
            fn = getattr(obj, method)
            if not callable(fn):
                raise PluginValidationError(f"entry point {ep_name!r}.{method} must be callable")
            val = _call_factory(fn, service=service)
            if not isinstance(val, api_router_cls):
                raise PluginValidationError(
                    f"entry point {ep_name!r}.{method}() must return an APIRouter, got {type(val).__name__}"
                )
            return ApiPluginMount(
                entry_point=ep_name, kind="router", target=val, prefix=val.prefix or raw_prefix,
                plugin_name=pname, plugin_version=pver,
            )

    if hasattr(obj, "create_app"):
        _refuse_sub_app(ep_name, ".create_app")

    return None


def _select_entry_points(group: str, entry_points_fn: Callable[..., Any] | None) -> list[Any]:
    fn = entry_points_fn or importlib.metadata.entry_points
    raw = fn(group=group)
    if isinstance(raw, Mapping):
        eps = list(raw.get(group, ()))
    else:
        eps = [ep for ep in raw if getattr(ep, "group", group) == group]
    return sorted(eps, key=lambda ep: (str(getattr(ep, "name", "")), str(getattr(ep, "value", ""))))


def discover_plugins(
    *,
    group: str = PLUGIN_ENTRY_POINT_GROUP,
    strict: bool | None = None,
    entry_points_fn: Callable[..., Any] | None = None,
    service: Any = None,
    allow: Collection[str] | None = None,
) -> PluginRegistry:
    """Discover and validate ``mfgr.plugins`` entry points.

    Only entry points named in ``allow`` (default: the ``MFGR_PLUGINS`` allowlist) are loaded;
    the rest are recorded as ``not_allowed`` and never imported.

    By default (``strict=False`` unless ``MFGR_PLUGINS_STRICT=1``), broken optional
    plugins fail closed: they are rejected, recorded in ``registry.errors``, and never
    registered as active quote estimators or mounted FastAPI routes.
    """
    eff_strict = _env_strict() if strict is None else bool(strict)
    allowed = allowed_plugins() if allow is None else frozenset(allow)
    reg = PluginRegistry()
    seen_ep_names: set[str] = set()

    for ep in _select_entry_points(group, entry_points_fn):
        ep_name = str(getattr(ep, "name", "") or "<unnamed>")
        ep_val = str(getattr(ep, "value", "") or "")
        if ep_name not in allowed:
            reg.diagnostics.append(
                PluginDiagnostic(
                    entry_point=ep_name,
                    value=ep_val,
                    kind="unknown",
                    status="not_allowed",
                    error=f"not listed in {PLUGIN_ALLOWLIST_ENV}",
                )
            )
            continue
        try:
            if ep_name in seen_ep_names:
                raise PluginValidationError(f"duplicate entry point name {ep_name!r} in group {group!r}")
            seen_ep_names.add(ep_name)

            loaded = ep.load()
            obj = _materialize_entry_point(loaded, service=service)

            api_mount = _extract_api_mount(ep_name, obj, service=service)
            is_quote_candidate = isinstance(obj, MfgrQuotePluginProtocol) or any(
                hasattr(obj, attr) for attr in _QUOTE_ATTRS
            )
            quote_plugin: MfgrQuotePluginProtocol | None = None
            if is_quote_candidate:
                quote_plugin = validate_quote_plugin(obj, entry_point_name=ep_name)
                if quote_plugin.plugin_name in reg.quote_plugins:
                    raise PluginValidationError(
                        f"duplicate quote plugin_name {quote_plugin.plugin_name!r} from {ep_name!r}"
                    )

            if quote_plugin is None and api_mount is None:
                raise PluginValidationError(
                    f"entry point {ep_name!r} implements neither MfgrQuotePluginProtocol nor a FastAPI router/app"
                )

            if quote_plugin is not None:
                reg.quote_plugins[quote_plugin.plugin_name] = quote_plugin
                reg.entry_point_to_quote[ep_name] = quote_plugin.plugin_name
            if api_mount is not None:
                reg.api_mounts.append(api_mount)

            kind: Literal["quote", "api", "quote+api"] = (
                "quote+api" if (quote_plugin is not None and api_mount is not None)
                else ("quote" if quote_plugin is not None else "api")
            )
            pname = quote_plugin.plugin_name if quote_plugin is not None else (api_mount.plugin_name if api_mount else None)
            pver = quote_plugin.plugin_version if quote_plugin is not None else (api_mount.plugin_version if api_mount else None)
            reg.diagnostics.append(
                PluginDiagnostic(
                    entry_point=ep_name,
                    value=ep_val,
                    kind=kind,
                    status="loaded",
                    plugin_name=pname,
                    plugin_version=pver,
                )
            )
        except Exception as exc:  # noqa: BLE001 - fail closed: quarantine broken plugin and optionally raise
            err = f"{type(exc).__name__}: {exc}"
            log.warning("mfgr plugin %r (%s) rejected: %s", ep_name, ep_val, err)
            reg.errors[ep_name] = err
            reg.diagnostics.append(
                PluginDiagnostic(
                    entry_point=ep_name,
                    value=ep_val,
                    kind="unknown",
                    status="rejected",
                    error=err,
                )
            )
            if eff_strict:
                if isinstance(exc, PluginError):
                    raise
                raise PluginError(f"plugin {ep_name!r} failed to load: {err}") from exc

    return reg


def get_quote_plugin(
    name: str | None = None,
    *,
    strict: bool | None = None,
    registry: PluginRegistry | None = None,
) -> MfgrQuotePluginProtocol | None:
    """Return a validated quote plugin if installed, or ``None`` for standalone mode.

    Broken plugins never pass discovery; requesting a broken plugin by name or passing
    ``strict=True`` raises ``PluginError`` fail-closed.
    """
    eff_strict = _env_strict() if strict is None else bool(strict)
    reg = registry if registry is not None else discover_plugins(strict=eff_strict)
    target = name if name is not None else (os.environ.get("MFGR_QUOTE_PLUGIN") or "").strip() or None

    if target is not None:
        if target in reg.errors:
            raise PluginError(f"plugin {target!r} failed validation: {reg.errors[target]}")
        if target in reg.quote_plugins:
            return reg.quote_plugins[target]
        mapped = reg.entry_point_to_quote.get(target)
        if mapped and mapped in reg.quote_plugins:
            return reg.quote_plugins[mapped]
        if eff_strict:
            raise PluginError(f"requested quote plugin {target!r} is not installed")
        return None

    if eff_strict and reg.errors:
        first_err = next(iter(reg.errors.items()))
        raise PluginError(f"broken plugin registered ({first_err[0]}): {first_err[1]}")
    if not reg.quote_plugins:
        return None
    first_key = sorted(reg.quote_plugins)[0]
    return reg.quote_plugins[first_key]


def mount_plugin_routers(
    app: Any,
    registry: PluginRegistry | None = None,
    *,
    service: Any = None,
    strict: bool | None = None,
    dependencies: Sequence[Any] = (),
) -> list[str]:
    """Mount validated plugin routers onto ``app``, each behind ``dependencies``.

    ``create_app`` passes the core sign-in dependency, so a plugin route answers only the
    requests a core route would. Anything that is not an APIRouter is refused.
    """
    reg = registry if registry is not None else discover_plugins(strict=strict, service=service)
    mounted: list[str] = []
    deps = list(dependencies)
    for mount in reg.api_mounts:
        if mount.kind != "router":
            raise PluginError(f"plugin {mount.entry_point!r}: only APIRouter plugins are mounted, got {mount.kind!r}")
        prefix = str(getattr(mount.target, "prefix", "") or "")
        app.include_router(mount.target, dependencies=deps)
        if not prefix.startswith("/api"):
            app.include_router(mount.target, prefix="/api", include_in_schema=False, dependencies=deps)
        mounted.append(mount.entry_point)
    return mounted
