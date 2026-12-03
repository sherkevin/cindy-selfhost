"""Explicit shared-provider authorization and member token budgets (M05/N09).

This is a self-hosted, execution-free subset of the upstream provider-sharing
and member-budget rules.  It deliberately separates three facts:

* the owner's provider configuration is a **credential environment name only**;
  no credential value, endpoint or message is read by this module;
* a share grant names an owner account, a provider, an explicit model list and
  explicitly authorized member accounts; the member sees a credential-free
  route, never the owner's key;
* a member's usage is recorded as an idempotent receipt in a local SQLite
  ledger.  The budget is checked and charged in one transaction, so concurrent
  receipts cannot silently overdraw it.

The receipt shape is the same shape accepted by ``usage_ledger.py`` (native
``modelUsage``/``usage``, input/output/cache counters and optional reported
cost).  The budget follows the upstream member-budget metric: input + output
tokens, cache reads/writes excluded, over a local-day-style window (UTC in this
hosted subset).  Missing usage or missing cost is never treated as zero.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import math
import os
import re
import sqlite3
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

try:  # package import and direct script import
    from .local_models import snapshot_file_lock, write_private_json_atomic
    from .model_metadata import MODEL_ID_RE
    from .usage_ledger import LedgerError, load_receipts, normalize_receipt
except ImportError:  # pragma: no cover - direct script execution
    from local_models import snapshot_file_lock, write_private_json_atomic  # type: ignore[no-redef]
    from model_metadata import MODEL_ID_RE  # type: ignore[no-redef]
    from usage_ledger import LedgerError, load_receipts, normalize_receipt  # type: ignore[no-redef]

SHARE_SCHEMA_VERSION = 1
SHARE_STATE_SCHEMA_VERSION = 1
SHARE_INTERFACE_VERSION = 1
MAX_CONFIG_BYTES = 262_144
MAX_STATE_BYTES = 4 * 1024 * 1024
MAX_MEMBERS = 100
MAX_MODELS = 32
MAX_WINDOWS_DAYS = 31
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$")
ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
ENGINES = frozenset({"claude-code", "codex", "pi"})
SHARE_STATUSES = frozenset({"active", "paused", "revoked"})
MEMBER_STATUSES = frozenset({"active", "paused", "revoked"})
UNITS = frozenset({"tokens", "USD", "CNY"})
FORBIDDEN_CONFIG_FIELDS = frozenset({
    "apiKey", "api_key", "token", "secret", "credential", "password",
    "baseUrl", "base_url", "endpoint", "url",
})
PROVIDER_FIELDS = frozenset({"label", "engine", "credentialEnv", "ownerProfileId", "ownerProviderId"})
SHARE_FIELDS = frozenset({"shareId", "ownerAccountId", "providerId", "models", "status", "expiresAt", "members"})
MEMBER_FIELDS = frozenset({"memberId", "status", "expiresAt", "revokedAt", "grantedAt", "budget"})
BUDGET_FIELDS = frozenset({"kind", "unit", "limit", "windowDays"})


class ShareError(Exception):
    """A display-safe provider-share error with a stable code."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        category: str = "config_invalid",
        detail: str | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.category = category
        self.detail = detail
        self.retryable = retryable

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": str(self),
            "category": self.category,
            "detail": self.detail,
            "retryable": self.retryable,
        }


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_time(value: Any, label: str) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        seconds = float(value)
        if seconds > 10_000_000_000:
            seconds /= 1000.0
        try:
            return _iso(datetime.fromtimestamp(seconds, timezone.utc))
        except (OverflowError, OSError, ValueError):
            raise ShareError("SHARE_CONFIG_INVALID", f"{label} is not a valid timestamp") from None
    if not isinstance(value, str):
        raise ShareError("SHARE_CONFIG_INVALID", f"{label} is not a timestamp")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return _iso(parsed)
    except ValueError:
        raise ShareError("SHARE_CONFIG_INVALID", f"{label} is not a valid timestamp") from None


def _safe_id(value: Any, label: str, *, required: bool = True) -> str | None:
    if value is None or value == "":
        if required:
            raise ShareError("SHARE_CONFIG_INVALID", f"{label} is missing")
        return None
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise ShareError("SHARE_CONFIG_INVALID", f"{label} is not a safe identifier")
    return value


def _model_id(value: Any) -> str:
    if not isinstance(value, str) or not MODEL_ID_RE.fullmatch(value):
        raise ShareError("SHARE_CONFIG_INVALID", "shared model identifier is invalid")
    return value


def _text(value: Any, label: str, limit: int = 128) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit or value.strip() != value:
        raise ShareError("SHARE_CONFIG_INVALID", f"{label} is invalid")
    if re.search(r"[\x00-\x1f\x7f]", value):
        raise ShareError("SHARE_CONFIG_INVALID", f"{label} is invalid")
    return value


AUTH_KEY_BYTES = 32
AUTH_TOKEN_MAX = 8192
PRINCIPAL_TTL_SECONDS = 300


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _load_auth_key(path: str | os.PathLike[str]) -> bytes:
    target = Path(path).expanduser()
    try:
        info = target.stat()
    except OSError as exc:
        raise ShareError("AUTH_KEY_UNREADABLE", "trusted execution key is unavailable") from None
    if not target.is_file() or target.is_symlink() or info.st_size < AUTH_KEY_BYTES or info.st_size > 4096:
        raise ShareError("AUTH_KEY_INVALID", "trusted execution key must be a 32-4096 byte regular file")
    if stat_mode := (info.st_mode & 0o777):
        if stat_mode & 0o077:
            raise ShareError("AUTH_KEY_PERMISSIONS", "trusted execution key must be private (chmod 600)")
    try:
        return target.read_bytes()
    except OSError:
        raise ShareError("AUTH_KEY_UNREADABLE", "trusted execution key is unreadable") from None


def _sign_token(key: bytes, payload: Mapping[str, Any]) -> str:
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    signature = hmac.new(key, body, hashlib.sha256).digest()
    return "v1." + _b64(body) + "." + _b64(signature)


def _verify_token(key: bytes, token: str, *, kind: str, now: datetime, allow_expired: bool = False) -> dict[str, Any]:
    if not isinstance(token, str) or len(token) > AUTH_TOKEN_MAX or not token.startswith("v1."):
        raise ShareError("AUTHENTICATION_FAILED", "trusted execution token is invalid", category="selection_invalid")
    parts = token.split(".")
    if len(parts) != 3:
        raise ShareError("AUTHENTICATION_FAILED", "trusted execution token is invalid", category="selection_invalid")
    try:
        body = _unb64(parts[1])
        signature = _unb64(parts[2])
        payload = json.loads(body)
    except (ValueError, binascii.Error, UnicodeError, json.JSONDecodeError):
        raise ShareError("AUTHENTICATION_FAILED", "trusted execution token is invalid", category="selection_invalid") from None
    if not isinstance(payload, dict) or payload.get("kind") != kind or payload.get("version") != 1:
        raise ShareError("AUTHENTICATION_FAILED", "trusted execution token has an unexpected kind", category="selection_invalid")
    if not hmac.compare_digest(signature, hmac.new(key, body, hashlib.sha256).digest()):
        raise ShareError("AUTHENTICATION_FAILED", "trusted execution token signature is invalid", category="selection_invalid")
    for field in ("shareId", "model", "expiresAt"):
        if not isinstance(payload.get(field), str):
            raise ShareError("AUTHENTICATION_FAILED", "trusted execution token is incomplete", category="selection_invalid")
    if kind == "principal" and not isinstance(payload.get("accountId"), str):
        raise ShareError("AUTHENTICATION_FAILED", "principal account is missing", category="selection_invalid")
    if kind == "execution" and not isinstance(payload.get("memberId"), str):
        raise ShareError("AUTHENTICATION_FAILED", "execution member is missing", category="selection_invalid")
    try:
        expires = datetime.fromisoformat(payload["expiresAt"].replace("Z", "+00:00"))
    except ValueError:
        raise ShareError("AUTHENTICATION_FAILED", "trusted execution token expiry is invalid", category="selection_invalid") from None
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if not allow_expired and expires <= now:
        raise ShareError("AUTHENTICATION_EXPIRED", "trusted execution token has expired", category="selection_invalid")
    return payload


def _base_config() -> dict[str, Any]:
    return {"schemaVersion": SHARE_SCHEMA_VERSION, "providers": {}, "shares": []}


