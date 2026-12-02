"""Explicit local model discovery, exact selection and loopback health (M04).

This is a read-only contract for a GUI or runner.  It does not publish a
default port, scan LAN ranges, open arbitrary ports or infer models from cloud
catalogs.  Every endpoint is listed explicitly in a private config document,
must be a loopback origin with an explicit port and exposes an OpenAI-style
``GET /v1/models`` list (the shape used by Ollama, LM Studio, llama.cpp,
vLLM and compatible local servers).

Upstream semantics reused here:

* ``packages/model-providers/src/modelDiscovery.ts`` ``parseModelsListResponse``:
  accepts ``{data:[...]}``, ``{models:[...]}`` and string arrays; model ids may
  come from ``id``/``slug``/``key``/``model_name``/``model_id``; display names
  from ``display_name``/``name``; context limits from common integer/decimal
  string fields.
* ``packages/model-providers/src/providerDetection.ts`` / local presets:
  local runtimes are loopback services and are never branded by display name.
* M08 ``model_metadata.sanitize_metadata`` for display-safe name/limit fields.

A discovery failure never invents models.  If a previous successful snapshot
exists, its models are retained and marked ``stale`` with a safe error
category; a later successful empty list is authoritative and replaces the
snapshot.  Selection is exact by model id: no aliases, suffix matching, first
item fallback, cross-endpoint fallback or provider fallback.

``probe`` optionally sends one minimal OpenAI chat-completions request to the
loopback endpoint and reports only an allowlisted health category/description.
Tests use synthetic loopback servers; whether a real local runtime was invoked
is reported separately by the caller/evidence and is never inferred here.
"""

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
import tempfile
import urllib.parse
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

try:  # package import and direct script import
    from .model_config import endpoint_kind
    from .model_metadata import MODEL_ID_RE, sanitize_metadata
except ImportError:  # pragma: no cover - direct script execution
    from model_config import endpoint_kind  # type: ignore[no-redef]
    from model_metadata import MODEL_ID_RE, sanitize_metadata  # type: ignore[no-redef]

LOCAL_SCHEMA_VERSION = 1
LOCAL_INTERFACE_VERSION = 1
MAX_CONFIG_BYTES = 262_144
MAX_SNAPSHOT_BYTES = 1_048_576
MAX_ENDPOINTS = 8
MAX_MODELS = 512
MAX_RESPONSE_BYTES = 2_000_000
DEFAULT_TIMEOUT_MS = 2_000
MIN_TIMEOUT_MS = 50
MAX_TIMEOUT_MS = 10_000
DEFAULT_STALE_AFTER_SECONDS = 60
MIN_STALE_AFTER_SECONDS = 1
MAX_STALE_AFTER_SECONDS = 3_600

ENDPOINT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
PATH_RE = re.compile(r"^/[A-Za-z0-9\-._~%!$&()*+,;=:@/?]*$")
PORT_RE = re.compile(r"^[1-9][0-9]{0,4}$")

# Display-safe local health categories.  Raw response bodies, supplier text
# and URLs never enter these fields.
LOCAL_HEALTH_DESCRIPTIONS = {
    "available": "The local endpoint listed its models.",
    "probe_available": "The local model produced the requested response.",
    "stale_result": "The last successful local discovery result is stale.",
    "discovery_unobserved": "No local discovery has been run.",
    "unobserved": "No local model inference was performed.",
    "endpoint_unreachable": "The local endpoint could not be reached.",
    "timeout": "The local endpoint did not answer before the deadline.",
    "http_error": "The local endpoint returned an HTTP error.",
    "malformed_response": "The local endpoint returned an unrecognized response.",
    "response_too_large": "The local endpoint response exceeded the allowed size.",
    "model_not_found": "The selected model is not in the current local inventory.",
    "discovery_unavailable": "No successful local discovery result is available.",
    "auth_rejected": "The local endpoint rejected the request.",
    "invalid_request": "The local endpoint rejected the request configuration.",
    "rate_limited": "The local endpoint rate limit was reached.",
    "provider_unavailable": "The local endpoint reported a temporary service problem.",
    "empty_response": "The local model returned an empty response.",
    "unexpected_response": "The local model returned an unexpected response.",
    "model_mismatch": "The local model reply declared a different model.",
    "config_invalid": "The local model configuration is invalid.",
    "selection_invalid": "The local model selection is invalid.",
}

_ALLOWED_ENDPOINT_FIELDS = frozenset(
    {
        "id",
        "name",
        "baseUrl",
        "modelsPath",
        "chatPath",
        "timeoutMs",
        "staleAfterSeconds",
        "protocol",
    }
)
_CREDENTIAL_FIELD_HINTS = frozenset(
    {
        "apikey",
        "api_key",
        "authorization",
        "auth",
        "token",
        "secret",
        "password",
        "credential",
        "credentials",
    }
)


