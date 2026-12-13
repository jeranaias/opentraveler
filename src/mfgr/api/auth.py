"""Who is acting, and what they may do.

Two modes, chosen by configuration (environment):

``MFGR_AUTH_HEADER`` set (e.g. ``X-Forwarded-User``) - **proxy mode**.
    A reverse proxy in front of the API signs people in (SSO, OIDC, mTLS...) and
    sets this header to the verified user name. The API trusts it and nothing the
    client puts in a request body. A request without the header gets 401. The
    proxy must strip any copy of the header that arrives from the client.

    Roles come from, in order:
      * ``MFGR_AUTH_ROLES_HEADER`` (e.g. ``X-Forwarded-Groups``), a comma or space
        separated group list set by the proxy; ``MFGR_ROLE_REVIEWER_GROUP`` and
        ``MFGR_ROLE_APPROVER_GROUP`` name the groups (default ``reviewer``,
        ``approver``);
      * ``MFGR_AUTH_ROLES``, a static map ``alice=approver,bob=reviewer`` or the
        path of a JSON file ``{"alice": ["approver"], ...}``;
      * otherwise every signed-in user is a reviewer and nobody is an approver.

    ``MFGR_AUTH_PROXY_SECRET`` (optional): the proxy must also send it in
    ``X-Proxy-Secret``; requests without it get 401, so a client that reaches the
    API around the proxy cannot claim an identity.

``MFGR_AUTH_HEADER`` unset - **local mode** (single user, development).
    No sign-in. The acting name is whatever the client sends (``X-User`` header or
    the ``user`` field) and that person holds every role. The UI and ``GET /me``
    label this clearly, and every audit row records the mode it was written in.

Roles: ``reviewer`` may edit, confirm, answer questions and upload; ``approver``
may also approve and release. Approver implies reviewer.

Tests and embedders can still install their own authenticator:

    auth.set_authenticator(fn)   # (request) -> Identity | str | None
"""

from __future__ import annotations

import json
import os
import re
import threading
import warnings
from dataclasses import dataclass, field
from hmac import compare_digest
from pathlib import Path
from typing import Callable

from fastapi import HTTPException, Request

REVIEWER = "reviewer"
APPROVER = "approver"
ROLES = (REVIEWER, APPROVER)

LOCAL_LABEL = "Local mode: no sign-in. Every action is recorded under the name you type."


@dataclass(frozen=True)
class Identity:
    user: str | None
    roles: frozenset[str] = field(default_factory=frozenset)
    mode: str = "local"  # "local" | "proxy" | "custom"

    def has(self, role: str) -> bool:
        return role in self.roles

    def public(self) -> dict:
        return {"user": self.user, "roles": sorted(self.roles), "mode": self.mode,
                "label": LOCAL_LABEL if self.mode == "local" else None}

    def stamp(self) -> dict:
        """What the audit log keeps about how this identity was established."""
        return {"mode": self.mode, "roles": sorted(self.roles)}


def _with_implied(roles: set[str]) -> frozenset[str]:
    roles = {r for r in roles if r in ROLES}
    if APPROVER in roles:
        roles.add(REVIEWER)
    return frozenset(roles)


@dataclass
class AuthConfig:
    header: str | None = None
    roles_header: str | None = None
    reviewer_group: str = REVIEWER
    approver_group: str = APPROVER
    static_roles: dict[str, frozenset[str]] = field(default_factory=dict)
    proxy_secret: str | None = None

    @property
    def mode(self) -> str:
        return "proxy" if self.header else "local"

    @classmethod
    def from_env(cls, env: dict | None = None) -> "AuthConfig":
        e = os.environ if env is None else env
        return cls(header=(e.get("MFGR_AUTH_HEADER") or "").strip() or None,
                   roles_header=(e.get("MFGR_AUTH_ROLES_HEADER") or "").strip() or None,
                   reviewer_group=(e.get("MFGR_ROLE_REVIEWER_GROUP") or "").strip() or REVIEWER,
                   approver_group=(e.get("MFGR_ROLE_APPROVER_GROUP") or "").strip() or APPROVER,
                   static_roles=parse_roles(e.get("MFGR_AUTH_ROLES") or ""),
                   proxy_secret=(e.get("MFGR_AUTH_PROXY_SECRET") or "").strip() or None)