def _read_config(path: str | os.PathLike[str]) -> dict[str, Any]:
    target = Path(path).expanduser()
    if not target.exists():
        raise ShareError("SHARE_CONFIG_MISSING", "provider-share config does not exist")
    try:
        info = target.stat()
        if not target.is_file() or info.st_size > MAX_CONFIG_BYTES:
            raise ShareError("SHARE_CONFIG_INVALID", "provider-share config is not a bounded file")
        document = json.loads(target.read_text(encoding="utf-8"))
    except ShareError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ShareError("SHARE_CONFIG_INVALID", "provider-share config is unreadable or invalid JSON") from None
    return _validate_config(document)


def _validate_budget(raw: Any) -> dict[str, Any]:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        raw = {"limit": raw}
    if isinstance(raw, Mapping) and raw.get("basis") == "member-input-output-7d":
        allowed = {"kind", "basis", "enabled", "recommendedModel", "rules", "windowDays"}
        if set(raw) - allowed:
            raise ShareError("SHARE_CONFIG_INVALID", "ratio member budget has unsupported fields")
        if not isinstance(raw.get("enabled"), bool):
            raise ShareError("SHARE_CONFIG_INVALID", "ratio member budget requires enabled")
        recommended = raw.get("recommendedModel")
        if recommended is not None and (not isinstance(recommended, str) or not MODEL_ID_RE.fullmatch(recommended)):
            raise ShareError("SHARE_CONFIG_INVALID", "ratio recommendedModel is invalid")
        rules = raw.get("rules")
        if not isinstance(rules, list) or len(rules) > 32:
            raise ShareError("SHARE_CONFIG_INVALID", "ratio member budget rules are invalid")
        normalized_rules = []
        seen_ids: set[str] = set()
        seen_models: set[str] = set()
        for rule in rules:
            if not isinstance(rule, Mapping) or set(rule) - {"id", "models", "maxPercent"}:
                raise ShareError("SHARE_CONFIG_INVALID", "ratio budget rule is invalid")
            rid = rule.get("id")
            models = rule.get("models")
            percent = rule.get("maxPercent")
            if not isinstance(rid, str) or not rid or len(rid) > 64 or rid in seen_ids:
                raise ShareError("SHARE_CONFIG_INVALID", "ratio budget rule id is invalid")
            if not isinstance(models, list) or len(models) != 1 or not isinstance(models[0], str):
                raise ShareError("SHARE_CONFIG_INVALID", "ratio budget rule must name one model")
            model = _model_id(models[0])
            if model in seen_models:
                raise ShareError("SHARE_CONFIG_INVALID", "ratio budget rule models must be unique")
            if isinstance(percent, bool) or not isinstance(percent, int) or not 1 <= percent <= 100:
                raise ShareError("SHARE_CONFIG_INVALID", "ratio maxPercent must be 1-100")
            seen_ids.add(rid); seen_models.add(model)
            normalized_rules.append({"id": rid, "models": [model], "maxPercent": percent})
        window_days = raw.get("windowDays", 7)
        if isinstance(window_days, bool) or not isinstance(window_days, int) or not 1 <= window_days <= MAX_WINDOWS_DAYS:
            raise ShareError("SHARE_CONFIG_INVALID", f"budget windowDays must be 1-{MAX_WINDOWS_DAYS}")
        return {"kind": "ratio", "basis": "member-input-output-7d", "enabled": raw["enabled"],
                "recommendedModel": recommended, "rules": normalized_rules, "windowDays": window_days}
    if isinstance(raw, Mapping):
        alias = next((name for name in ("limitTokens", "limitUsd", "limitCny") if name in raw), None)
        if alias is not None and "limit" not in raw:
            unit = {"limitTokens": "tokens", "limitUsd": "USD", "limitCny": "CNY"}[alias]
            limit_value = raw[alias]
            raw = {key: value for key, value in raw.items() if key not in {"limitTokens", "limitUsd", "limitCny"}}
            raw.update({"unit": unit, "limit": limit_value})
    if not isinstance(raw, Mapping):
        raise ShareError("SHARE_CONFIG_INVALID", "member budget is missing")
    unknown = set(raw) - BUDGET_FIELDS
    if unknown:
        raise ShareError("SHARE_CONFIG_INVALID", "member budget has unsupported fields")
    unit = raw.get("unit", "tokens")
    if unit not in UNITS:
        raise ShareError("SHARE_CONFIG_INVALID", "member budget unit must be tokens, USD or CNY")
    limit = raw.get("limit")
    if unit == "tokens":
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ShareError("SHARE_CONFIG_INVALID", "token budget limit must be a non-negative integer")
    else:
        if isinstance(limit, bool) or not isinstance(limit, (int, float)) or not math.isfinite(limit) or limit < 0:
            raise ShareError("SHARE_CONFIG_INVALID", "cost budget limit must be a non-negative number")
        limit = float(limit)
    window_days = raw.get("windowDays", 7)
    if isinstance(window_days, bool) or not isinstance(window_days, int) or not 1 <= window_days <= MAX_WINDOWS_DAYS:
        raise ShareError("SHARE_CONFIG_INVALID", f"budget windowDays must be 1-{MAX_WINDOWS_DAYS}")
    return {"kind": "absolute", "unit": unit, "limit": limit, "windowDays": window_days}


