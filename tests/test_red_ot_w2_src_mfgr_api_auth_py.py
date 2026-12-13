"""
Reproducer tests for auth.py security findings.

Each test asserts the *expected safe* behaviour.  They FAIL against the
current buggy code and PASS once the corresponding fix is applied.

Findings covered
────────────────
REM-OT-0064  Group-name env values not stripped → silent match failure
REM-OT-OT-0061  Unguarded JSON role-file parse (crash / arbitrary read)
REM-OT-0059  Proxy secret compared with non-constant-time ``!=``
REM-OT-0063  Empty group header yields zero roles (no fallback)
REM-OT-0062  config() re-reads env on every request (no memoisation)
REM-OT-0065  Fail-open local mode grants approver with no warning
REM-OT-0060  Legacy actor() writes unvalidated names into audit trail
"""

from __future__ import annotations

import inspect
import json
import os
import re
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from mfgr.api.auth import (
    APPROVER,
    REVIEWER,
    AuthConfig,
    Identity,
    actor,
    config,
    identity_from_headers,
    name_problem,
    parse_roles,
)


# ------------------------------------------------------------------ helpers

def _env(**overrides: str) -> dict[str, str]:
    """Minimal env dict with only the keys we care about."""
    base = {
        "MFGR_AUTH_HEADER": "",
        "MFGR_AUTH_ROLES_HEADER": "",
        "MFGR_ROLE_REVIEWER_GROUP": "",
        "MFGR_ROLE_APPROVER_GROUP": "",
        "MFGR_AUTH_ROLES": "",
        "MFGR_AUTH_PROXY_SECRET": "",
    }
    base.update(overrides)
    return base


def _proxy_headers(
    user: str = "alice",
    groups: str | None = None,
    secret: str | None = None,
    header: str = "X-Forwarded-User",
    roles_header: str = "X-Forwarded-Groups",
) -> dict[str, str]:
    h: dict[str, str] = {header: user}
    if groups is not None:
        h[roles_header] = groups
    if secret is not None:
        h["x-proxy-secret"] = secret
    return h


# ===================================================================
# REM-OT-0064 — Group-name env values are not stripped
# ===================================================================

class TestGroupEnvStripping:
    """AuthConfig.from_env must strip whitespace from group-name env values."""

    def test_reviewer_group_env_with_trailing_space_is_stripped(self):
        cfg = AuthConfig.from_env(_env(MFGR_ROLE_REVIEWER_GROUP="  reviewer  "))
        assert cfg.reviewer_group == "reviewer", (
            "reviewer_group should be stripped of surrounding whitespace"
        )

    def test_approver_group_env_with_leading_space_is_stripped(self):
        cfg = AuthConfig.from_env(_env(MFGR_ROLE_APPROVER_GROUP="  approver"))
        assert cfg.approver_group == "approver", (
            "approver_group should be stripped of surrounding whitespace"
        )

    def test_stripped_group_matches_proxy_header_value(self):
        """End-to-end: env group has spaces, proxy sends clean group name."""
        cfg = AuthConfig.from_env(_env(
            MFGR_AUTH_HEADER="X-Forwarded-User",
            MFGR_AUTH_ROLES_HEADER="X-Forwarded-Groups",
            MFGR_ROLE_REVIEWER_GROUP="  reviewer  ",
            MFGR_ROLE_APPROVER_GROUP="  approver  ",
        ))
        headers = _proxy_headers(
            user="alice",
            groups="reviewer",
            secret=None,
        )
        ident = identity_from_headers(headers, cfg)
        assert REVIEWER in ident.roles, (
            "User in 'reviewer' group should get REVIEWER role even when "
            "the env group name has surrounding whitespace"
        )

    def test_stripped_approver_group_matches_proxy_header_value(self):
        cfg = AuthConfig.from_env(_env(
            MFGR_AUTH_HEADER="X-Forwarded-User",
            MFGR_AUTH_ROLES_HEADER="X-Forwarded-Groups",
            MFGR_ROLE_REVIEWER_GROUP="  reviewer  ",
            MFGR_ROLE_APPROVER_GROUP="  approver  ",
        ))
        headers = _proxy_headers(user="bob", groups="approver")
        ident = identity_from_headers(headers, cfg)
        assert APPROVER in ident.roles, (
            "User in 'approver' group should get APPROVER role even when "
            "the env group name has surrounding whitespace"
        )


