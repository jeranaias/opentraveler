"""REM-OT-0058 — Custom authenticator returning None must not fail open.

When an authenticator is installed via ``auth.set_authenticator()``, a falsy
or non-Identity return value means "this request is not authenticated" and
must produce a 401 — never a silent fallback to the all-powerful local mode
that grants every role to the caller.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from mfgr.api import auth


# ── helpers ───────────────────────────────────────────────────────────────────


def _request(headers: dict[str, str] | None = None) -> MagicMock:
    """Minimal Request stand-in exposing a ``.headers`` mapping."""
    req = MagicMock()
    req.headers = headers if headers is not None else {}
    return req


@pytest.fixture(autouse=True)
def _reset_auth_state():
    """Every test starts and ends with a clean auth module state."""
    auth.set_authenticator(None)
    auth.configure(None)
    yield
    auth.set_authenticator(None)
    auth.configure(None)


# ── the bug: falsy authenticator return must 401, not fall through ────────────


class TestFalsyAuthenticatorReturnIsRejected:
    """A custom authenticator that returns None or an empty string has not
    authenticated the caller.  The module must raise 401 instead of handing
    back a local-mode Identity with reviewer + approver roles."""

    def test_none_return_raises_401(self):
        auth.set_authenticator(lambda req: None)
        with pytest.raises(HTTPException) as exc_info:
            auth.current_identity(_request({"x-user": "alice"}))
        assert exc_info.value.status_code == 401

    def test_empty_string_return_raises_401(self):
        auth.set_authenticator(lambda req: "")
        with pytest.raises(HTTPException) as exc_info:
            auth.current_identity(_request({"x-user": "alice"}))
        assert exc_info.value.status_code == 401

    def test_none_return_does_not_silently_grant_local_roles(self):
        """If the bug is present the call succeeds with full local-mode roles;
        this test makes that failure mode explicit and loud."""
        auth.set_authenticator(lambda req: None)
        try:
            ident = auth.current_identity(_request({"x-user": "alice"}))
        except HTTPException as exc:
            assert exc.status_code == 401
            return
        pytest.fail(
            f"custom authenticator returned None but current_identity() "
            f"fell through to local mode: user={ident.user!r} "
            f"roles={sorted(ident.roles)} mode={ident.mode!r}"
        )

    def test_zero_return_raises_401(self):
        """Any falsy non-Identity value (0, False, []) must also be rejected."""
        auth.set_authenticator(lambda req: 0)
        with pytest.raises(HTTPException) as exc_info:
            auth.current_identity(_request({"x-user": "alice"}))
        assert exc_info.value.status_code == 401


# ── sanity: well-behaved authenticators are unaffected ────────────────────────


class TestValidAuthenticatorReturnStillWorks:
    """An authenticator that returns a proper Identity or a non-empty
    username string must continue to work exactly as before."""

    def test_identity_return_passes_through(self):
        expected = auth.Identity(
            user="alice", roles=frozenset({"reviewer"}), mode="custom"
        )
        auth.set_authenticator(lambda req: expected)
        ident = auth.current_identity(_request())
        assert ident.user == "alice"
        assert ident.mode == "custom"
        assert auth.REVIEWER in ident.roles

    def test_string_return_becomes_custom_identity(self):
        auth.set_authenticator(lambda req: "bob")
        ident = auth.current_identity(_request())
        assert ident.user == "bob"
        assert ident.mode == "custom"
        assert auth.REVIEWER in ident.roles
        assert auth.APPROVER in ident.roles


# ── local mode (no authenticator, no proxy header) is unchanged ───────────────


class TestLocalModeUnaffected:
    """With no custom authenticator and no proxy header configured, the
    module must still fall back to local mode as documented."""

    def test_local_mode_still_works(self):
        auth.configure(auth.AuthConfig(header=None))
        ident = auth.current_identity(_request({"x-user": "charlie"}))
        assert ident.mode == "local"
        assert ident.user == "charlie"
        assert auth.REVIEWER in ident.roles
        assert auth.APPROVER in ident.roles

    def test_local_mode_without_user_header(self):
        auth.configure(auth.AuthConfig(header=None))
        ident = auth.current_identity(_request())
        assert ident.mode == "local"
        assert ident.user is None
        assert auth.REVIEWER in ident.roles