def _validate_member(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ShareError("SHARE_CONFIG_INVALID", "share member must be an object")
    unknown = set(raw) - MEMBER_FIELDS
    if unknown:
        raise ShareError("SHARE_CONFIG_INVALID", "share member has unsupported fields")
    member_id = _safe_id(raw.get("memberId"), "member id")
    assert member_id is not None
    status = raw.get("status", "active")
    if status not in MEMBER_STATUSES:
        raise ShareError("SHARE_CONFIG_INVALID", "member status is invalid")
    budget = _validate_budget(raw.get("budget"))
    return {
        "memberId": member_id,
        "status": status,
        "expiresAt": _parse_time(raw.get("expiresAt"), "member expiresAt"),
        "revokedAt": _parse_time(raw.get("revokedAt"), "member revokedAt"),
        "grantedAt": _parse_time(raw.get("grantedAt"), "member grantedAt"),
        "budget": budget,
    }


def _validate_share(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ShareError("SHARE_CONFIG_INVALID", "share must be an object")
    unknown = set(raw) - SHARE_FIELDS
    if unknown:
        raise ShareError("SHARE_CONFIG_INVALID", "share has unsupported fields")
    share_id = _safe_id(raw.get("shareId"), "share id")
    owner = _safe_id(raw.get("ownerAccountId"), "share owner")
    provider = _safe_id(raw.get("providerId"), "share provider")
    assert share_id is not None and owner is not None and provider is not None
    raw_models = raw.get("models")
    if not isinstance(raw_models, list) or not 1 <= len(raw_models) <= MAX_MODELS:
        raise ShareError("SHARE_CONFIG_INVALID", "share must list 1-32 models")
    models = [_model_id(item) for item in raw_models]
    if len(set(models)) != len(models):
        raise ShareError("SHARE_CONFIG_INVALID", "share models must be unique")
    status = raw.get("status", "active")
    if status not in SHARE_STATUSES:
        raise ShareError("SHARE_CONFIG_INVALID", "share status is invalid")
    raw_members = raw.get("members", [])
    if not isinstance(raw_members, list) or len(raw_members) > MAX_MEMBERS:
        raise ShareError("SHARE_CONFIG_INVALID", "share members are invalid")
    members = [_validate_member(item) for item in raw_members]
    if len({item["memberId"] for item in members}) != len(members):
        raise ShareError("SHARE_CONFIG_INVALID", "share member ids must be unique")
    return {
        "shareId": share_id,
        "ownerAccountId": owner,
        "providerId": provider,
        "models": models,
        "status": status,
        "expiresAt": _parse_time(raw.get("expiresAt"), "share expiresAt"),
        "members": members,
    }


def _validate_config(document: Any) -> dict[str, Any]:
    if not isinstance(document, dict):
        raise ShareError("SHARE_CONFIG_INVALID", "provider-share config must be an object")
    unknown = set(document) - {"schemaVersion", "providers", "shares"}
    if unknown:
        raise ShareError("SHARE_CONFIG_INVALID", "provider-share config has unsupported fields")
    if document.get("schemaVersion") != SHARE_SCHEMA_VERSION:
        raise ShareError("SHARE_CONFIG_INVALID", "provider-share config must use schemaVersion 1")
    providers = document.get("providers")
    if not isinstance(providers, Mapping):
        raise ShareError("SHARE_CONFIG_INVALID", "provider-share config must contain providers")
    normalized_providers: dict[str, dict[str, Any]] = {}
    for provider_id, raw in providers.items():
        pid = _safe_id(provider_id, "provider id")
        assert pid is not None
        if not isinstance(raw, Mapping):
            raise ShareError("SHARE_CONFIG_INVALID", "provider entry must be an object")
        if set(raw) - PROVIDER_FIELDS:
            raise ShareError("SHARE_CONFIG_INVALID", "provider entry has unsupported fields")
        label = _text(raw.get("label", pid), "provider label", 80)
        engine = raw.get("engine", "claude-code")
        if engine not in ENGINES:
            raise ShareError("SHARE_CONFIG_INVALID", "provider engine is not supported")
        credential_env = raw.get("credentialEnv")
        if credential_env is not None and (not isinstance(credential_env, str) or not ENV_NAME_RE.fullmatch(credential_env)):
            raise ShareError("SHARE_CONFIG_INVALID", "provider credentialEnv must be an environment variable name")
        owner_profile = raw.get("ownerProfileId")
        owner_provider = raw.get("ownerProviderId")
        if owner_profile is not None and (not isinstance(owner_profile, str) or not ID_RE.fullmatch(owner_profile)):
            raise ShareError("SHARE_CONFIG_INVALID", "provider ownerProfileId is invalid")
        if owner_provider is not None and (not isinstance(owner_provider, str) or not ID_RE.fullmatch(owner_provider)):
            raise ShareError("SHARE_CONFIG_INVALID", "provider ownerProviderId is invalid")
        normalized_providers[pid] = {"label": label, "engine": engine, "credentialEnv": credential_env,
                                     "ownerProfileId": owner_profile, "ownerProviderId": owner_provider}
    raw_shares = document.get("shares")
    if not isinstance(raw_shares, list) or len(raw_shares) > 64:
        raise ShareError("SHARE_CONFIG_INVALID", "provider-share config shares are invalid")
    shares = [_validate_share(item) for item in raw_shares]
    if len({item["shareId"] for item in shares}) != len(shares):
        raise ShareError("SHARE_CONFIG_INVALID", "share ids must be unique")
    for share in shares:
        if share["providerId"] not in normalized_providers:
            raise ShareError("SHARE_CONFIG_INVALID", "share references an unknown provider")
    # Rebuild with only allow-listed fields so unknown/private fields cannot
    # survive a read-modify-write of the config.
    return {
        "schemaVersion": SHARE_SCHEMA_VERSION,
        "providers": normalized_providers,
        "shares": shares,
    }


def load_share_config(path: str | os.PathLike[str]) -> dict[str, Any]:
    return _read_config(path)


def _write_config(path: str | os.PathLike[str], document: Mapping[str, Any]) -> None:
    normalized = _validate_config(document)
    target = Path(path).expanduser()
    with snapshot_file_lock(target):
        write_private_json_atomic(target, normalized)


def _find_share(document: Mapping[str, Any], share_id: str) -> dict[str, Any]:
    for share in document.get("shares", []):
        if share["shareId"] == share_id:
            return share
    raise ShareError("SHARE_NOT_FOUND", "provider share does not exist", category="config_invalid")


def _find_member(share: Mapping[str, Any], member_id: str) -> dict[str, Any]:
    for member in share.get("members", []):
        if member["memberId"] == member_id:
            return member
    raise ShareError("MEMBER_NOT_FOUND", "share member does not exist", category="config_invalid")


def _sanitize_share(share: Mapping[str, Any], provider: Mapping[str, Any]) -> dict[str, Any]:
    # Never include credentialEnv, endpoint, credential value or member notes.
    return {
        "shareId": share["shareId"],
        "ownerAccountId": share["ownerAccountId"],
        "provider": {
            "id": share["providerId"],
            "label": provider.get("label", share["providerId"]),
            "engine": provider.get("engine", "claude-code"),
        },
        "models": list(share["models"]),
        "status": share["status"],
        "expiresAt": share.get("expiresAt"),
        "members": [
            {
                "memberId": member["memberId"],
                "status": member["status"],
                "expiresAt": member.get("expiresAt"),
                "budget": dict(member["budget"]),
            }
            for member in share["members"]
        ],
    }


def share_set(
    config_path: str | os.PathLike[str],
    *,
    share_id: str,
    owner_account_id: str,
    provider_id: str,
    label: str,
    engine: str,
    credential_env: str,
    models: Sequence[str],
    expires_at: Any = None,
    owner_profile_id: str | None = None,
    owner_provider_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    share_id = _safe_id(share_id, "share id", required=True)  # type: ignore[assignment]
    owner = _safe_id(owner_account_id, "share owner", required=True)
    provider_id = _safe_id(provider_id, "share provider", required=True)
    assert share_id and owner and provider_id
    normalized_models = [_model_id(item) for item in models]
    if not normalized_models or len(set(normalized_models)) != len(normalized_models):
        raise ShareError("SHARE_CONFIG_INVALID", "share models must be unique and nonempty")
    if engine not in ENGINES:
        raise ShareError("SHARE_CONFIG_INVALID", "provider engine is not supported")
    if not isinstance(credential_env, str) or not ENV_NAME_RE.fullmatch(credential_env):
        raise ShareError("SHARE_CONFIG_INVALID", "credentialEnv must be an environment variable name")
    target = Path(config_path).expanduser()
    with snapshot_file_lock(target):
        if target.exists():
            document = _read_config(target)
        else:
            document = _base_config()
        existing_provider = document["providers"].get(provider_id, {})
        if owner_profile_id is None:
            owner_profile_id = existing_provider.get("ownerProfileId")
        if owner_provider_id is None:
            owner_provider_id = existing_provider.get("ownerProviderId")
        document["providers"][provider_id] = {
            "label": _text(label, "provider label", 80),
            "engine": engine,
            "credentialEnv": credential_env,
            "ownerProfileId": owner_profile_id,
            "ownerProviderId": owner_provider_id,
        }
        share = next((item for item in document["shares"] if item["shareId"] == share_id), None)
        if share is None:
            share = {
                "shareId": share_id,
                "ownerAccountId": owner,
                "providerId": provider_id,
                "models": normalized_models,
                "status": "active",
                "expiresAt": _parse_time(expires_at, "share expiresAt"),
                "members": [],
            }
            document["shares"].append(share)
        else:
            share["ownerAccountId"] = owner
            share["providerId"] = provider_id
            share["models"] = normalized_models
            share["expiresAt"] = _parse_time(expires_at, "share expiresAt")
        _validate_config(document)
        write_private_json_atomic(target, document)
    return _sanitize_share(share, document["providers"][provider_id])


def member_set(
    config_path: str | os.PathLike[str],
    *,
    share_id: str,
    member_id: str,
    unit: str = "tokens",
    limit: Any,
    window_days: int = 7,
    status: str = "active",
    expires_at: Any = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    share_id = _safe_id(share_id, "share id", required=True)  # type: ignore[assignment]
    member_id = _safe_id(member_id, "member id", required=True)  # type: ignore[assignment]
    assert share_id and member_id
    target = Path(config_path).expanduser()
    with snapshot_file_lock(target):
        document = _read_config(target)
        share = _find_share(document, share_id)
        budget = _validate_budget({"unit": unit, "limit": limit, "windowDays": window_days})
        member = next((item for item in share["members"] if item["memberId"] == member_id), None)
        timestamp = _iso(now or _utcnow())
        if member is None:
            member = {
                "memberId": member_id,
                "status": status,
                "expiresAt": _parse_time(expires_at, "member expiresAt"),
                "revokedAt": timestamp if status == "revoked" else None,
                "grantedAt": timestamp,
                "budget": budget,
            }
            share["members"].append(member)
        else:
            member["status"] = status
            member["budget"] = budget
            member["expiresAt"] = _parse_time(expires_at, "member expiresAt")
            if status == "revoked":
                member["revokedAt"] = member.get("revokedAt") or timestamp
            elif status == "active":
                member["revokedAt"] = None
        _validate_config(document)
        write_private_json_atomic(target, document)
    return {
        "shareId": share_id,
        "member": {
            "memberId": member["memberId"],
            "status": member["status"],
            "expiresAt": member["expiresAt"],
            "revokedAt": member["revokedAt"],
            "budget": dict(member["budget"]),
        },
    }


def revoke(
    config_path: str | os.PathLike[str],
    *,
    share_id: str,
    member_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    target = Path(config_path).expanduser()
    timestamp = _iso(now or _utcnow())
    with snapshot_file_lock(target):
        document = _read_config(target)
        share = _find_share(document, share_id)
        if member_id is None:
            share["status"] = "revoked"
            for member in share["members"]:
                member["status"] = "revoked"
                member["revokedAt"] = member.get("revokedAt") or timestamp
        else:
            member = _find_member(share, _safe_id(member_id, "member id", required=True) or "")
            member["status"] = "revoked"
            member["revokedAt"] = member.get("revokedAt") or timestamp
        _validate_config(document)
        write_private_json_atomic(target, document)
    return _sanitize_share(share, document["providers"][share["providerId"]])


def _state_path(path: str | os.PathLike[str]) -> Path:
    return Path(path).expanduser()


def _open_state(path: str | os.PathLike[str], *, create: bool) -> sqlite3.Connection | None:
    target = _state_path(path)
    if target.exists() and target.is_symlink():
        raise ShareError("SHARE_STATE_INVALID", "provider-share state must not be a symlink")
    if not target.exists():
        if not create:
            return None
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        connection = sqlite3.connect(str(target), timeout=30.0, isolation_level=None)
    except sqlite3.Error:
        raise ShareError("SHARE_STATE_INVALID", "provider-share state is unreadable") from None
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA busy_timeout=30000")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=DELETE")
        connection.execute("PRAGMA synchronous=FULL")
        if create:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS share_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS share_receipts(
                    receipt_id TEXT PRIMARY KEY,
                    logical_key TEXT UNIQUE,
                    content_hash TEXT NOT NULL,
                    share_id TEXT NOT NULL,
                    owner_account_id TEXT NOT NULL,
                    member_id TEXT NOT NULL,
                    provider_id TEXT NOT NULL,
                    model TEXT NOT NULL,
                    engine TEXT NOT NULL,
                    input_tokens INTEGER NOT NULL,
                    output_tokens INTEGER NOT NULL,
                    cache_read_tokens INTEGER,
                    cache_create_tokens INTEGER,
                    cost_amount REAL,
                    cost_currency TEXT,
                    status TEXT NOT NULL,
                    at TEXT NOT NULL,
                    recorded_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS share_events(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL,
                    share_id TEXT NOT NULL,
                    member_id TEXT,
                    model TEXT,
                    outcome TEXT NOT NULL,
                    code TEXT,
                    at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS share_admissions(
                    ticket_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL UNIQUE,
                    receipt_id TEXT NOT NULL UNIQUE,
                    share_id TEXT NOT NULL,
                    member_id TEXT NOT NULL,
                    provider_id TEXT NOT NULL,
                    model TEXT NOT NULL,
                    profile_id TEXT NOT NULL,
                    owner_provider_id TEXT NOT NULL,
                    state TEXT NOT NULL,
                    claimed_at TEXT NOT NULL,
                    completed_at TEXT,
                    error_code TEXT
                );
                CREATE INDEX IF NOT EXISTS share_receipts_budget_idx
                    ON share_receipts(share_id, member_id, status, at);
                """
            )
            connection.execute("INSERT OR IGNORE INTO share_meta(key,value) VALUES('schemaVersion',?)", (str(SHARE_STATE_SCHEMA_VERSION),))
            os.chmod(target, 0o600)
        else:
            row = connection.execute("SELECT value FROM share_meta WHERE key='schemaVersion'").fetchone()
            if row is None or str(row[0]) != str(SHARE_STATE_SCHEMA_VERSION):
                raise ShareError("SHARE_STATE_INVALID", "provider-share state has an unsupported schema")
    except sqlite3.Error:
        connection.close()
        raise ShareError("SHARE_STATE_INVALID", "provider-share state schema is invalid") from None
    return connection


def _window(now: datetime, days: int) -> tuple[str, str]:
    current = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    start = current - timedelta(days=days - 1)
    end = current + timedelta(days=1)
    return _iso(start), _iso(end)


def _expired(value: Any, now: datetime, label: str) -> bool:
    if not value:
        return False
    parsed = _parse_time(value, label)
    if parsed is None:
        return False
    try:
        return datetime.fromisoformat(parsed.replace("Z", "+00:00")) <= now
    except ValueError:
        return False


def _share_usable(share: Mapping[str, Any], now: datetime) -> str | None:
    if share.get("status") == "revoked":
        return "SHARE_REVOKED"
    if share.get("status") == "paused":
        return "SHARE_PAUSED"
    if _expired(share.get("expiresAt"), now, "share expiry"):
        return "SHARE_EXPIRED"
    return None


def _member_usable(member: Mapping[str, Any], now: datetime) -> str | None:
    if member.get("status") == "revoked":
        return "MEMBER_REVOKED"
    if member.get("status") == "paused":
        return "MEMBER_PAUSED"
    if _expired(member.get("expiresAt"), now, "member expiry"):
        return "MEMBER_EXPIRED"
    return None


def _sum_usage(
    connection: sqlite3.Connection | None,
    share_id: str,
    member_id: str,
    unit: str,
    now: datetime,
    window_days: int,
) -> dict[str, Any]:
    start, end = _window(now, window_days)
    if connection is None:
        return {"available": True, "used": 0, "windowStart": start, "windowEnd": end, "unknown": False}
    rows = connection.execute(
        "SELECT * FROM share_receipts WHERE share_id=? AND member_id=? AND status='billed' AND at>=? AND at<?",
        (share_id, member_id, start, end),
    ).fetchall()
    if unit == "tokens":
        used = 0
        for row in rows:
            if row["input_tokens"] is None or row["output_tokens"] is None:
                return {"available": False, "used": None, "windowStart": start, "windowEnd": end, "unknown": True}
            used += int(row["input_tokens"]) + int(row["output_tokens"])
        return {"available": True, "used": used, "windowStart": start, "windowEnd": end, "unknown": False}
    used_money = 0.0
    for row in rows:
        if row["cost_amount"] is None or row["cost_currency"] != unit:
            return {"available": False, "used": None, "windowStart": start, "windowEnd": end, "unknown": True}
        used_money += float(row["cost_amount"])
    return {"available": True, "used": round(used_money, 12), "windowStart": start, "windowEnd": end, "unknown": False}


def _sum_model_usage(
    connection: sqlite3.Connection | None,
    share_id: str,
    member_id: str,
    now: datetime,
    window_days: int,
) -> dict[str, Any]:
    start, end = _window(now, window_days)
    if connection is None:
        return {"available": True, "models": {}, "total": 0, "windowStart": start, "windowEnd": end}
    rows = connection.execute(
        "SELECT model,input_tokens,output_tokens FROM share_receipts "
        "WHERE share_id=? AND member_id=? AND status='billed' AND at>=? AND at<?",
        (share_id, member_id, start, end),
    ).fetchall()
    models: dict[str, int] = {}
    total = 0
    for row in rows:
        if row["input_tokens"] is None or row["output_tokens"] is None:
            return {"available": False, "models": {}, "total": None, "windowStart": start, "windowEnd": end}
        amount = int(row["input_tokens"]) + int(row["output_tokens"])
        models[row["model"]] = models.get(row["model"], 0) + amount
        total += amount
    return {"available": True, "models": models, "total": total, "windowStart": start, "windowEnd": end}


def _budget_status(
    share: Mapping[str, Any],
    member: Mapping[str, Any],
    connection: sqlite3.Connection | None,
    now: datetime,
) -> dict[str, Any]:
    budget = member["budget"]
    if budget.get("kind") == "ratio":
        usage = _sum_model_usage(connection, share["shareId"], member["memberId"], now, budget["windowDays"])
        available = usage["available"]
        total = usage["total"]
        rules = []
        for rule in budget["rules"]:
            model = rule["models"][0]
            tokens = usage["models"].get(model) if available else None
            percent = (tokens / total * 100) if (available and total and tokens is not None) else None
            would_block = budget["enabled"] and rule["maxPercent"] < 100 and (
                total is None or (total > 0 and tokens is not None and tokens * 100 >= total * rule["maxPercent"])
            )
            rules.append({
                "id": rule["id"], "models": list(rule["models"]), "tokens": tokens,
                "usedPercent": percent, "limitPercent": rule["maxPercent"],
                "wouldBlock": bool(would_block), "blocked": bool(would_block),
            })
        return {
            "kind": "ratio", "basis": "member-input-output-7d", "enabled": budget["enabled"],
            "unit": "ratio", "limit": None, "used": total, "remaining": None,
            "windowDays": budget["windowDays"], "windowStart": usage["windowStart"],
            "windowEnd": usage["windowEnd"], "available": available, "blocked": any(rule["blocked"] for rule in rules),
            "totalTokens": total, "modelUsage": [{"model": key, "tokens": value} for key, value in sorted(usage["models"].items())],
            "rules": rules, "recommendedModel": budget.get("recommendedModel"),
        }
    usage = _sum_usage(connection, share["shareId"], member["memberId"], budget["unit"], now, budget["windowDays"])
    available = usage["available"]
    used = usage["used"]
    limit = budget["limit"]
    remaining = None if used is None else max(0, limit - used)
    return {
        "unit": budget["unit"],
        "limit": limit,
        "used": used,
        "remaining": remaining,
        "windowDays": budget["windowDays"],
        "windowStart": usage["windowStart"],
        "windowEnd": usage["windowEnd"],
        "available": available,
        "blocked": bool(available and used is not None and used >= limit),
    }


def _resolve(
    document: Mapping[str, Any],
    state: sqlite3.Connection | None,
    *,
    share_id: str,
    member_id: str | None,
    account_id: str | None,
    now: datetime,
    require_member: bool = False,
) -> tuple[dict[str, Any], dict[str, Any] | None, str]:
    share = _find_share(document, share_id)
    provider = document["providers"][share["providerId"]]
    reason = _share_usable(share, now)
    if reason:
        raise ShareError(reason, "provider share is not usable", category="selection_invalid")
    if member_id is None:
        if account_id is None:
            if require_member:
                raise ShareError("ACCOUNT_REQUIRED", "select requires a member or account", category="config_invalid")
            member_id = None
        elif account_id == share["ownerAccountId"]:
            return share, None, "owner"
        else:
            member = next((item for item in share["members"] if item["memberId"] == account_id), None)
            if member is None:
                raise ShareError("CROSS_ACCOUNT_DENIED", "account is not the share owner or an authorized member", category="selection_invalid")
            reason = _member_usable(member, now)
            if reason:
                raise ShareError(reason, "share member is not usable", category="selection_invalid")
            return share, member, "member"
    if member_id is not None:
        if account_id is not None and account_id != member_id:
            raise ShareError("CROSS_ACCOUNT_DENIED", "account does not match the authorized member", category="selection_invalid")
        member = _find_member(share, member_id)
        reason = _member_usable(member, now)
        if reason:
            raise ShareError(reason, "share member is not usable", category="selection_invalid")
        return share, member, "member"
    return share, None, "owner"


def _audit(
    state_path: str | os.PathLike[str],
    *,
    kind: str,
    share_id: str,
    member_id: str | None,
    model: str | None,
    outcome: str,
    code: str | None,
    now: datetime,
) -> None:
    connection = _open_state(state_path, create=True)
    assert connection is not None
    try:
        connection.execute(
            "INSERT INTO share_events(kind,share_id,member_id,model,outcome,code,at) VALUES(?,?,?,?,?,?,?)",
            (kind, share_id, member_id, model, outcome, code, _iso(now)),
        )
    finally:
        connection.close()


def issue_principal(
    config_path: str | os.PathLike[str],
    auth_key_path: str | os.PathLike[str],
    *,
    account_id: str,
    share_id: str,
    model: str,
    expires_at: Any = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Issue a short-lived authenticated-account principal token.

    This is the synthetic stand-in for the account authentication service.  A
    real deployment must replace it with the authenticated login boundary; the
    key is owner-local and is never returned or placed in the state ledger.
    """
    now = now or _utcnow()
    account = _safe_id(account_id, "account id", required=True)
    share_id = _safe_id(share_id, "share id", required=True)
    assert account is not None and share_id is not None
    document = _read_config(config_path)
    share = _find_share(document, share_id)
    if model not in share["models"]:
        raise ShareError("MODEL_NOT_SHARED", "model is not in this share's explicit allowlist", category="selection_invalid")
    if account != share["ownerAccountId"]:
        _find_member(share, account)
    expiry = _parse_time(expires_at, "principal expiresAt") or _iso(now + timedelta(minutes=5))
    try:
        expiry_dt = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
    except ValueError:
        raise ShareError("SHARE_CONFIG_INVALID", "principal expiresAt is invalid") from None
    if expiry_dt <= now:
        raise ShareError("AUTHENTICATION_EXPIRED", "principal expiry is not in the future", category="selection_invalid")
    key = _load_auth_key(auth_key_path)
    token = _sign_token(key, {
        "version": 1, "kind": "principal", "accountId": account,
        "shareId": share_id, "providerId": share["providerId"], "model": model, "expiresAt": expiry,
        "issuedAt": _iso(now),
    })
    return {
        "schemaVersion": SHARE_SCHEMA_VERSION,
        "interfaceVersion": SHARE_INTERFACE_VERSION,
        "ok": True,
        "principal": token,
        "accountId": account,
        "shareId": share_id,
        "model": model,
        "expiresAt": expiry,
    }


def authorize_execution(
    config_path: str | os.PathLike[str],
    state_path: str | os.PathLike[str],
    auth_key_path: str | os.PathLike[str],
    execution_ticket: str,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Verify an execution ticket and its current share/member admission.

    The runner calls this before starting a native model.  It returns only
    credential-free provider/model/budget facts; the ticket never contains a
    credential or endpoint.
    """
    now = now or _utcnow()
    claims = _verify_token(_load_auth_key(auth_key_path), execution_ticket, kind="execution", now=now)
    document = _read_config(config_path)
    share = _find_share(document, str(claims["shareId"]))
    provider = document["providers"][share["providerId"]]
    if claims.get("providerId") != share["providerId"]:
        raise ShareError("AUTHENTICATION_MISMATCH", "execution ticket provider does not match the share", category="selection_invalid")
    member = _find_member(share, _safe_id(claims["memberId"], "member id", required=True) or "")
    reason = _share_usable(share, now)
    if reason:
        raise ShareError(reason, "provider share is not usable", category="selection_invalid")
    reason = _member_usable(member, now)
    if reason:
        raise ShareError(reason, "share member is not usable", category="selection_invalid")
    model = _model_id(claims["model"])
    if model not in share["models"]:
        raise ShareError("MODEL_NOT_SHARED", "execution ticket model is not in the share allowlist", category="selection_invalid")
    ticket_id = _safe_id(claims.get("ticketId"), "ticket id", required=True)
    task_id = _safe_id(claims.get("taskId"), "task id", required=True)
    owner_profile = provider.get("ownerProfileId")
    owner_provider = provider.get("ownerProviderId")
    if not owner_profile or not owner_provider:
        raise ShareError("OWNER_PROFILE_UNBOUND", "share provider has no owner-local profile binding", category="selection_invalid")
    if claims.get("ownerProfileId") not in {None, owner_profile} or claims.get("ownerProviderId") not in {None, owner_provider}:
        raise ShareError("AUTHENTICATION_MISMATCH", "execution ticket owner binding does not match the share", category="selection_invalid")
    connection = _open_state(state_path, create=False)
    try:
        budget = _budget_status(share, member, connection, now)
    finally:
        if connection is not None:
            connection.close()
    if not budget["available"]:
        raise ShareError("BUDGET_UNAVAILABLE", "member budget cannot be determined", category="selection_invalid")
    if budget.get("kind") == "ratio":
        rule = next((item for item in budget["rules"] if model in item["models"]), None)
        blocked = bool(rule and rule["blocked"])
    else:
        blocked = bool(budget["blocked"])
    if blocked:
        raise ShareError("MEMBER_BUDGET_EXCEEDED", "member model budget is exhausted", category="selection_invalid")
    return {
        "shareId": share["shareId"],
        "ownerAccountId": share["ownerAccountId"],
        "memberId": member["memberId"],
        "providerId": share["providerId"],
        "providerLabel": provider["label"],
        "engine": provider["engine"],
        "model": model,
        "budget": budget,
        "ticketId": ticket_id,
        "taskId": task_id,
        "ownerProfileId": owner_profile,
        "ownerProviderId": owner_provider,
        "claims": {"admittedAt": claims.get("admittedAt"), "expiresAt": claims.get("expiresAt")},
    }


def claim_execution(
    config_path: str | os.PathLike[str],
    state_path: str | os.PathLike[str],
    auth_key_path: str | os.PathLike[str],
    execution_ticket: str,
    *,
    receipt_id: str,
    profile_id: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Atomically bind one ticket/task/receipt/profile to one execution.

    The claim is written before the model starts.  A second runner (including
    another process) sees TICKET_ALREADY_USED or RECEIPT_ALREADY_BOUND and must
    not construct a model service.  Budget and revocation are rechecked inside
    the same BEGIN IMMEDIATE transaction as the claim.
    """
    now = now or _utcnow()
    admission = authorize_execution(config_path, state_path, auth_key_path, execution_ticket, now=now)
    rid = _safe_id(receipt_id, "receipt id", required=True)
    profile = _safe_id(profile_id, "profile id", required=True)
    assert rid is not None and profile is not None
    if profile != admission["ownerProfileId"]:
        raise ShareError("OWNER_PROFILE_MISMATCH", "runner profile does not match the owner-local binding", category="selection_invalid")
    document = _read_config(config_path)
    share = _find_share(document, admission["shareId"])
    member = _find_member(share, admission["memberId"])
    connection = _open_state(state_path, create=True)
    assert connection is not None
    try:
        connection.execute("BEGIN IMMEDIATE")
        for column, value, code in (
            ("ticket_id", admission["ticketId"], "TICKET_ALREADY_USED"),
            ("task_id", admission["taskId"], "TASK_ALREADY_BOUND"),
            ("receipt_id", rid, "RECEIPT_ALREADY_BOUND"),
        ):
            existing = connection.execute(f"SELECT * FROM share_admissions WHERE {column}=?", (value,)).fetchone()
            if existing is not None:
                raise ShareError(code, "execution ticket/task/receipt is already bound", category="selection_invalid")
        if connection.execute("SELECT 1 FROM share_receipts WHERE receipt_id=?", (rid,)).fetchone() is not None:
            raise ShareError("RECEIPT_ALREADY_RECORDED", "receipt id has already been settled", category="selection_invalid")
        current = _budget_status(share, member, connection, now)
        if not current["available"]:
            raise ShareError("BUDGET_UNAVAILABLE", "member budget cannot be determined", category="selection_invalid")
        if current.get("kind") == "ratio":
            rule = next((item for item in current["rules"] if admission["model"] in item["models"]), None)
            blocked = bool(rule and rule["blocked"])
        else:
            blocked = bool(current["blocked"])
        if blocked:
            raise ShareError("MEMBER_BUDGET_EXCEEDED", "member model budget is exhausted", category="selection_invalid")
        connection.execute(
            "INSERT INTO share_admissions(ticket_id,task_id,receipt_id,share_id,member_id,provider_id,model,profile_id,owner_provider_id,state,claimed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (admission["ticketId"], admission["taskId"], rid, admission["shareId"], admission["memberId"],
             admission["providerId"], admission["model"], profile, admission["ownerProviderId"], "claimed", _iso(now)),
        )
        connection.execute("COMMIT")
    except ShareError:
        connection.execute("ROLLBACK")
        raise
    except sqlite3.Error:
        connection.execute("ROLLBACK")
        raise ShareError("SHARE_STATE_INVALID", "admission transaction failed", category="state_invalid") from None
    finally:
        connection.close()
    return {**admission, "receiptId": rid, "profileId": profile, "state": "claimed"}


def complete_admission(
    state_path: str | os.PathLike[str],
    ticket_id: str,
    receipt_id: str,
    *,
    failed: bool = False,
    error_code: str | None = None,
    now: datetime | None = None,
) -> None:
    connection = _open_state(state_path, create=False)
    if connection is None:
        return
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "UPDATE share_admissions SET state=?, completed_at=?, error_code=? WHERE ticket_id=? AND receipt_id=? AND state='claimed'",
            ("failed" if failed else "completed", _iso(now or _utcnow()), error_code, ticket_id, receipt_id),
        )
        connection.execute("COMMIT")
    finally:
        connection.close()


def status(
    config_path: str | os.PathLike[str],
    state_path: str | os.PathLike[str],
    *,
    share_id: str,
    member_id: str | None = None,
    account_id: str | None = None,
    principal_token: str | None = None,
    auth_key_path: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or _utcnow()
    document = _read_config(config_path)
    share = _find_share(document, share_id)
    provider = document["providers"][share["providerId"]]
    if principal_token is not None:
        if auth_key_path is None:
            raise ShareError("AUTH_KEY_REQUIRED", "status with a principal requires --auth-key", category="config_invalid")
        claims = _verify_token(_load_auth_key(auth_key_path), principal_token, kind="principal", now=now)
        if claims["shareId"] != share_id:
            raise ShareError("AUTHENTICATION_MISMATCH", "principal share does not match", category="selection_invalid")
        member_id = _safe_id(claims["accountId"], "account id", required=True)
        account_id = None
    elif member_id is not None:
        raise ShareError("AUTHENTICATION_REQUIRED", "member status requires an authenticated principal", category="selection_invalid")
    elif account_id is not None and account_id != share["ownerAccountId"]:
        raise ShareError("AUTHENTICATION_REQUIRED", "member status requires an authenticated principal", category="selection_invalid")
    connection = _open_state(state_path, create=False)
    try:
        if member_id is None:
            return {
                "schemaVersion": SHARE_SCHEMA_VERSION,
                "interfaceVersion": SHARE_INTERFACE_VERSION,
                "ok": True,
                "share": _sanitize_share(share, provider),
                "reason": _share_usable(share, now),
            }
        member = _find_member(share, _safe_id(member_id, "member id", required=True) or "")
        budget = _budget_status(share, member, connection, now)
        return {
            "schemaVersion": SHARE_SCHEMA_VERSION,
            "interfaceVersion": SHARE_INTERFACE_VERSION,
            "ok": True,
            "shareId": share["shareId"],
            "providerId": share["providerId"],
            "providerLabel": provider["label"],
            "memberId": member["memberId"],
            "memberStatus": member["status"],
            "memberExpiresAt": member.get("expiresAt"),
            "shareStatus": share["status"],
            "sharedModels": list(share["models"]),
            "budget": budget,
            "reason": _share_usable(share, now) or _member_usable(member, now),
            "credential": {"source": "shared-provider", "present": True},
        }
    finally:
        if connection is not None:
            connection.close()


def select(
    config_path: str | os.PathLike[str],
    state_path: str | os.PathLike[str],
    *,
    share_id: str,
    model: str,
    member_id: str | None = None,
    account_id: str | None = None,
    principal_token: str | None = None,
    auth_key_path: str | os.PathLike[str] | None = None,
    task_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or _utcnow()
    document = _read_config(config_path)
    share = _find_share(document, share_id)
    provider = document["providers"][share["providerId"]]
    key: bytes | None = None
    if principal_token is not None:
        if auth_key_path is None:
            raise ShareError("AUTH_KEY_REQUIRED", "select with a principal requires --auth-key", category="config_invalid")
        key = _load_auth_key(auth_key_path)
        claims = _verify_token(key, principal_token, kind="principal", now=now)
        if claims["shareId"] != share_id:
            raise ShareError("AUTHENTICATION_MISMATCH", "principal share does not match", category="selection_invalid")
        if member_id is not None or (account_id is not None and account_id != claims["accountId"]):
            raise ShareError("AUTHENTICATION_MISMATCH", "caller identity does not match the principal", category="selection_invalid")
        member_id = _safe_id(claims["accountId"], "account id", required=True)
        account_id = None
    elif member_id is not None:
        raise ShareError("AUTHENTICATION_REQUIRED", "member select requires an authenticated principal", category="selection_invalid")
    elif account_id is not None and account_id != share["ownerAccountId"]:
        raise ShareError("AUTHENTICATION_REQUIRED", "member select requires an authenticated principal", category="selection_invalid")
    _share, member, role = _resolve(
        document, None, share_id=share_id, member_id=member_id, account_id=account_id,
        now=now, require_member=False,
    )
    if model not in share["models"]:
        raise ShareError("MODEL_NOT_SHARED", "model is not in this share's explicit allowlist", category="selection_invalid")
    connection = _open_state(state_path, create=False)
    try:
        resolved_member_id = member["memberId"] if member is not None else None
        authorization: dict[str, Any] = {"role": role, "memberId": resolved_member_id}
        if member is not None:
            budget = _budget_status(share, member, connection, now)
            authorization.update(budget)
            if not budget["available"]:
                raise ShareError(
                    "BUDGET_UNAVAILABLE",
                    "member budget cannot be determined from the existing ledger",
                    category="selection_invalid",
                    detail="missing token or cost facts; refusing a new request",
                )
            if budget.get("kind") == "ratio":
                rule = next((item for item in budget["rules"] if model in item["models"]), None)
                if rule is not None and rule["blocked"]:
                    raise ShareError(
                        "MEMBER_BUDGET_EXCEEDED",
                        "member model ratio limit is reached",
                        category="selection_invalid",
                        detail=f"model={model} usedPercent={rule['usedPercent']} limitPercent={rule['limitPercent']}",
                    )
            elif budget["blocked"]:
                raise ShareError(
                    "MEMBER_BUDGET_EXCEEDED",
                    "member model budget is exhausted",
                    category="selection_invalid",
                    detail=f"used={budget['used']} limit={budget['limit']} unit={budget['unit']}",
                )
        else:
            authorization.update({"unit": None, "limit": None, "used": None, "remaining": None, "exempt": "owner"})
        ticket = None
        if member is not None:
            assert key is not None
            ticket_expiry = _iso(now + timedelta(minutes=5))
            ticket_id = uuid.uuid4().hex
            claim_task_id = _safe_id(task_id, "task id", required=False) or ticket_id
            ticket = _sign_token(key, {
                "version": 1, "kind": "execution", "ticketId": ticket_id,
                "taskId": claim_task_id, "shareId": share["shareId"],
                "memberId": member["memberId"], "accountId": member["memberId"],
                "providerId": share["providerId"], "model": model,
                "ownerProfileId": provider.get("ownerProfileId"),
                "ownerProviderId": provider.get("ownerProviderId"),
                "admittedAt": _iso(now), "expiresAt": ticket_expiry,
            })
            authorization["ticketExpiresAt"] = ticket_expiry
            authorization["ticketId"] = ticket_id
            authorization["taskId"] = claim_task_id
        return {
            "schemaVersion": SHARE_SCHEMA_VERSION,
            "interfaceVersion": SHARE_INTERFACE_VERSION,
            "ok": True,
            "shareId": share["shareId"],
            "providerId": share["providerId"],
            "providerLabel": provider["label"],
            "engine": provider["engine"],
            "model": model,
            "credential": {"source": "shared-provider", "present": True, "ownerLocalOnly": True},
            "authorization": authorization,
            "executionTicket": ticket,
            "route": {"kind": "provider-share", "shareId": share["shareId"], "memberId": resolved_member_id},
        }
    finally:
        if connection is not None:
            connection.close()


def _failed_status(raw: Mapping[str, Any], explicit: str | None) -> bool:
    if explicit == "failed":
        return True
    if explicit == "billed":
        return False
    status = raw.get("status")
    if isinstance(status, str) and status.lower() in {"failed", "error", "cancelled"}:
        return True
    if raw.get("ok") is False or raw.get("success") is False:
        return True
    return False


def _receipt_content(receipt: Mapping[str, Any], share_id: str, member_id: str, model: str) -> str:
    # ``contentHash`` from the shared usage-ledger normalizer is based on
    # execution facts, not on a later price lookup or receive timestamp.
    payload = {
        "shareId": share_id,
        "memberId": member_id,
        "model": model,
        "contentHash": receipt.get("contentHash"),
        "usage": receipt.get("usage"),
        "reportedCost": receipt.get("reportedCost"),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _normalize_record_receipt(
    raw: Mapping[str, Any],
    *,
    member_id: str,
    share: Mapping[str, Any],
    provider: Mapping[str, Any],
    fallback_model: str | None,
    receipt_id: str | None,
    now: datetime,
) -> dict[str, Any]:
    fallback = {
        "account": member_id,
        "project": "provider-share",
        "task": share["shareId"],
        "engine": provider["engine"],
        "provider": share["providerId"],
    }
    if fallback_model:
        fallback["model"] = fallback_model
    if receipt_id:
        fallback["receipt_id"] = receipt_id
    try:
        normalized = normalize_receipt(raw, fallback=fallback, now=now)
    except LedgerError as exc:
        raise ShareError(exc.code, str(exc), category="config_invalid", detail=exc.detail) from None
    if normalized["accountId"] != member_id:
        raise ShareError("CROSS_ACCOUNT_DENIED", "receipt account does not match the authorized member", category="selection_invalid")
    if normalized.get("providerId") != share["providerId"]:
        raise ShareError("PROVIDER_MISMATCH", "receipt provider does not match the share", category="selection_invalid")
    if normalized["model"] not in share["models"]:
        raise ShareError("MODEL_NOT_SHARED", "receipt model is not in the share allowlist", category="selection_invalid")
    return normalized


def record(
    config_path: str | os.PathLike[str],
    state_path: str | os.PathLike[str],
    *,
    share_id: str,
    member_id: str | None = None,
    receipt: Mapping[str, Any] | None = None,
    receipt_file: str | os.PathLike[str] | None = None,
    model: str | None = None,
    receipt_id: str | None = None,
    status_value: str | None = None,
    principal_token: str | None = None,
    execution_ticket: str | None = None,
    auth_key_path: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or _utcnow()
    claims: Mapping[str, Any] | None = None
    ticket_id: str | None = None
    if execution_ticket is not None:
        if auth_key_path is None:
            raise ShareError("AUTH_KEY_REQUIRED", "execution ticket requires --auth-key", category="config_invalid")
        claims = _verify_token(_load_auth_key(auth_key_path), execution_ticket, kind="execution", now=now, allow_expired=True)
        if claims["shareId"] != share_id:
            raise ShareError("AUTHENTICATION_MISMATCH", "execution ticket share does not match", category="selection_invalid")
        member_id = _safe_id(claims["memberId"], "member id", required=True)
        model = _model_id(claims["model"])
        ticket_id = claims.get("ticketId") if isinstance(claims.get("ticketId"), str) else None
    elif principal_token is not None:
        if auth_key_path is None:
            raise ShareError("AUTH_KEY_REQUIRED", "principal requires --auth-key", category="config_invalid")
        claims = _verify_token(_load_auth_key(auth_key_path), principal_token, kind="principal", now=now, allow_expired=True)
        if claims["shareId"] != share_id:
            raise ShareError("AUTHENTICATION_MISMATCH", "principal share does not match", category="selection_invalid")
        if member_id is not None and member_id != claims["accountId"]:
            raise ShareError("AUTHENTICATION_MISMATCH", "caller member does not match principal", category="selection_invalid")
        member_id = _safe_id(claims["accountId"], "member id", required=True)
    else:
        raise ShareError("AUTHENTICATION_REQUIRED", "record requires an authenticated principal or execution ticket", category="selection_invalid")
    if receipt is None and receipt_file is not None:
        raw_receipts = load_receipts(receipt_file)
        if len(raw_receipts) != 1:
            raise ShareError("RECEIPT_INVALID", "record accepts one receipt per call", category="config_invalid")
        receipt = raw_receipts[0]
    if not isinstance(receipt, Mapping):
        raise ShareError("RECEIPT_INVALID", "receipt is missing", category="config_invalid")
    document = _read_config(config_path)
    share = _find_share(document, share_id)
    provider = document["providers"][share["providerId"]]
    member = _find_member(share, member_id)
    if claims is not None and claims.get("providerId") != share["providerId"]:
        raise ShareError("AUTHENTICATION_MISMATCH", "trusted execution provider does not match the share", category="selection_invalid")
    late_reasons = [reason for reason in (_share_usable(share, now), _member_usable(member, now)) if reason]
    failed = _failed_status(receipt, status_value)
    if model is None and len(share["models"]) == 1:
        model = share["models"][0]
    normalized = _normalize_record_receipt(
        receipt, member_id=member_id, share=share, provider=provider,
        fallback_model=model, receipt_id=receipt_id, now=now,
    )
    if execution_ticket is not None and claims is not None and normalized["model"] != claims.get("model"):
        raise ShareError("AUTHENTICATION_MISMATCH", "execution ticket model does not match the receipt", category="selection_invalid")
    rid = _safe_id(receipt_id or normalized.get("receiptId"), "receipt id", required=True)
    assert rid is not None
    content_hash = _receipt_content(normalized, share["shareId"], member_id, normalized["model"])
    usage = normalized.get("usage") or {}
    input_tokens = usage.get("inputTokens")
    output_tokens = usage.get("outputTokens")
    cache_read = usage.get("cacheReadTokens")
    cache_create = usage.get("cacheCreateTokens")
    reported = normalized.get("reportedCost")
    claimed_cost = None
    if isinstance(reported, Mapping) and reported.get("kind") == "actual-cost" and reported.get("currency") in {"USD", "CNY"}:
        claimed_cost = reported
    budget = member["budget"]
    billed = not failed
    if billed:
        if not isinstance(input_tokens, int) or not isinstance(output_tokens, int) or input_tokens < 0 or output_tokens < 0:
            raise ShareError("TOKENS_REQUIRED", "billed receipt must contain input and output token counts", category="config_invalid")
    logical_key = normalized.get("logicalKey")
    connection = _open_state(state_path, create=True)
    assert connection is not None
    try:
        connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute("SELECT * FROM share_receipts WHERE receipt_id=?", (rid,)).fetchone()
        if existing is not None:
            if existing["content_hash"] == content_hash:
                connection.execute("COMMIT")
                return {
                    "schemaVersion": SHARE_SCHEMA_VERSION,
                    "interfaceVersion": SHARE_INTERFACE_VERSION,
                    "ok": True,
                    "duplicate": True,
                    "billed": bool(existing["status"] == "billed"),
                    "late": bool(late_reasons),
                    "lateReasons": late_reasons,
                    "overBudget": False,
                    "receiptId": rid,
                    "budget": _budget_status(share, member, connection, now),
                }
            raise ShareError("RECEIPT_CONFLICT", "receipt id was reused with different content", category="config_invalid")
        if logical_key:
            logical = connection.execute("SELECT * FROM share_receipts WHERE logical_key=?", (logical_key,)).fetchone()
            if logical is not None:
                if logical["content_hash"] == content_hash:
                    connection.execute("COMMIT")
                    return {
                        "schemaVersion": SHARE_SCHEMA_VERSION,
                        "interfaceVersion": SHARE_INTERFACE_VERSION,
                        "ok": True,
                        "duplicate": True,
                        "billed": bool(logical["status"] == "billed"),
                        "late": bool(late_reasons),
                        "lateReasons": late_reasons,
                        "overBudget": False,
                        "receiptId": logical["receipt_id"],
                        "budget": _budget_status(share, member, connection, now),
                    }
                raise ShareError("RECEIPT_CONFLICT", "a different receipt for this task round already exists", category="config_invalid")
        if ticket_id:
            admission_row = connection.execute(
                "SELECT * FROM share_admissions WHERE ticket_id=?", (ticket_id,)
            ).fetchone()
            if admission_row is not None and admission_row["receipt_id"] != rid:
                raise ShareError("RECEIPT_BINDING_MISMATCH", "receipt does not match the claimed execution", category="selection_invalid")
        bound = connection.execute(
            "SELECT * FROM share_admissions WHERE receipt_id=?", (rid,)
        ).fetchone()
        if bound is not None and ticket_id and bound["ticket_id"] != ticket_id:
            raise ShareError("RECEIPT_ALREADY_BOUND", "receipt is bound to another execution ticket", category="selection_invalid")
        connection.execute(
            """INSERT INTO share_receipts(
                receipt_id, logical_key, content_hash, share_id, owner_account_id,
                member_id, provider_id, model, engine, input_tokens, output_tokens,
                cache_read_tokens, cache_create_tokens, cost_amount, cost_currency,
                status, at, recorded_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                rid, logical_key, content_hash, share["shareId"], share["ownerAccountId"],
                member_id, share["providerId"], normalized["model"], normalized.get("engine") or provider["engine"],
                input_tokens if isinstance(input_tokens, int) else 0,
                output_tokens if isinstance(output_tokens, int) else 0,
                cache_read if isinstance(cache_read, int) else None,
                cache_create if isinstance(cache_create, int) else None,
                claimed_cost["amount"] if claimed_cost else None,
                claimed_cost["currency"] if claimed_cost else None,
                "billed" if billed else "failed",
                normalized["at"], _iso(now),
            ),
        )
        connection.execute("COMMIT")
        after = _budget_status(share, member, connection, now)
        over_budget = bool(
            after.get("used") is not None and after.get("limit") is not None and after["used"] > after["limit"]
        ) or (after.get("kind") == "ratio" and any(rule.get("blocked") for rule in after.get("rules", [])))
        return {
            "schemaVersion": SHARE_SCHEMA_VERSION,
            "interfaceVersion": SHARE_INTERFACE_VERSION,
            "ok": True,
            "duplicate": False,
            "billed": billed,
            "late": bool(late_reasons),
            "lateReasons": late_reasons,
            "overBudget": over_budget,
            "receiptId": rid,
            "shareId": share["shareId"],
            "memberId": member_id,
            "providerId": share["providerId"],
            "model": normalized["model"],
            "tokens": {"inputTokens": input_tokens, "outputTokens": output_tokens},
            "budget": after,
        }
    except ShareError:
        connection.execute("ROLLBACK")
        raise
    except sqlite3.Error:
        connection.execute("ROLLBACK")
        raise ShareError("SHARE_STATE_INVALID", "provider-share state write failed") from None
    finally:
        connection.close()


def usage(
    config_path: str | os.PathLike[str],
    state_path: str | os.PathLike[str],
    *,
    share_id: str,
    member_id: str | None = None,
    account_id: str | None = None,
    principal_token: str | None = None,
    auth_key_path: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or _utcnow()
    document = _read_config(config_path)
    share = _find_share(document, share_id)
    if principal_token is not None:
        if auth_key_path is None:
            raise ShareError("AUTH_KEY_REQUIRED", "usage with a principal requires --auth-key", category="config_invalid")
        claims = _verify_token(_load_auth_key(auth_key_path), principal_token, kind="principal", now=now)
        if claims["shareId"] != share_id:
            raise ShareError("AUTHENTICATION_MISMATCH", "principal share does not match", category="selection_invalid")
        member_id = _safe_id(claims["accountId"], "member id", required=True)
    elif member_id is not None:
        raise ShareError("AUTHENTICATION_REQUIRED", "member usage requires an authenticated principal", category="selection_invalid")
    elif account_id is not None and account_id != share["ownerAccountId"]:
        raise ShareError("AUTHENTICATION_REQUIRED", "member usage requires an authenticated principal", category="selection_invalid")
    connection = _open_state(state_path, create=False)
    if connection is None:
        return {"schemaVersion": SHARE_SCHEMA_VERSION, "interfaceVersion": SHARE_INTERFACE_VERSION,
                "ok": True, "shareId": share_id, "receipts": []}
    try:
        if member_id:
            rows = connection.execute(
                "SELECT * FROM share_receipts WHERE share_id=? AND member_id=? ORDER BY at, receipt_id",
                (share_id, member_id),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT * FROM share_receipts WHERE share_id=? ORDER BY at, receipt_id",
                (share_id,),
            ).fetchall()
        return {
            "schemaVersion": SHARE_SCHEMA_VERSION,
            "interfaceVersion": SHARE_INTERFACE_VERSION,
            "ok": True,
            "shareId": share_id,
            "receipts": [{
                "receiptId": row["receipt_id"],
                "memberId": row["member_id"],
                "model": row["model"],
                "engine": row["engine"],
                "inputTokens": row["input_tokens"],
                "outputTokens": row["output_tokens"],
                "cacheReadTokens": row["cache_read_tokens"],
                "cacheCreateTokens": row["cache_create_tokens"],
                "cost": ({"amount": row["cost_amount"], "currency": row["cost_currency"]}
                         if row["cost_amount"] is not None else None),
                "status": row["status"],
                "at": row["at"],
            } for row in rows],
        }
    finally:
        connection.close()