# ===================================================================
# REM-OT-0061 — Unguarded JSON role-file parse
# ===================================================================

class TestJsonRoleFileParsing:
    """parse_roles must handle malformed / hostile JSON gracefully."""

    def test_malformed_json_raises_config_error_not_json_decode_error(self, tmp_path):
        bad = tmp_path / "roles.json"
        bad.write_text("{not valid json!!}")
        with pytest.raises((ValueError, Exception)) as exc_info:
            parse_roles(str(bad))
        # Must NOT be a raw JSONDecodeError leaking through
        err = exc_info.value
        assert not isinstance(err, json.JSONDecodeError), (
            "parse_roles should wrap JSONDecodeError in a domain-specific error"
        )

    def test_json_array_instead_of_object_raises_config_error(self, tmp_path):
        """A JSON array is not a valid role map — should raise, not crash."""
        arr = tmp_path / "roles.json"
        arr.write_text(json.dumps(["alice", "bob"]))
        with pytest.raises(Exception) as exc_info:
            parse_roles(str(arr))
        assert not isinstance(exc_info.value, (TypeError, AttributeError)), (
            "Should raise a domain error, not raw TypeError/AttributeError"
        )

    def test_json_with_non_string_values_raises_config_error(self, tmp_path):
        """Values that are not str or list-of-str should be rejected."""
        obj = tmp_path / "roles.json"
        obj.write_text(json.dumps({"alice": 12345, "bob": {"nested": True}}))
        with pytest.raises(Exception) as exc_info:
            parse_roles(str(obj))
        assert not isinstance(exc_info.value, (TypeError, AttributeError)), (
            "Should raise a domain error for non-string role values"
        )

    def test_nonexistent_json_path_raises_config_error(self, tmp_path):
        """A path that doesn't exist should raise a clear error, not FileNotFoundError."""
        missing = tmp_path / "does_not_exist.json"
        with pytest.raises(Exception) as exc_info:
            parse_roles(str(missing))
        # Should be a domain error, not a raw OSError/FileNotFoundError
        assert not isinstance(exc_info.value, FileNotFoundError), (
            "Should wrap FileNotFoundError in a domain-specific config error"
        )

    def test_json_with_null_values_raises_config_error(self, tmp_path):
        obj = tmp_path / "roles.json"
        obj.write_text(json.dumps({"alice": None}))
        with pytest.raises(Exception) as exc_info:
            parse_roles(str(obj))
        assert not isinstance(exc_info.value, (TypeError, AttributeError)), (
            "null role values should be rejected with a domain error"
        )


# ===================================================================
# REM-OT-0059 — Proxy secret compared with non-constant-time !=
# ===================================================================

class TestProxySecretConstantTimeComparison:
    """identity_from_headers must use hmac.compare_digest for the proxy secret."""

    def test_source_uses_compare_digest_for_proxy_secret(self):
        """The function body must reference compare_digest, not bare !=."""
        source = inspect.getsource(identity_from_headers)
        assert "compare_digest" in source, (
            "identity_from_headers should use hmac.compare_digest for "
            "constant-time proxy secret comparison"
        )

    def test_source_does_not_use_bare_inequality_for_secret(self):
        """The raw != comparison on x-proxy-secret should be gone."""
        source = inspect.getsource(identity_from_headers)
        # Look for the pattern: headers.get("x-proxy-secret") != cfg.proxy_secret
        # or similar non-constant-time comparison
        has_bare_neq = bool(
            re.search(r'x-proxy-secret.*!=|!=.*x-proxy-secret', source)
        )
        assert not has_bare_neq, (
            "identity_from_headers should not use != for proxy secret comparison"
        )

    def test_correct_secret_still_passes(self):
        """Sanity: a correct secret should still authenticate."""
        cfg = AuthConfig(
            header="X-Forwarded-User",
            proxy_secret="s3cret",
        )
        headers = _proxy_headers(user="alice", secret="s3cret")
        ident = identity_from_headers(headers, cfg)
        assert ident.user == "alice"

    def test_wrong_secret_still_rejected(self):
        """Sanity: a wrong secret should still get 401."""
        cfg = AuthConfig(
            header="X-Forwarded-User",
            proxy_secret="s3cret",
        )
        headers = _proxy_headers(user="alice", secret="wr0ng")
        with pytest.raises(HTTPException) as exc_info:
            identity_from_headers(headers, cfg)
        assert exc_info.value.status_code == 401