def parse_roles(spec: str) -> dict[str, frozenset[str]]:
    """``alice=approver,bob=reviewer`` (``+`` joins several roles) or a JSON file path."""
    spec = spec.strip()
    if not spec:
        return {}
    raw: dict[str, list[str]] = {}
    p = Path(spec)
    if spec.endswith(".json") or (p.suffix and p.is_file()):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
            raise ValueError(f"cannot parse role file {spec!r}: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"role file {spec!r} must contain a JSON object, got {type(data).__name__}")
        for k, v in data.items():
            if isinstance(v, str):
                raw[k] = [v]
            elif isinstance(v, (list, tuple)) and all(isinstance(item, str) for item in v):
                raw[k] = list(v)
            else:
                raise ValueError(
                    f"role file {spec!r}: value for {k!r} must be a string or list of strings, "
                    f"got {type(v).__name__}"
                )
    else:
        for item in re.split(r"[,;\s]+", spec):
            if "=" in item:
                user, roles = item.split("=", 1)
                raw[user.strip()] = [r.strip() for r in roles.split("+")]
    return {u: _with_implied(set(r)) for u, r in raw.items() if u}


def identity_from_headers(headers, cfg: AuthConfig) -> Identity:
    """Proxy mode: the verified identity in the headers, or 401."""
    if cfg.proxy_secret:
        provided = (headers.get("x-proxy-secret") or "").encode("utf-8")
        expected = cfg.proxy_secret.encode("utf-8")
        if not compare_digest(provided, expected):
            raise HTTPException(401, "request did not come through the sign-in proxy")
    user = (headers.get(cfg.header) or "").strip()
    if not user:
        raise HTTPException(401, f"not signed in (no {cfg.header} header from the proxy)")
    roles: set[str] = set()
    if cfg.roles_header and headers.get(cfg.roles_header) is not None:
        groups = {g for g in re.split(r"[,\s]+", headers.get(cfg.roles_header) or "") if g}
        if cfg.reviewer_group in groups:
            roles.add(REVIEWER)
        if cfg.approver_group in groups:
            roles.add(APPROVER)
    if not roles:
        if user in cfg.static_roles:
            roles |= cfg.static_roles[user]
        else:
            roles.add(REVIEWER)
    return Identity(user=user, roles=_with_implied(roles), mode="proxy")


Authenticator = Callable[[Request], "Identity | str | None"]

_config: AuthConfig | None = None
_config_lock = threading.Lock()
_authenticator: Authenticator | None = None


def config() -> AuthConfig:
    global _config
    if _config is None:
        with _config_lock:
            if _config is None:
                _config = AuthConfig.from_env()
                if _config.mode == "local":
                    warnings.warn(
                        "OpenTraveler auth is running in LOCAL MODE: no sign-in required, "
                        "every caller receives all roles. Set MFGR_AUTH_HEADER to enable "
                        "proxy-based authentication.",
                        stacklevel=2,
                    )
    return _config


def configure(cfg: AuthConfig | None) -> None:
    """Replace the configuration (``None`` re-reads the environment on next use)."""
    global _config
    with _config_lock:
        _config = cfg


def set_authenticator(fn: Authenticator | None) -> None:
    global _authenticator
    _authenticator = fn


def _local(request: Request) -> Identity:
    name = request.headers.get("x-user", "").strip()
    return Identity(user=name or None, roles=frozenset(ROLES), mode="local")


def current_identity(request: Request) -> Identity:
    """FastAPI dependency: who is acting. In local mode ``user`` may still be None
    until the body's ``user`` field is consulted (see :func:`acting`)."""
    if _authenticator is not None:
        got = _authenticator(request)
        if isinstance(got, Identity):
            return got
        if got:
            return Identity(user=got, roles=frozenset(ROLES), mode="custom")
        # An installed authenticator that returns nothing has NOT authenticated this
        # request. Never fall through to local mode here: that would hand the caller
        # every role (reviewer + approver) with no sign-in at all. The request is
        # simply unauthenticated.
        raise HTTPException(401, "the installed authenticator did not authenticate this request")
    cfg = config()
    if cfg.header:
        return identity_from_headers(request.headers, cfg)
    return _local(request)


#: a typed name: starts with a letter or digit; letters, digits, spaces and . , ' - _ @ ( )
_NAME = re.compile(r"[^\W_][\w .,'@()-]*")
MAX_NAME = 80


def name_problem(name: str | None) -> str | None:
    """Why a typed (local-mode) name cannot go into the audit trail, or None. Refuses empty
    names, markup or script (``<``, ``>``, quotes, braces, ``javascript:``), control
    characters, spreadsheet formulas (a leading ``=``, ``+``, ``-`` or ``@``) and names
    with no letter in them."""
    n = (name or "").strip()
    if not n:
        return "a name is required"
    if len(n) > MAX_NAME:
        return f"a name is at most {MAX_NAME} characters"
    if not _NAME.fullmatch(n):
        return ("a name may hold letters, digits, spaces and . , ' - _ @ ( ), and starts with a "
                "letter or digit")
    if not any(c.isalpha() for c in n):
        return "a name needs at least one letter"
    return None


def acting(ident: Identity, claimed: str | None, what: str, role: str = REVIEWER) -> Identity:
    """The identity for a state change: the verified one wins; in local mode a body
    ``user`` fills in a missing name. Refuses without a name or without ``role``, and in
    local mode refuses a typed name that is not a plain person's name (:func:`name_problem`)."""
    if ident.mode == "local" and not ident.user:
        claimed = (claimed or "").strip()
        ident = Identity(user=claimed or None, roles=ident.roles, mode="local")
    if not ident.user:
        raise HTTPException(422, f"{what} needs a user name (X-User header or 'user' field)")
    if ident.mode == "local":
        problem = name_problem(ident.user)
        if problem:
            raise HTTPException(422, f"{what} needs a person's name: {problem}")
    if not ident.has(role):
        raise HTTPException(403, f"{what} needs the {role} role; {ident.user} has "
                                 f"{', '.join(sorted(ident.roles)) or 'no role'}")
    return ident


# ---- kept for older callers ----

def current_user(request: Request) -> str | None:
    return current_identity(request).user


def actor(authenticated: str | None, claimed: str | None) -> str | None:
    if authenticated:
        return authenticated
    claimed = (claimed or "").strip()
    if not claimed:
        return None
    problem = name_problem(claimed)
    if problem:
        return None
    return claimed
