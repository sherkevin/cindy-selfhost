"""Authenticated Chat-service bridge for shared-provider members.

The self-hosted Chat service already issues a personal access token after its
normal email-code login.  This adapter verifies that token against the Chat
service's authenticated ``/api/me`` endpoint and derives the member account
from the service's response; the caller never supplies the account id.  It then
issues the short-lived provider-share principal used by the existing execution
ticket path.

Only trusted operator-selected loopback Chat URLs are accepted; redirects are refused. No token,
membership body or private profile is copied into evidence or logs.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

try:  # package import and direct script import
    from .provider_sharing import ShareError, issue_principal
except ImportError:  # pragma: no cover - direct script execution
    from provider_sharing import ShareError, issue_principal  # type: ignore[no-redef]

MAX_TOKEN_BYTES = 8192
ACCOUNT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _loopback_url(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ShareError("CHAT_URL_INVALID", "Chat service URL is required", category="config_invalid")
    parsed = urllib.parse.urlsplit(value.strip())
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
    ):
        raise ShareError("CHAT_URL_INVALID", "Chat service must be an explicit loopback URL", category="config_invalid")
    return value.strip().rstrip("/")


def read_chat_token(path: str | os.PathLike[str]) -> str:
    target = pathlib.Path(path).expanduser()
    try:
        info = target.stat()
        if not target.is_file() or target.is_symlink() or info.st_size > MAX_TOKEN_BYTES:
            raise ShareError("CHAT_TOKEN_INVALID", "Chat access token file is invalid", category="config_invalid")
        if info.st_mode & 0o077:
            raise ShareError("CHAT_TOKEN_PERMISSIONS", "Chat access token file must be private (chmod 600)", category="config_invalid")
        token = target.read_text(encoding="utf-8").strip()
    except ShareError:
        raise
    except (OSError, UnicodeError):
        raise ShareError("CHAT_TOKEN_UNREADABLE", "Chat access token file is unreadable", category="config_invalid") from None
    if not token or any(ch.isspace() for ch in token):
        raise ShareError("CHAT_TOKEN_INVALID", "Chat access token is invalid", category="config_invalid")
    return token


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def chat_me(chat_url: str, access_token: str) -> dict[str, Any]:
    """Read the authenticated Chat identity without forwarding credentials elsewhere."""
    base = _loopback_url(chat_url)
    request = urllib.request.Request(
        base + "/api/me",
        headers={"Authorization": "Bearer " + access_token, "Accept": "application/json"},
        method="GET",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _RejectRedirects())
    try:
        with opener.open(request, timeout=8) as response:
            if response.status != 200:
                raise ShareError("CHAT_AUTH_REJECTED", "Chat service rejected the access token", category="selection_invalid")
            body = response.read(64_000)
    except urllib.error.HTTPError as exc:
        raise ShareError("CHAT_AUTH_REJECTED", "Chat service rejected the access token", category="selection_invalid") from None
    except (OSError, urllib.error.URLError):
        raise ShareError("CHAT_UNAVAILABLE", "Chat service is unavailable", category="selection_invalid") from None
    try:
        document = json.loads(body)
    except (ValueError, UnicodeError):
        raise ShareError("CHAT_AUTH_REJECTED", "Chat service returned an invalid identity response", category="selection_invalid") from None
    membership = document.get("membership") if isinstance(document, dict) else None
    if not isinstance(membership, dict):
        raise ShareError("CHAT_AUTH_REJECTED", "Chat service response has no membership", category="selection_invalid")
    account = membership.get("id", membership.get("actorId"))
    if not isinstance(account, str) or not ACCOUNT_RE.fullmatch(account):
        raise ShareError("CHAT_AUTH_REJECTED", "Chat service membership id is invalid", category="selection_invalid")
    return {
        "accountId": account,
        "passportId": document.get("passportId"),
        "membership": membership,
    }


def principal_from_chat(
    chat_url: str,
    access_token: str,
    config_path: str | os.PathLike[str],
    auth_key_path: str | os.PathLike[str],
    *,
    share_id: str,
    model: str,
    expires_at: Any = None,
    now: Any = None,
) -> dict[str, Any]:
    identity = chat_me(chat_url, access_token)
    issued = issue_principal(
        config_path, auth_key_path, account_id=identity["accountId"],
        share_id=share_id, model=model, expires_at=expires_at, now=now,
    )
    return {
        "schemaVersion": issued["schemaVersion"],
        "interfaceVersion": issued["interfaceVersion"],
        "ok": True,
        "principal": issued["principal"],
        "accountId": identity["accountId"],
        "passportId": identity.get("passportId"),
        "shareId": share_id,
        "model": model,
        "expiresAt": issued["expiresAt"],
        "source": "chat-authenticated",
    }