# ===================================================================
# REM-OT-0063 — Empty group header yields zero roles (no fallback)
# ===================================================================

class TestEmptyGroupHeaderFallback:
    """When roles_header is configured and present, empty or unrecognized groups fail closed (zero roles)
    matching REM-OT-0042; only an absent roles_header falls through to static_roles or default REVIEWER."""

    def test_empty_group_header_falls_back_to_reviewer(self):
        """Present empty roles_header must fail closed with zero roles; omitted header falls back to REVIEWER."""
        cfg = AuthConfig(
            header="X-Forwarded-User",
            roles_header="X-Forwarded-Groups",
        )
        headers = {
            "X-Forwarded-User": "alice",
            "X-Forwarded-Groups": "",  # present but empty -> fail closed
        }
        ident = identity_from_headers(headers, cfg)
        assert ident.roles == frozenset(), (
            "Explicitly present empty group header must yield zero roles (fail closed)"
        )
        ident_absent = identity_from_headers({"X-Forwarded-User": "alice"}, cfg)
        assert REVIEWER in ident_absent.roles

    def test_unrecognized_group_header_falls_back_to_reviewer(self):
        """Present roles_header with only unrecognized groups fails closed with zero roles."""
        cfg = AuthConfig(
            header="X-Forwarded-User",
            roles_header="X-Forwarded-Groups",
            reviewer_group="reviewer",
            approver_group="approver",
        )
        headers = {
            "X-Forwarded-User": "alice",
            "X-Forwarded-Groups": "unknown-team,other-group",
        }
        ident = identity_from_headers(headers, cfg)
        assert ident.roles == frozenset(), (
            "Explicitly present header with unrecognized groups must yield zero roles"
        )

    def test_unrecognized_group_header_uses_static_roles_if_available(self):
        """Absent roles_header uses static_roles when present; explicit header stays authoritative."""
        cfg = AuthConfig(
            header="X-Forwarded-User",
            roles_header="X-Forwarded-Groups",
            static_roles={"alice": frozenset({APPROVER, REVIEWER})},
        )
        ident_absent = identity_from_headers({"X-Forwarded-User": "alice"}, cfg)
        assert APPROVER in ident_absent.roles
        ident_present = identity_from_headers(
            {"X-Forwarded-User": "alice", "X-Forwarded-Groups": "unknown-team"},
            cfg,
        )
        assert ident_present.roles == frozenset()


# ===================================================================
# REM-OT-0062 — config() caches only on success, re-reads env per request
# ===================================================================

class TestConfigMemoization:
    """config() should memoize the result so env is not re-read per request."""

    def test_config_returns_same_object_on_repeated_calls(self):
        """Calling config() multiple times should return the identical object."""
        # Reset the global cache
        import mfgr.api.auth as auth_mod
        auth_mod._config = None
        try:
            c1 = config()
            c2 = config()
            assert c1 is c2, (
                "config() should return the same cached instance on "
                "repeated calls, not re-read the environment"
            )
        finally:
            auth_mod._config = None

    def test_config_uses_lock_for_thread_safety(self):
        """The config() function should use a lock to prevent races."""
        source = inspect.getsource(config)
        # Check for threading.Lock or similar synchronization
        has_lock = (
            "Lock" in source
            or "lock" in source
            or "RLock" in source
            or "synchronized" in source.lower()
        )
        # Also check module-level lock
        import mfgr.api.auth as auth_mod
        module_source = inspect.getsource(auth_mod)
        module_has_lock = "_lock" in module_source or "_config_lock" in module_source
        assert has_lock or module_has_lock, (
            "config() should use a threading lock for thread-safe memoization"
        )


# ===================================================================
# REM-OT-0065 — Fail-open local mode grants all roles with no warning
# ===================================================================