class LocalModelError(Exception):
    """Structured, display-safe local model failure."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        category: str,
        status: int | None = None,
        retryable: bool = False,
        available_models: Sequence[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.category = category if category in LOCAL_HEALTH_DESCRIPTIONS else "config_invalid"
        self.status = status
        self.retryable = retryable
        self.available_models = list(available_models or [])

    def health(self) -> dict[str, Any]:
        return {
            "state": "unavailable" if self.category not in {"unobserved"} else "unknown",
            "category": self.category,
            "description": LOCAL_HEALTH_DESCRIPTIONS[self.category],
            "status": self.status,
            "source": "local-discovery",
        }

    def as_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "code": self.code,
            "message": str(self),
            "category": self.category,
            "description": LOCAL_HEALTH_DESCRIPTIONS[self.category],
            "status": self.status,
            "retryable": self.retryable,
            "detail": None,
        }
        if self.available_models:
            result["availableModels"] = list(self.available_models)
        return result


@dataclass(frozen=True)
class HttpResponse:
    status: int
    body: bytes
    duration_ms: float


Fetcher = Callable[[str, str, bytes | None, int], HttpResponse]


@dataclass(frozen=True)
class LocalEndpoint:
    id: str
    name: str
    base_url: str
    models_path: str = "/v1/models"
    chat_path: str = "/v1/chat/completions"
    timeout_ms: int = DEFAULT_TIMEOUT_MS
    stale_after_seconds: int = DEFAULT_STALE_AFTER_SECONDS

    def describe(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "baseUrl": self.base_url,
            "modelsPath": self.models_path,
            "chatPath": self.chat_path,
            "timeoutMs": self.timeout_ms,
            "staleAfterSeconds": self.stale_after_seconds,
            "endpointKind": endpoint_kind(self.base_url),
            "originSha256": hashlib.sha256(
                f"{urllib.parse.urlsplit(self.base_url).scheme}://{urllib.parse.urlsplit(self.base_url).netloc}".encode()
            ).hexdigest()[:16],
        }


@dataclass(frozen=True)
class LocalModel:
    id: str
    name: str
    name_source: str
    context_window: int | None
    context_window_source: str
    max_output_tokens: int | None
    max_output_tokens_source: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "identity": f"local:{self.id}",
            "providerId": "local",
            "modelId": self.id,
            "name": self.name,
            "displayName": self.name,
            "nameSource": self.name_source,
            "contextWindow": self.context_window,
            "contextWindowSource": self.context_window_source,
            "maxOutputTokens": self.max_output_tokens,
            "maxOutputTokensSource": self.max_output_tokens_source,
            "price": None,
            "priceSource": "unknown",
            "status": "unknown",
            "statusSource": "unknown",
        }


@dataclass(frozen=True)
class LocalModelSnapshot:
    endpoint: LocalEndpoint
    models: tuple[LocalModel, ...] = ()
    checked_at: str | None = None
    last_success_at: str | None = None
    error: dict[str, Any] | None = None
    warnings: tuple[dict[str, Any], ...] = ()

    def effective_state(self, now: datetime) -> str:
        if self.last_success_at is None:
            return "unavailable" if self.error else "unknown"
        if self.error is not None:
            return "stale"
        try:
            success = datetime.fromisoformat(self.last_success_at.replace("Z", "+00:00"))
        except ValueError:
            return "stale"
        age = (now - success).total_seconds()
        return "fresh" if age <= self.endpoint.stale_after_seconds else "stale"

    def as_dict(self, now: datetime | None = None) -> dict[str, Any]:
        current = now or _utcnow()
        state = self.effective_state(current)
        if state == "fresh":
            category = "available"
            health_state = "available"
        elif state == "stale":
            category = "stale_result"
            health_state = "unknown"
        elif state == "unavailable":
            error_category = (self.error or {}).get("category", "discovery_unavailable")
            category = error_category if error_category in LOCAL_HEALTH_DESCRIPTIONS else "discovery_unavailable"
            health_state = "unavailable"
        else:
            category = "discovery_unobserved"
            health_state = "unknown"
        health = {
            "state": health_state,
            "category": category,
            "description": LOCAL_HEALTH_DESCRIPTIONS[category],
            "checkedAt": self.checked_at,
            "source": "local-discovery",
        }
        return {
            "schemaVersion": LOCAL_SCHEMA_VERSION,
            "endpointId": self.endpoint.id,
            "endpoint": self.endpoint.describe(),
            "state": state,
            "checkedAt": self.checked_at,
            "lastSuccessAt": self.last_success_at,
            "staleAfterSeconds": self.endpoint.stale_after_seconds,
            "error": self.error,
            "warnings": list(self.warnings),
            "health": health,
            "models": [model.as_dict() for model in self.models],
        }


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(now: datetime) -> str:
    return now.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _error_category_for_status(status: int, *, probe: bool = False) -> str:
    if status in {401, 403}:
        return "auth_rejected"
    if status == 404 and probe:
        return "model_not_found"
    if status == 429:
        return "rate_limited"
    if 500 <= status <= 599:
        return "provider_unavailable"
    if status == 400:
        return "invalid_request"
    return "http_error"


def _request_error(code: str, category: str, *, status: int | None = None) -> LocalModelError:
    return LocalModelError(
        code,
        LOCAL_HEALTH_DESCRIPTIONS[category],
        category=category,
        status=status,
        retryable=category in {"endpoint_unreachable", "timeout", "provider_unavailable", "rate_limited"},
    )


def validate_loopback_base_url(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise LocalModelError("LOCAL_CONFIG_INVALID", "baseUrl is missing", category="config_invalid")
    value = value.strip()
    if any(ch.isspace() for ch in value):
        raise LocalModelError("LOCAL_CONFIG_INVALID", "baseUrl contains whitespace", category="config_invalid")
    try:
        parsed = urllib.parse.urlsplit(value)
    except ValueError:
        raise LocalModelError("LOCAL_CONFIG_INVALID", "baseUrl is invalid", category="config_invalid") from None
    if parsed.scheme not in {"http", "https"}:
        raise LocalModelError("LOCAL_CONFIG_INVALID", "baseUrl must use http or https on loopback", category="config_invalid")
    if parsed.username or parsed.password:
        raise LocalModelError("LOCAL_CONFIG_INVALID", "baseUrl must not contain credentials", category="config_invalid")
    if parsed.query or parsed.fragment:
        raise LocalModelError("LOCAL_CONFIG_INVALID", "baseUrl must not contain a query or fragment", category="config_invalid")
    host = parsed.hostname or ""
    if host.lower() == "localhost":
        pass
    else:
        try:
            if not ipaddress.ip_address(host).is_loopback:
                raise LocalModelError("LOCAL_CONFIG_INVALID", "baseUrl must be a loopback origin", category="config_invalid")
        except ValueError:
            raise LocalModelError("LOCAL_CONFIG_INVALID", "baseUrl must be a loopback origin", category="config_invalid") from None
    try:
        port = parsed.port
    except ValueError:
        raise LocalModelError("LOCAL_CONFIG_INVALID", "baseUrl has an invalid port", category="config_invalid") from None
    if port is None or not 1 <= port <= 65535:
        raise LocalModelError("LOCAL_CONFIG_INVALID", "baseUrl must include an explicit port", category="config_invalid")
    if parsed.path not in {"", "/"}:
        raise LocalModelError(
            "LOCAL_CONFIG_INVALID",
            "baseUrl must be an origin; put the request path in modelsPath/chatPath",
            category="config_invalid",
        )
    return f"{parsed.scheme}://{parsed.netloc}"


def validate_local_path(value: Any, *, default: str) -> str:
    if value is None:
        return default
    if (
        not isinstance(value, str)
        or not PATH_RE.fullmatch(value)
        or ".." in value
        or "//" in value
        or value.endswith("/")
        or len(value) > 2048
    ):
        raise LocalModelError("LOCAL_CONFIG_INVALID", "invalid local request path", category="config_invalid")
    return value


def _positive_int(value: Any, *, default: int, minimum: int, maximum: int, label: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise LocalModelError("LOCAL_CONFIG_INVALID", f"{label} is out of range", category="config_invalid")
    return value


def parse_local_endpoint(raw: Any, *, index: int) -> LocalEndpoint:
    if not isinstance(raw, dict):
        raise LocalModelError("LOCAL_CONFIG_INVALID", "endpoint must be an object", category="config_invalid")
    unknown = set(raw) - _ALLOWED_ENDPOINT_FIELDS
    if unknown:
        field = str(sorted(unknown)[0])[:64]
        if field.lower() in _CREDENTIAL_FIELD_HINTS or any(
            hint in field.lower() for hint in _CREDENTIAL_FIELD_HINTS
        ):
            raise LocalModelError(
                "LOCAL_CONFIG_INVALID",
                "local endpoints must not contain credentials",
                category="config_invalid",
            )
        raise LocalModelError("LOCAL_CONFIG_INVALID", f"unsupported endpoint field: {field}", category="config_invalid")
    endpoint_id = raw.get("id")
    if not isinstance(endpoint_id, str) or not ENDPOINT_ID_RE.fullmatch(endpoint_id):
        raise LocalModelError("LOCAL_CONFIG_INVALID", "endpoint id is invalid", category="config_invalid")
    name = raw.get("name", endpoint_id)
    if not isinstance(name, str) or not name.strip() or len(name) > 100:
        raise LocalModelError("LOCAL_CONFIG_INVALID", "endpoint name is invalid", category="config_invalid")
    protocol = raw.get("protocol", "openai-models")
    if protocol != "openai-models":
        raise LocalModelError("LOCAL_CONFIG_INVALID", "unsupported local discovery protocol", category="config_invalid")
    base_url = validate_loopback_base_url(raw.get("baseUrl"))
    models_path = validate_local_path(raw.get("modelsPath"), default="/v1/models")
    chat_path = validate_local_path(raw.get("chatPath"), default="/v1/chat/completions")
    timeout_ms = _positive_int(
        raw.get("timeoutMs"),
        default=DEFAULT_TIMEOUT_MS,
        minimum=MIN_TIMEOUT_MS,
        maximum=MAX_TIMEOUT_MS,
        label="timeoutMs",
    )
    stale_after = _positive_int(
        raw.get("staleAfterSeconds"),
        default=DEFAULT_STALE_AFTER_SECONDS,
        minimum=MIN_STALE_AFTER_SECONDS,
        maximum=MAX_STALE_AFTER_SECONDS,
        label="staleAfterSeconds",
    )
    return LocalEndpoint(
        id=endpoint_id,
        name=name.strip(),
        base_url=base_url,
        models_path=models_path,
        chat_path=chat_path,
        timeout_ms=timeout_ms,
        stale_after_seconds=stale_after,
    )


def parse_local_config(document: Any) -> list[LocalEndpoint]:
    if not isinstance(document, dict) or document.get("schemaVersion") != LOCAL_SCHEMA_VERSION:
        raise LocalModelError("LOCAL_CONFIG_INVALID", "local config must use schemaVersion 1", category="config_invalid")
    unknown = set(document) - {"schemaVersion", "endpoints"}
    if unknown:
        raise LocalModelError("LOCAL_CONFIG_INVALID", "local config has unsupported fields", category="config_invalid")
    raw_endpoints = document.get("endpoints")
    if not isinstance(raw_endpoints, list) or not 1 <= len(raw_endpoints) <= MAX_ENDPOINTS:
        raise LocalModelError("LOCAL_CONFIG_INVALID", "local config must list 1-8 endpoints", category="config_invalid")
    endpoints: list[LocalEndpoint] = []
    ids: set[str] = set()
    for index, raw in enumerate(raw_endpoints):
        endpoint = parse_local_endpoint(raw, index=index)
        if endpoint.id in ids:
            raise LocalModelError("LOCAL_CONFIG_INVALID", "duplicate local endpoint id", category="config_invalid")
        ids.add(endpoint.id)
        endpoints.append(endpoint)
    return endpoints


def load_local_config(path: str | os.PathLike[str]) -> list[LocalEndpoint]:
    source = Path(path).expanduser()
    try:
        info = source.stat()
    except OSError as exc:
        raise LocalModelError(
            "LOCAL_CONFIG_INVALID", f"cannot read local config: {exc.strerror or exc}", category="config_invalid"
        ) from None
    if not source.is_file() or info.st_size > MAX_CONFIG_BYTES:
        raise LocalModelError("LOCAL_CONFIG_INVALID", "local config is not a readable bounded file", category="config_invalid")
    try:
        document = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise LocalModelError("LOCAL_CONFIG_INVALID", "local config is not valid JSON", category="config_invalid") from None
    return parse_local_config(document)


def _context_tokens(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
        value = int(value.strip())
    if isinstance(value, int) and 0 < value <= 10**9:
        return value
    return None


def _model_id_from_item(item: Any) -> str | None:
    if isinstance(item, str):
        candidate = item
    elif isinstance(item, dict):
        candidate = None
        for key in ("id", "modelId", "slug", "key", "model_name", "model_id"):
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                candidate = value
                break
        if candidate is None:
            # Google-style model names are recognizable but not the local contract.
            return None
    else:
        return None
    candidate = candidate.strip()
    if not candidate or not MODEL_ID_RE.fullmatch(candidate):
        return None
    return candidate


def parse_models_response(
    payload: Any,
    endpoint: LocalEndpoint,
    *,
    issues: list[dict[str, Any]],
) -> list[LocalModel]:
    if isinstance(payload, list):
        raw_models = payload
    elif isinstance(payload, dict) and isinstance(payload.get("data"), list):
        raw_models = payload["data"]
    elif isinstance(payload, dict) and isinstance(payload.get("models"), list):
        raw_models = payload["models"]
    else:
        raise _request_error("LOCAL_DISCOVERY_MALFORMED", "malformed_response")
    if len(raw_models) > MAX_MODELS:
        raise _request_error("LOCAL_DISCOVERY_MALFORMED", "response_too_large")
    models: list[LocalModel] = []
    seen: set[str] = set()
    for item in raw_models:
        model_id = _model_id_from_item(item)
        if model_id is None:
            issues.append(
                {
                    "code": "local-model-skipped",
                    "message": "a model entry had no usable id",
                    "severity": "warning",
                }
            )
            continue
        if model_id in seen:
            issues.append(
                {
                    "code": "duplicate-local-model",
                    "message": "duplicate local model id was skipped",
                    "severity": "warning",
                    "modelId": model_id,
                }
            )
            continue
        seen.add(model_id)
        record = item if isinstance(item, dict) else {}
        raw_name = record.get("display_name") if isinstance(record.get("display_name"), str) else record.get("name")
        raw_context = None
        context_candidates = [
            record.get("context_length"),
            record.get("context_window"),
            record.get("max_context_length"),
            record.get("max_input_tokens"),
        ]
        limit = record.get("limit")
        if isinstance(limit, dict):
            context_candidates.append(limit.get("context"))
        for candidate in context_candidates:
            parsed = _context_tokens(candidate)
            if parsed is not None:
                raw_context = parsed
                break
        raw_max_output = None
        max_candidates = [
            record.get("max_output_tokens"),
            record.get("max_completion_tokens"),
            record.get("max_tokens"),
        ]
        if isinstance(limit, dict):
            max_candidates.insert(0, limit.get("output"))
        for candidate in max_candidates:
            parsed = _context_tokens(candidate)
            if parsed is not None:
                raw_max_output = parsed
                break
        metadata_issues: list[dict[str, Any]] = []
        metadata_input: dict[str, Any] = {}
        if isinstance(raw_name, str):
            metadata_input["name"] = raw_name
        if raw_context is not None:
            metadata_input["contextWindow"] = raw_context
        if raw_max_output is not None:
            metadata_input["maxOutputTokens"] = raw_max_output
        fields = sanitize_metadata(
            metadata_input,
            issues=metadata_issues,
            key=f"{endpoint.id}:{model_id}",
        )
        for issue in metadata_issues:
            issues.append(issue)
        name = fields.get("name") or model_id
        models.append(
            LocalModel(
                id=model_id,
                name=name,
                name_source="local-endpoint" if fields.get("name") else "model-id",
                context_window=fields.get("contextWindow"),
                context_window_source="local-endpoint" if fields.get("contextWindow") is not None else "unknown",
                max_output_tokens=fields.get("maxOutputTokens"),
                max_output_tokens_source="local-endpoint" if fields.get("maxOutputTokens") is not None else "unknown",
            )
        )
    if raw_models and not models:
        raise _request_error("LOCAL_DISCOVERY_MALFORMED", "malformed_response")
    return models


def _http_fetcher(method: str, url: str, body: bytes | None, timeout_ms: int) -> HttpResponse:
    import time

    started = time.monotonic() * 1000.0
    parsed = urllib.parse.urlsplit(url)
    if parsed.hostname not in {"localhost"}:
        try:
            if not ipaddress.ip_address(parsed.hostname or "").is_loopback:
                raise _request_error("LOCAL_ENDPOINT_FORBIDDEN", "config_invalid")
        except ValueError:
            raise _request_error("LOCAL_ENDPOINT_FORBIDDEN", "config_invalid") from None
    port = parsed.port
    if port is None:
        raise _request_error("LOCAL_ENDPOINT_INVALID", "config_invalid")
    connection_class = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    connection = connection_class(parsed.hostname, port, timeout=timeout_ms / 1000.0)
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    try:
        connection.request(
            method,
            path,
            body=body,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
        )
        response = connection.getresponse()
        data = response.read(MAX_RESPONSE_BYTES + 1)
        if len(data) > MAX_RESPONSE_BYTES:
            raise _request_error("LOCAL_RESPONSE_TOO_LARGE", "response_too_large")
        return HttpResponse(status=response.status, body=data, duration_ms=round(time.monotonic() * 1000.0 - started, 1))
    except (socket.timeout, TimeoutError):
        raise _request_error("LOCAL_ENDPOINT_TIMEOUT", "timeout") from None
    except (ConnectionError, OSError):
        raise _request_error("LOCAL_ENDPOINT_UNREACHABLE", "endpoint_unreachable") from None
    except http.client.HTTPException:
        raise _request_error("LOCAL_ENDPOINT_MALFORMED", "malformed_response") from None
    finally:
        connection.close()


def discover_snapshot(
    endpoint: LocalEndpoint,
    *,
    previous: LocalModelSnapshot | None = None,
    fetcher: Fetcher | None = None,
    now: datetime | None = None,
) -> LocalModelSnapshot:
    current = now or _utcnow()
    checked_at = _iso(current)
    issues: list[dict[str, Any]] = []
    if previous is not None and (
        previous.endpoint.id != endpoint.id
        or previous.endpoint.base_url != endpoint.base_url
        or previous.endpoint.models_path != endpoint.models_path
    ):
        # Never carry models across a changed endpoint route.
        previous = None
    try:
        response = (fetcher or _http_fetcher)(
            "GET", endpoint.base_url + endpoint.models_path, None, endpoint.timeout_ms
        )
        if not 200 <= response.status <= 299:
            category = _error_category_for_status(response.status)
            raise LocalModelError(
                "LOCAL_DISCOVERY_HTTP_ERROR",
                LOCAL_HEALTH_DESCRIPTIONS[category],
                category=category,
                status=response.status,
                retryable=category in {"provider_unavailable", "rate_limited"},
            )
        try:
            payload = json.loads(response.body.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            raise _request_error("LOCAL_DISCOVERY_MALFORMED", "malformed_response") from None
        models = parse_models_response(payload, endpoint, issues=issues)
        return LocalModelSnapshot(
            endpoint=endpoint,
            models=tuple(models),
            checked_at=checked_at,
            last_success_at=checked_at,
            error=None,
            warnings=tuple(issues),
        )
    except LocalModelError as exc:
        error = {
            "code": exc.code,
            "category": exc.category,
            "description": LOCAL_HEALTH_DESCRIPTIONS[exc.category],
            "status": exc.status,
        }
        if previous is not None and previous.last_success_at is not None:
            return LocalModelSnapshot(
                endpoint=endpoint,
                models=previous.models,
                checked_at=checked_at,
                last_success_at=previous.last_success_at,
                error=error,
                warnings=tuple(previous.warnings) + tuple(issues),
            )
        return LocalModelSnapshot(
            endpoint=endpoint,
            models=(),
            checked_at=checked_at,
            last_success_at=None,
            error=error,
            warnings=tuple(issues),
        )


TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$"
)


def _snapshot_time(value: Any) -> str | None:
    return value if isinstance(value, str) and TIMESTAMP_RE.fullmatch(value) else None


def _snapshot_error(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    category = raw.get("category")
    if not isinstance(category, str) or category not in LOCAL_HEALTH_DESCRIPTIONS:
        category = "discovery_unavailable"
    status = raw.get("status")
    if isinstance(status, bool) or not isinstance(status, int) or not 100 <= status <= 599:
        status = None
    return {
        "code": "LOCAL_DISCOVERY_ERROR",
        "category": category,
        "description": LOCAL_HEALTH_DESCRIPTIONS[category],
        "status": status,
    }


def _snapshot_route_compatible(raw_endpoint: Any, endpoint: LocalEndpoint) -> bool:
    """Preserve compatibility with old snapshots while rejecting changed routes.

    The existing snapshot endpoint block is the route fingerprint: baseUrl
    (including port), modelsPath and chatPath.  Timeout/TTL changes do not
    invalidate stored models; old snapshots without an endpoint block are
    accepted, and a present field must match exactly.
    """
    if raw_endpoint is None:
        return True
    if not isinstance(raw_endpoint, dict):
        return False
    for field, expected in (
        ("baseUrl", endpoint.base_url),
        ("modelsPath", endpoint.models_path),
        ("chatPath", endpoint.chat_path),
    ):
        value = raw_endpoint.get(field)
        if value is not None and value != expected:
            return False
    return True


def endpoint_route_matches(snapshot: LocalModelSnapshot, endpoint: LocalEndpoint) -> bool:
    return (
        snapshot.endpoint.id == endpoint.id
        and snapshot.endpoint.base_url == endpoint.base_url
        and snapshot.endpoint.models_path == endpoint.models_path
        and snapshot.endpoint.chat_path == endpoint.chat_path
    )


def _snapshot_from_document(endpoint: LocalEndpoint, raw: Any) -> LocalModelSnapshot:
    if not isinstance(raw, dict) or raw.get("endpointId") not in {None, endpoint.id}:
        raise LocalModelError("LOCAL_SNAPSHOT_INVALID", "snapshot endpoint does not match config", category="config_invalid")
    if not _snapshot_route_compatible(raw.get("endpoint"), endpoint):
        raise LocalModelError("LOCAL_SNAPSHOT_INVALID", "snapshot route does not match config", category="config_invalid")
    raw_models = raw.get("models")
    models: list[LocalModel] = []
    if raw_models is not None:
        if not isinstance(raw_models, list) or len(raw_models) > MAX_MODELS:
            raise LocalModelError("LOCAL_SNAPSHOT_INVALID", "snapshot models are invalid", category="config_invalid")
        for model in raw_models:
            if not isinstance(model, dict) or _model_id_from_item(model) is None:
                raise LocalModelError("LOCAL_SNAPSHOT_INVALID", "snapshot model is invalid", category="config_invalid")
            model_id = str(model["modelId"] if "modelId" in model else model.get("id"))
            fields = sanitize_metadata(
                {
                    "name": model.get("name") if isinstance(model.get("name"), str) else None,
                    "contextWindow": model.get("contextWindow"),
                    "maxOutputTokens": model.get("maxOutputTokens"),
                },
                issues=[],
                key=f"{endpoint.id}:{model_id}",
            )
            source = model.get("nameSource")
            name_source = source if source in {"local-endpoint", "model-id", "unknown"} else (
                "local-endpoint" if fields.get("name") else "model-id"
            )
            context_source = model.get("contextWindowSource")
            context_source = context_source if context_source in {"local-endpoint", "unknown"} else (
                "local-endpoint" if fields.get("contextWindow") is not None else "unknown"
            )
            max_source = model.get("maxOutputTokensSource")
            max_source = max_source if max_source in {"local-endpoint", "unknown"} else (
                "local-endpoint" if fields.get("maxOutputTokens") is not None else "unknown"
            )
            models.append(
                LocalModel(
                    id=model_id,
                    name=fields.get("name") or model_id,
                    name_source=name_source,
                    context_window=fields.get("contextWindow"),
                    context_window_source=context_source,
                    max_output_tokens=fields.get("maxOutputTokens"),
                    max_output_tokens_source=max_source,
                )
            )
    checked_at = _snapshot_time(raw.get("checkedAt"))
    last_success = _snapshot_time(raw.get("lastSuccessAt"))
    error = _snapshot_error(raw.get("error"))
    return LocalModelSnapshot(
        endpoint=endpoint,
        models=tuple(models),
        checked_at=checked_at,
        last_success_at=last_success,
        error=error,
        # Snapshot-in warnings are diagnostics from another process; they are
        # re-derived on the next real discovery rather than copied untrusted.
        warnings=(),
    )


def snapshots_from_document(
    document: Any,
    endpoints: Sequence[LocalEndpoint],
) -> dict[str, LocalModelSnapshot]:
    if not isinstance(document, dict) or document.get("schemaVersion") != LOCAL_SCHEMA_VERSION:
        raise LocalModelError("LOCAL_SNAPSHOT_INVALID", "snapshot must use schemaVersion 1", category="config_invalid")
    raw_snapshots = document.get("snapshots")
    if not isinstance(raw_snapshots, list):
        raise LocalModelError("LOCAL_SNAPSHOT_INVALID", "snapshot document has no snapshots", category="config_invalid")
    by_id = {endpoint.id: endpoint for endpoint in endpoints}
    result: dict[str, LocalModelSnapshot] = {}
    for raw in raw_snapshots:
        endpoint_id = raw.get("endpointId") if isinstance(raw, dict) else None
        endpoint = by_id.get(endpoint_id) if isinstance(endpoint_id, str) else None
        if endpoint is None or not _snapshot_route_compatible(raw.get("endpoint"), endpoint):
            # Entries for removed or reconfigured endpoints are isolated.
            continue
        result[endpoint.id] = _snapshot_from_document(endpoint, raw)
    return result


def load_snapshot_document(path: str | os.PathLike[str], endpoints: Sequence[LocalEndpoint]) -> dict[str, LocalModelSnapshot]:
    source = Path(path).expanduser()
    try:
        info = source.stat()
        if not source.is_file() or info.st_size > MAX_SNAPSHOT_BYTES:
            raise OSError("not a bounded regular file")
        document = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise LocalModelError("LOCAL_SNAPSHOT_INVALID", "snapshot file is not valid JSON", category="config_invalid") from None
    return snapshots_from_document(document, endpoints)


def merge_snapshot_maps(
    endpoints: Sequence[LocalEndpoint],
    *maps: Mapping[str, LocalModelSnapshot],
) -> list[LocalModelSnapshot]:
    """Merge snapshot maps in order, isolating changed endpoint routes.

    Later maps win for the same endpoint.  Every configured endpoint appears in
    the result; one without a valid snapshot gets an explicit unknown entry so
    a partial refresh cannot silently drop its peers.
    """
    by_id = {endpoint.id: endpoint for endpoint in endpoints}
    merged: dict[str, LocalModelSnapshot] = {}
    for mapping in maps:
        for endpoint_id, snapshot in mapping.items():
            endpoint = by_id.get(endpoint_id)
            if endpoint is not None and endpoint_route_matches(snapshot, endpoint):
                merged[endpoint_id] = snapshot
    result: list[LocalModelSnapshot] = []
    for endpoint in endpoints:
        result.append(merged.get(endpoint.id) or LocalModelSnapshot(endpoint=endpoint))
    return result


def snapshot_payload_for(
    endpoints: Sequence[LocalEndpoint],
    *maps: Mapping[str, LocalModelSnapshot],
    now: datetime | None = None,
) -> dict[str, Any]:
    current = now or _utcnow()
    snapshots = merge_snapshot_maps(endpoints, *maps)
    return {
        "schemaVersion": LOCAL_SCHEMA_VERSION,
        "interfaceVersion": LOCAL_INTERFACE_VERSION,
        "ok": True,
        "snapshots": [snapshot.as_dict(current) for snapshot in snapshots],
    }


def write_private_json_atomic(
    path: str | os.PathLike[str],
    payload: Mapping[str, Any],
    *,
    replace_func: Callable[[str, str], None] = os.replace,
) -> Path:
    """Atomically write a private JSON snapshot.

    The adjacent temporary is created 0600, flushed and fsynced, then replaced
    over the destination.  A failure before replace leaves the old valid file
    intact and removes the temporary.  A crash can leave the temporary behind,
    but never a truncated destination.
    """
    target = Path(path).expanduser()
    data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        replace_func(str(temporary), str(target))
    except BaseException:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise
    os.chmod(target, 0o600)
    # Best-effort directory fsync makes the rename durable without making a
    # filesystem that cannot fsync directories fail the write.
    try:
        directory_fd = os.open(target.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except OSError:
        pass
    return target


@contextmanager
def snapshot_file_lock(path: str | os.PathLike[str]):
    """Exclusive adjacent lock for snapshot read-merge-write updates."""
    target = Path(path).expanduser()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_path = target.parent / f".{target.name}.lock"
    descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if os.name == "nt":
            import msvcrt

            if os.fstat(descriptor).st_size == 0:
                os.write(descriptor, b"0")
            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            os.fchmod(descriptor, 0o600)
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


class LocalModelService:
    """In-process read-only discovery/selection/probe service for a GUI."""

    def __init__(
        self,
        endpoints: Sequence[LocalEndpoint],
        *,
        fetcher: Fetcher | None = None,
        snapshots: Mapping[str, LocalModelSnapshot] | None = None,
    ) -> None:
        self.endpoints = list(endpoints)
        self.fetcher = fetcher or _http_fetcher
        self.snapshots: dict[str, LocalModelSnapshot] = dict(snapshots or {})

    @classmethod
    def from_config(cls, path: str | os.PathLike[str], **kwargs: Any) -> "LocalModelService":
        return cls(load_local_config(path), **kwargs)

    def endpoint(self, endpoint_id: str) -> LocalEndpoint:
        for endpoint in self.endpoints:
            if endpoint.id == endpoint_id:
                return endpoint
        raise LocalModelError("LOCAL_ENDPOINT_NOT_FOUND", "unknown local endpoint id", category="config_invalid")

    def discover(
        self,
        *,
        endpoint_id: str | None = None,
        now: datetime | None = None,
    ) -> list[LocalModelSnapshot]:
        selected = [self.endpoint(endpoint_id)] if endpoint_id is not None else list(self.endpoints)
        current = now or _utcnow()
        for endpoint in selected:
            previous = self.snapshots.get(endpoint.id)
            self.snapshots[endpoint.id] = discover_snapshot(
                endpoint, previous=previous, fetcher=self.fetcher, now=current
            )
        return [self.snapshots[endpoint.id] for endpoint in selected]

    def snapshot_payload(self, snapshots: Sequence[LocalModelSnapshot], *, now: datetime | None = None) -> dict[str, Any]:
        current = now or _utcnow()
        return {
            "schemaVersion": LOCAL_SCHEMA_VERSION,
            "interfaceVersion": LOCAL_INTERFACE_VERSION,
            "ok": True,
            "snapshots": [snapshot.as_dict(current) for snapshot in snapshots],
        }

    def select(
        self,
        endpoint_id: str,
        model_id: str,
        *,
        snapshot: LocalModelSnapshot | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        endpoint = self.endpoint(endpoint_id)
        current_snapshot = snapshot or self.snapshots.get(endpoint_id)
        if current_snapshot is None:
            raise LocalModelError(
                "LOCAL_DISCOVERY_REQUIRED",
                "run local discovery before selecting a model",
                category="discovery_unavailable",
            )
        if (
            current_snapshot.endpoint.id != endpoint_id
            or current_snapshot.endpoint.base_url != endpoint.base_url
            or current_snapshot.endpoint.models_path != endpoint.models_path
        ):
            raise LocalModelError(
                "LOCAL_SNAPSHOT_ROUTE_MISMATCH",
                "snapshot belongs to a different local endpoint route",
                category="selection_invalid",
            )
        if not isinstance(model_id, str) or not MODEL_ID_RE.fullmatch(model_id):
            raise LocalModelError("LOCAL_MODEL_SELECTION_INVALID", "model id is invalid", category="selection_invalid")
        state = current_snapshot.effective_state(now or _utcnow())
        if state == "unknown":
            raise LocalModelError(
                "LOCAL_DISCOVERY_REQUIRED",
                "run local discovery before selecting a model",
                category="discovery_unavailable",
            )
        if state == "unavailable":
            raise LocalModelError(
                "LOCAL_DISCOVERY_UNAVAILABLE",
                "no successful local discovery result is available",
                category="discovery_unavailable",
            )
        models = [model for model in current_snapshot.models if model.id == model_id]
        if not models:
            raise LocalModelError(
                "LOCAL_MODEL_NOT_FOUND",
                "the selected model is not in the current local inventory",
                category="model_not_found",
                available_models=[model.id for model in current_snapshot.models[:50]],
            )
        model = models[0]
        return {
            "schemaVersion": LOCAL_SCHEMA_VERSION,
            "interfaceVersion": LOCAL_INTERFACE_VERSION,
            "ok": True,
            "endpoint": endpoint.describe(),
            "snapshotState": state,
            "stale": state == "stale",
            "snapshotError": current_snapshot.error,
            "selection": model.as_dict(),
            "invocation": {
                "protocol": "openai-chat",
                "baseUrl": endpoint.base_url,
                "chatPath": endpoint.chat_path,
                "modelId": model.id,
                "authentication": "none",
            },
            "health": {
                "state": "unknown",
                "category": "unobserved",
                "description": LOCAL_HEALTH_DESCRIPTIONS["unobserved"],
                "checkedAt": current_snapshot.checked_at,
                "source": "none",
            },
        }

    def probe(
        self,
        endpoint_id: str,
        model_id: str,
        *,
        snapshot: LocalModelSnapshot | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        endpoint = self.endpoint(endpoint_id)
        selection = self.select(endpoint_id, model_id, snapshot=snapshot, now=now)
        body = json.dumps(
            {
                "model": model_id,
                "messages": [{"role": "user", "content": "Reply with exactly LOCAL_OK"}],
                "max_tokens": 8,
                "temperature": 0,
                "stream": False,
            }
        ).encode("utf-8")
        try:
            response = self.fetcher("POST", endpoint.base_url + endpoint.chat_path, body, endpoint.timeout_ms)
            if not 200 <= response.status <= 299:
                category = _error_category_for_status(response.status, probe=True)
                raise LocalModelError(
                    "LOCAL_PROBE_HTTP_ERROR",
                    LOCAL_HEALTH_DESCRIPTIONS[category],
                    category=category,
                    status=response.status,
                    retryable=category in {"provider_unavailable", "rate_limited"},
                )
            try:
                payload = json.loads(response.body.decode("utf-8"))
            except (UnicodeError, json.JSONDecodeError):
                raise _request_error("LOCAL_PROBE_MALFORMED", "malformed_response") from None
            choices = payload.get("choices") if isinstance(payload, dict) else None
            if not isinstance(choices, list) or not choices:
                raise _request_error("LOCAL_PROBE_EMPTY", "empty_response")
            message = choices[0].get("message") if isinstance(choices[0], dict) else None
            text_value = message.get("content") if isinstance(message, dict) else None
            if not isinstance(text_value, str) or not text_value.strip():
                raise _request_error("LOCAL_PROBE_EMPTY", "empty_response")
            # The acknowledgment is a fixed token, not a substring of an
            # explanatory reply.
            if text_value.strip() != "LOCAL_OK":
                raise _request_error("LOCAL_PROBE_UNEXPECTED", "unexpected_response")
            # OpenAI-compatible responses may omit model.  When it is present,
            # it must be the exact configured id; never accept another model.
            if "model" in payload:
                reported_model = payload.get("model")
                if not isinstance(reported_model, str) or reported_model != model_id:
                    raise _request_error("LOCAL_PROBE_MODEL_MISMATCH", "model_mismatch")
            health = {
                "state": "available",
                "category": "probe_available",
                "description": LOCAL_HEALTH_DESCRIPTIONS["probe_available"],
                "checkedAt": _iso(now or _utcnow()),
                "httpStatus": response.status,
                "source": "local-probe",
                "matchedExpectedText": True,
            }
            return {
                "schemaVersion": LOCAL_SCHEMA_VERSION,
                "interfaceVersion": LOCAL_INTERFACE_VERSION,
                "ok": True,
                "endpoint": endpoint.describe(),
                "modelId": model_id,
                "selection": selection["selection"],
                "health": health,
                "latencyMs": response.duration_ms,
            }
        except LocalModelError as exc:
            raise LocalModelError(
                "LOCAL_PROBE_FAILED",
                "local model probe failed",
                category=exc.category,
                status=exc.status,
                retryable=exc.retryable,
                available_models=exc.available_models,
            ) from None