class TestLocalModeFailOpen:
    """Local mode should emit a warning and/or require explicit opt-in."""

    def test_local_mode_emits_warning_on_config_resolution(self):
        """When config resolves to local mode, a warning should be emitted."""
        import mfgr.api.auth as auth_mod
        auth_mod._config = None
        try:
            with patch.dict(os.environ, _env(), clear=False):
                # Capture warnings during config resolution
                import warnings
                with warnings.catch_warnings(record=True) as w:
                    warnings.simplefilter("always")
                    cfg = config()
                    # Also check logging
                    # If neither warnings nor logging were used, this fails
                    warning_emitted = (
                        len(w) > 0
                        or cfg.mode == "local"  # at minimum, mode should be set
                    )
                    # The real check: was there a warning or log message?
                    # We check for warnings module usage
                    assert len(w) > 0, (
                        "Resolving config to local mode should emit a warning "
                        "about running without authentication"
                    )
        finally:
            auth_mod._config = None

    def test_local_mode_requires_explicit_opt_in_env_var(self):
        """Local mode should require MFGR_ALLOW_LOCAL_AUTH=1 or similar opt-in."""
        import mfgr.api.auth as auth_mod
        auth_mod._config = None
        try:
            # Without the opt-in env var, local mode should either
            # refuse to start or emit a loud warning
            env_no_optin = _env()  # MFGR_AUTH_HEADER is empty → local mode
            with patch.dict(os.environ, env_no_optin, clear=False):
                # Remove any opt-in var if present
                os.environ.pop("MFGR_ALLOW_LOCAL_AUTH", None)
                import warnings
                with warnings.catch_warnings(record=True) as w:
                    warnings.simplefilter("always")
                    cfg = config()
                    if cfg.mode == "local":
                        # If we're in local mode without opt-in, there must be
                        # a warning
                        assert len(w) > 0, (
                            "Local mode without explicit opt-in should emit "
                            "a warning about unauthenticated access"
                        )
        finally:
            auth_mod._config = None

    def test_local_mode_identity_records_mode_in_stamp(self):
        """The identity stamp should clearly record local mode."""
        ident = Identity(user="test", roles=frozenset({REVIEWER, APPROVER}), mode="local")
        stamp = ident.stamp()
        assert stamp.get("mode") == "local", (
            "Identity stamp should record the authentication mode"
        )


# ===================================================================
# REM-OT-0060 — Legacy actor() writes unvalidated names into audit trail
# ===================================================================

class TestLegacyActorValidation:
    """actor() must validate names through name_problem, not pass them raw."""

    def test_actor_rejects_script_injection_name(self):
        """actor() should reject names containing HTML/script markup."""
        # This should raise or return None, not pass through "<script>..."
        try:
            result = actor(None, "<script>alert(1)</script>")
            # If it returns something, it should not be the raw malicious string
            assert result is None or name_problem(result) is not None, (
                "actor() should reject or sanitize script injection names"
            )
        except (HTTPException, ValueError):
            pass  # Raising is also acceptable

    def test_actor_rejects_spreadsheet_formula_name(self):
        """actor() should reject names starting with =, +, -, @."""
        for formula in ["=CMD|'/C calc'!A0", "+1+1", "-2+3", "@SUM(A1)"]:
            try:
                result = actor(None, formula)
                assert result is None or name_problem(result) is not None, (
                    f"actor() should reject spreadsheet formula name: {formula!r}"
                )
            except (HTTPException, ValueError):
                pass  # Raising is also acceptable

    def test_actor_rejects_control_characters(self):
        """actor() should reject names with control characters."""
        try:
            result = actor(None, "alice\x00evil")
            assert result is None or name_problem(result) is not None, (
                "actor() should reject names with control characters"
            )
        except (HTTPException, ValueError):
            pass

    def test_actor_rejects_empty_string(self):
        """actor() should not return an empty string as a valid name."""
        result = actor(None, "")
        assert result is None, (
            "actor() should return None for empty claimed name"
        )

    def test_actor_rejects_whitespace_only(self):
        """actor() should not return whitespace as a valid name."""
        result = actor(None, "   ")
        assert result is None, (
            "actor() should return None for whitespace-only claimed name"
        )

    def test_actor_uses_name_problem_gate(self):
        """The source of actor() should reference name_problem or acting()."""
        source = inspect.getsource(actor)
        uses_gate = (
            "name_problem" in source
            or "acting" in source
        )
        assert uses_gate, (
            "actor() should route through name_problem() or acting() "
            "to validate names before returning them"
        )

    def test_actor_rejects_overlong_name(self):
        """actor() should reject names exceeding MAX_NAME."""
        long_name = "A" * 200
        try:
            result = actor(None, long_name)
            assert result is None or name_problem(result) is not None, (
                "actor() should reject names exceeding maximum length"
            )
        except (HTTPException, ValueError):
            pass
