"""Model metadata precedence and health projection for the selfhost selector (M08).

This is the missing selector-side layer between the fixed upstream catalogs and
the launch/configuration interface:

    preset fallback < fixed provider catalog < provider observation
        < verified force override < explicit user override

Only data is merged.  Membership, credentials, routing, billed prices and
account availability never inherit.  Missing fields stay missing and are
reported with ``unknown`` provenance; this module never invents a context
window, price, status, health state or timestamp.

The fixed catalogs are the read-only upstream files:

* ``packages/model-providers/catalog/providers.json`` (provider/model presets)
* ``packages/model-providers/catalog/provider-models.json`` (rich model metadata)

The user override subset follows the upstream ``model-catalog-overrides.json``
shape: ``version: 1``, ``baseModels`` keyed by public model id, and ``patches``
keyed by ``<encodeURIComponent(providerId)>:<modelId>`` with ``base`` and
``perAgent`` sections.  Price overrides and disable overrides are separate
axes, mirroring upstream, and are supplied as separate synthetic inputs in
tests.  No credentials are accepted or read.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PROVIDERS_PATH = REPO_ROOT / "packages" / "model-providers" / "catalog" / "providers.json"
DEFAULT_PROVIDER_MODELS_PATH = (
    REPO_ROOT / "packages" / "model-providers" / "catalog" / "provider-models.json"
)

SELECTOR_SCHEMA_VERSION = 1
OVERRIDE_SCHEMA_VERSION = 1
PRICE_SCHEMA_VERSION = 1
HEALTH_SCHEMA_VERSION = 1
MAX_INPUT_BYTES = 1_048_576
MAX_PROVIDER_ID_LENGTH = 256
MAX_MODEL_ID_LENGTH = 256

EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max", "ultra")
EFFORT_ORDER = {value: index for index, value in enumerate(EFFORTS)}
USER_STATUSES = frozenset({"active", "preview", "deprecated"})
ALL_STATUSES = USER_STATUSES | {"retired"}
HEALTH_STATES = frozenset({"available", "unavailable", "unknown"})

# Display-safe health categories.  Supplier diagnostics never pass through;
# the category and its human description are both chosen from this table.
HEALTH_CATEGORIES = {
    "unobserved": "No health observation was supplied.",
    "available": "The model responded successfully.",
    "auth_rejected": "The provider rejected the configured credential.",
    "model_unavailable": "The provider did not offer the configured model.",
    "endpoint_missing": "The provider endpoint is not configured.",
    "endpoint_unreachable": "The provider endpoint could not be reached.",
    "provider_unavailable": "The provider reported a temporary service problem.",
    "rate_limited": "The provider rate limit was reached.",
    "timeout": "The provider did not answer before the deadline.",
    "request_failed": "The provider request failed.",
    "empty_response": "The provider returned an empty response.",
    "invalid_request": "The provider rejected the request configuration.",
    "budget_exceeded": "The verification budget was exhausted.",
    "unspecified": "No specific category was supplied.",
}
HEALTH_CATEGORY_ALIASES = {
    "auth": "auth_rejected",
    "not_authenticated": "auth_rejected",
    "api_key_missing": "auth_rejected",
    "unavailable": "endpoint_unreachable",
    "provider_error": "provider_unavailable",
    "all_candidates_failed": "request_failed",
    "agent_unavailable": "model_unavailable",
    "rate_limit": "rate_limited",
}
HEALTH_CATEGORY_SET = frozenset(HEALTH_CATEGORIES)

METADATA_FIELDS = frozenset(
    {
        "name",
        "description",
        "group",
        "officialDocs",
        "mode",
        "modalities",
        "contextWindow",
        "maxOutputTokens",
        "efforts",
        "defaultEffort",
        "supportsFastMode",
        "supportsImageInput",
        "supportsReasoning",
        "status",
        "supportsToolCalls",
    }
)

# These names are schema tokens, never supplier text.  Unknown field names are
# represented by a short hash so a malformed feed cannot smuggle diagnostics.
KNOWN_WARNING_FIELDS = frozenset(
    set(METADATA_FIELDS)
    | {
        "state",
        "category",
        "reason",
        "checkedAt",
        "httpStatus",
        "schemaVersion",
        "observations",
        "version",
        "baseModels",
        "patches",
        "base",
        "perAgent",
        "disabledModels",
        "disabledProviders",
        "prices",
        "inputPerMtok",
        "outputPerMtok",
        "cacheReadPerMtok",
        "cacheWritePerMtok",
        "currency",
        "unit",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_API_KEY",
    }
)
SAFE_WARNING_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}:[^\s\x00-\x1f\x7f]{1,128}$")
HEALTH_CHECKED_AT_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$"
)
PRICE_FIELDS = (
    "inputPerMtok",
    "outputPerMtok",
    "cacheReadPerMtok",
    "cacheWritePerMtok",
)
PROVIDER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
MODEL_ID_RE = re.compile(r"^[^\s\x00-\x1f\x7f]{1,256}$")
MODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_MODEL_ID_ALIASES = {"maxOutput": "maxOutputTokens"}

_UNSET = object()


class MetadataError(Exception):
    """Explicit selector input is unreadable or invalid."""

    def __init__(self, message: str, *, code: str = "METADATA_INPUT_INVALID") -> None:
        super().__init__(message)
        self.code = code

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": str(self),
            "status": None,
            "retryable": False,
            "detail": None,
            "sessionId": None,
        }


@dataclass
class UserOverrides:
    base_models: dict[str, dict[str, Any]] = field(default_factory=dict)
    patches: dict[str, dict[str, Any]] = field(default_factory=dict)
    issues: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class HealthInput:
    observations: dict[str, dict[str, Any]] = field(default_factory=dict)
    issues: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class DisabledInput:
    disabled_models: set[str] = field(default_factory=set)
    disabled_providers: set[str] = field(default_factory=set)
    issues: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class PriceInput:
    prices: dict[str, dict[str, Any]] = field(default_factory=dict)
    issues: list[dict[str, Any]] = field(default_factory=list)


def _issue(
    issues: list[dict[str, Any]],
    code: str,
    message: str,
    *,
    key: str | None = None,
    field_name: str | None = None,
) -> None:
    short_message = re.sub(r"[\x00-\x1f\x7f]+", " ", str(message)).strip()[:300]
    entry: dict[str, Any] = {"code": code, "message": short_message, "severity": "warning"}
    if key is not None:
        # Only a canonical provider:model identity is shown.  Anything else is
        # reduced to a short hash so warning output never copies feed contents.
        if isinstance(key, str) and SAFE_WARNING_KEY_RE.fullmatch(key):
            entry["key"] = key
        else:
            entry["keyHash"] = hashlib.sha256(str(key).encode("utf-8")).hexdigest()[:12]
    if field_name is not None:
        if field_name in KNOWN_WARNING_FIELDS:
            entry["field"] = field_name
        else:
            entry["fieldHash"] = hashlib.sha256(str(field_name).encode("utf-8")).hexdigest()[:12]
    issues.append(entry)


def _read_json(
    path: str | os.PathLike[str],
    label: str,
    *,
    max_bytes: int = MAX_INPUT_BYTES,
) -> Any:
    source = Path(path).expanduser()
    try:
        info = source.stat()
    except OSError as exc:
        raise MetadataError(
            f"cannot read {label}: {exc.strerror or exc}", code="METADATA_INPUT_UNREADABLE"
        ) from None
    if not source.is_file():
        raise MetadataError(f"{label} is not a regular file", code="METADATA_INPUT_UNREADABLE")
    if info.st_size > max_bytes:
        raise MetadataError(f"{label} is larger than {max_bytes} bytes", code="METADATA_INPUT_INVALID")
    try:
        return json.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeError) as exc:
        raise MetadataError(
            f"cannot read {label}: {getattr(exc, 'strerror', None) or exc}",
            code="METADATA_INPUT_UNREADABLE",
        ) from None
    except json.JSONDecodeError as exc:
        raise MetadataError(
            f"{label} is not valid JSON (line {exc.lineno})", code="METADATA_INPUT_INVALID"
        ) from None


def encode_provider_component(provider_id: str) -> str:
    """Mirror JavaScript encodeURIComponent for the provider key segment."""
    return urllib.parse.quote(provider_id, safe="-_.!~*'()")


def parse_patch_key(key: Any) -> tuple[str, str] | None:
    if not isinstance(key, str):
        return None
    separator = key.find(":")
    if separator <= 0 or separator == len(key) - 1:
        return None
    encoded = key[:separator]
    try:
        provider_id = urllib.parse.unquote(encoded, errors="strict")
    except UnicodeDecodeError:
        return None
    if not PROVIDER_ID_RE.fullmatch(provider_id):
        return None
    if encode_provider_component(provider_id) != encoded:
        return None
    model_id = key[separator + 1 :]
    if not MODEL_ID_RE.fullmatch(model_id):
        return None
    return provider_id, model_id


def _text(value: Any, max_length: int) -> bool:
    return (
        isinstance(value, str)
        and value.strip() == value
        and 0 < len(value) <= max_length
        and not re.search(r"[\x00-\x1f\x7f]", value)
    )


def _positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 10**9


def _number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and float(value) >= 0
    )


def sanitize_metadata(
    raw: Any,
    *,
    issues: list[dict[str, Any]],
    key: str | None = None,
    allow_retired_status: bool = False,
) -> dict[str, Any]:
    """Return only valid, explicitly provided metadata fields.

    Invalid fields are isolated and never echoed; the rest of the entry still
    applies.  ``maxOutput`` is accepted as the user-override spelling of
    ``maxOutputTokens``.
    """
    if not isinstance(raw, dict):
        _issue(issues, "invalid-metadata", "metadata must be an object", key=key)
        return {}
    fields: dict[str, Any] = {}
    for raw_name, value in raw.items():
        name = _MODEL_ID_ALIASES.get(raw_name, raw_name)
        if name not in METADATA_FIELDS:
            # Do not include the value: a stray credential must never be echoed.
            _issue(
                issues,
                "unsupported-field",
                "unsupported metadata field",
                key=key,
                field_name=str(raw_name)[:64],
            )
            continue
        if name in fields:
            _issue(
                issues,
                "duplicate-field",
                "field was supplied under two spellings",
                key=key,
                field_name=name,
            )
            continue
        if name in {"name", "description", "group"}:
            limit = 256 if name == "name" else 2000 if name == "description" else 128
            if not _text(value, limit):
                _issue(issues, "invalid-field", "invalid text field", key=key, field_name=name)
                continue
        elif name == "officialDocs":
            if not _text(value, 2048) or not str(value).startswith("https://"):
                _issue(issues, "invalid-field", "officialDocs must be an https URL", key=key, field_name=name)
                continue
        elif name == "mode":
            if not isinstance(value, str) or not MODE_RE.fullmatch(value):
                _issue(issues, "invalid-field", "invalid mode", key=key, field_name=name)
                continue
        elif name in {"contextWindow", "maxOutputTokens"}:
            if not _positive_int(value):
                _issue(issues, "invalid-field", "limit must be a positive integer", key=key, field_name=name)
                continue
        elif name == "modalities":
            if not isinstance(value, dict):
                _issue(issues, "invalid-field", "modalities must be an object", key=key, field_name=name)
                continue
            if set(value) - {"input", "output"}:
                _issue(issues, "invalid-field", "modalities has unsupported keys", key=key, field_name=name)
                continue
            lists = []
            valid = True
            for side in ("input", "output"):
                items = value.get(side)
                if (
                    not isinstance(items, list)
                    or len(items) > 16
                    or any(not isinstance(item, str) or not _text(item, 64) for item in items)
                    or len(set(items)) != len(items)
                ):
                    valid = False
                    break
                lists.append(list(items))
            if not valid:
                _issue(issues, "invalid-field", "invalid modalities arrays", key=key, field_name=name)
                continue
            value = {"input": lists[0], "output": lists[1]}
        elif name == "efforts":
            if (
                not isinstance(value, list)
                or any(not isinstance(item, str) or item not in EFFORTS for item in value)
                or len(set(value)) != len(value)
            ):
                _issue(issues, "invalid-field", "invalid effort list", key=key, field_name=name)
                continue
            value = list(value)
        elif name == "defaultEffort":
            if value is not None and (not isinstance(value, str) or value not in EFFORTS):
                _issue(issues, "invalid-field", "invalid default effort", key=key, field_name=name)
                continue
        elif name == "status":
            allowed = ALL_STATUSES if allow_retired_status else USER_STATUSES
            if not isinstance(value, str) or value not in allowed:
                _issue(issues, "invalid-field", "invalid status", key=key, field_name=name)
                continue
        elif not isinstance(value, bool):
            _issue(issues, "invalid-field", "expected a boolean", key=key, field_name=name)
            continue
        fields[name] = value
    return fields


def _merge_layers(
    layers: Sequence[tuple[str, Mapping[str, Any] | None]],
) -> tuple[dict[str, Any], dict[str, str]]:
    merged: dict[str, Any] = {}
    sources: dict[str, str] = {}
    for source, fields in layers:
        if not fields:
            continue
        for name, value in fields.items():
            merged[name] = value
            sources[name] = source
        # An explicit image-input denial supersedes lower input modalities.
        if fields.get("supportsImageInput") is False and "modalities" not in fields:
            modalities = merged.get("modalities")
            if isinstance(modalities, dict) and "image" in modalities.get("input", []):
                merged["modalities"] = {
                    **modalities,
                    "input": [item for item in modalities["input"] if item != "image"],
                }
    efforts = merged.get("efforts")
    if isinstance(efforts, list) and not efforts:
        merged["defaultEffort"] = None
        sources["defaultEffort"] = "derived-no-efforts"
    elif isinstance(efforts, list) and "defaultEffort" in merged and merged["defaultEffort"] is not None:
        default = merged["defaultEffort"]
        if default not in efforts:
            supported = sorted(efforts, key=lambda value: EFFORT_ORDER.get(value, 999))
            lower = [
                value
                for value in supported
                if EFFORT_ORDER.get(value, 999) <= EFFORT_ORDER.get(default, 999)
            ]
            merged["defaultEffort"] = lower[-1] if lower else supported[0]
    return merged, sources


def _provider_model_fields(record: Mapping[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for name in (
        "name",
        "description",
        "group",
        "officialDocs",
        "mode",
        "modalities",
        "contextWindow",
        "efforts",
        "defaultEffort",
        "supportsImageInput",
        "supportsFastMode",
        "supportsReasoning",
        "supportsToolCalls",
        "status",
    ):
        if name in record:
            fields[name] = record[name]
    if "maxOutput" in record and "maxOutputTokens" not in fields:
        fields["maxOutputTokens"] = record["maxOutput"]
    if "reasoning" in record and "supportsReasoning" not in fields:
        fields["supportsReasoning"] = record["reasoning"]
    return fields


def _preset_model_fields(model: Mapping[str, Any], engine: str) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for name, target in (
        ("name", "name"),
        ("description", "description"),
        ("group", "group"),
        ("contextWindow", "contextWindow"),
        ("supportsImageInput", "supportsImageInput"),
    ):
        if name in model:
            fields[target] = model[name]
    if "maxOutput" in model:
        fields["maxOutputTokens"] = model["maxOutput"]
    overrides = model.get("engineOverrides")
    if isinstance(overrides, dict):
        engine_fields = overrides.get(engine)
        if isinstance(engine_fields, dict):
            fields.update(_provider_model_fields(engine_fields))
    return fields


def _valid_catalog_model(record: Any) -> tuple[str, dict[str, Any]] | None:
    if not isinstance(record, dict):
        return None
    model_id = record.get("id")
    if not isinstance(model_id, str) or not MODEL_ID_RE.fullmatch(model_id):
        return None
    return model_id, dict(record)


def _provider_models(
    document: Any,
    issues: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    providers = document.get("providers") if isinstance(document, dict) else None
    if not isinstance(providers, dict):
        return {}
    result: dict[str, list[dict[str, Any]]] = {}
    for provider_id, records in providers.items():
        if not isinstance(provider_id, str) or not PROVIDER_ID_RE.fullmatch(provider_id):
            _issue(issues, "invalid-provider", "invalid provider identity")
            continue
        if not isinstance(records, list):
            _issue(issues, "invalid-provider", "provider models must be an array", key=provider_id)
            continue
        valid: list[dict[str, Any]] = []
        seen: dict[str, dict[str, Any]] = {}
        for record in records:
            parsed = _valid_catalog_model(record)
            if parsed is None:
                _issue(issues, "invalid-model", "invalid model record", key=provider_id)
                continue
            model_id, model = parsed
            if model_id in seen:
                if json.dumps(seen[model_id], sort_keys=True) == json.dumps(model, sort_keys=True):
                    continue  # Duplicate evidence, not a conflict.
                _issue(
                    issues,
                    "duplicate-model-identity",
                    "conflicting duplicate model identity was skipped",
                    key=f"{provider_id}:{model_id}",
                )
                seen[model_id] = model
                continue
            seen[model_id] = model
            valid.append(model)
        # Remove a conflicting identity (the later record replaced it in `seen`
        # but the first record may still be in `valid`).
        valid = [
            model
            for model in valid
            if json.dumps(seen.get(model["id"]), sort_keys=True) == json.dumps(model, sort_keys=True)
        ]
        result[provider_id] = valid
    return result


def _preset_index(
    document: Any,
    issues: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    presets: dict[str, dict[str, Any]] = {}
    names: dict[str, str] = {}
    if not isinstance(document, dict):
        return presets, names
    for provider in document.get("providers") or []:
        if isinstance(provider, dict) and isinstance(provider.get("id"), str):
            if isinstance(provider.get("name"), str):
                names.setdefault(provider["id"], provider["name"])
    raw_presets = document.get("presets")
    if not isinstance(raw_presets, list):
        return presets, names
    for preset in raw_presets:
        if not isinstance(preset, dict):
            _issue(issues, "invalid-preset", "invalid preset record")
            continue
        preset_id = preset.get("id")
        if not isinstance(preset_id, str) or not PROVIDER_ID_RE.fullmatch(preset_id):
            _issue(issues, "invalid-preset", "invalid preset identity")
            continue
        if preset_id in presets:
            _issue(issues, "duplicate-preset", "duplicate preset id was skipped", key=preset_id)
            continue
        presets[preset_id] = preset
        if isinstance(preset.get("name"), str) and preset["name"].strip():
            names[preset_id] = preset["name"]
    return presets, names


def _load_document(
    document: Any,
    path: str | os.PathLike[str] | None,
    default_path: Path,
    label: str,
    issues: list[dict[str, Any]],
) -> tuple[Any, str, str | None]:
    if document is not _UNSET:
        if document is None:
            return None, "unavailable", f"{label} not provided"
        return document, "available", None
    source = Path(path).expanduser() if path is not None else default_path
    try:
        data = _read_json(source, label, max_bytes=16 * 1024 * 1024)
    except MetadataError as exc:
        _issue(issues, "catalog-unreadable", str(exc))
        return None, "unavailable", str(exc)
    return data, "available", None


def load_user_overrides(path: str | os.PathLike[str]) -> UserOverrides:
    document = _read_json(path, "user model overrides")
    return parse_user_overrides(document)


def parse_user_overrides(document: Any) -> UserOverrides:
    issues: list[dict[str, Any]] = []
    if not isinstance(document, dict):
        raise MetadataError("user model overrides must be a JSON object")
    if document.get("version") != OVERRIDE_SCHEMA_VERSION:
        raise MetadataError("user model overrides must use version 1", code="OVERRIDES_VERSION_INVALID")
    result = UserOverrides(issues=issues)
    raw_base = document.get("baseModels", {})
    if not isinstance(raw_base, dict):
        _issue(issues, "invalid-section", "baseModels must be an object")
        raw_base = {}
    for model_id, raw_fields in raw_base.items():
        if not isinstance(model_id, str) or not MODEL_ID_RE.fullmatch(model_id):
            _issue(issues, "invalid-key", "invalid baseModels key")
            continue
        fields = sanitize_metadata(raw_fields, issues=issues, key=model_id)
        if fields:
            result.base_models[model_id] = fields
    raw_patches = document.get("patches", {})
    if not isinstance(raw_patches, dict):
        _issue(issues, "invalid-section", "patches must be an object")
        raw_patches = {}
    for key, raw_patch in raw_patches.items():
        parsed = parse_patch_key(key)
        if parsed is None:
            _issue(issues, "invalid-key", "invalid patch key")
            continue
        provider_id, model_id = parsed
        identity = f"{provider_id}:{model_id}"
        if not isinstance(raw_patch, dict):
            _issue(issues, "invalid-entry", "patch must be an object", key=identity)
            continue
        for name in set(raw_patch) - {"base", "perAgent"}:
            _issue(
                issues,
                "unsupported-field",
                "unsupported patch section",
                key=identity,
                field_name=str(name)[:64],
            )
        base = sanitize_metadata(raw_patch.get("base", {}), issues=issues, key=identity)
        per_agent: dict[str, dict[str, Any]] = {}
        raw_per_agent = raw_patch.get("perAgent", {})
        if not isinstance(raw_per_agent, dict):
            _issue(issues, "invalid-entry", "perAgent must be an object", key=identity)
            raw_per_agent = {}
        for engine, raw_fields in raw_per_agent.items():
            if engine not in {"claude-code", "codex", "pi"}:
                _issue(issues, "invalid-field", "unsupported perAgent engine", key=identity, field_name=str(engine)[:32])
                continue
            fields = sanitize_metadata(raw_fields, issues=issues, key=identity)
            if fields:
                per_agent[engine] = fields
        if base or per_agent:
            result.patches[identity] = {"base": base, "perAgent": per_agent}
    for section in set(document) - {"version", "baseModels", "patches"}:
        _issue(issues, "unsupported-section", "unsupported override section", field_name=str(section)[:64])
    return result


def _normalize_health_category(
    value: Any,
    *,
    issues: list[dict[str, Any]],
    identity: str,
    field_name: str,
) -> str | None:
    """Return an allowlisted category, never a supplier diagnostic string."""
    if not isinstance(value, str):
        _issue(
            issues,
            "health-category-invalid",
            "health category must be a string",
            key=identity,
            field_name=field_name,
        )
        return None
    token = value.strip()
    if token in HEALTH_CATEGORY_SET:
        return token
    alias = HEALTH_CATEGORY_ALIASES.get(token)
    if alias is not None:
        return alias
    _issue(
        issues,
        "health-category-rejected",
        "health category is not allowlisted",
        key=identity,
        field_name=field_name,
    )
    return None


def load_health(path: str | os.PathLike[str]) -> HealthInput:
    return parse_health(_read_json(path, "model health observations"))


def parse_health(document: Any) -> HealthInput:
    if not isinstance(document, dict) or document.get("schemaVersion") != HEALTH_SCHEMA_VERSION:
        raise MetadataError("health observations must use schemaVersion 1", code="HEALTH_INPUT_INVALID")
    raw = document.get("observations")
    if not isinstance(raw, dict):
        raise MetadataError("health observations must contain an observations object")
    result = HealthInput()
    for identity, observation in raw.items():
        if not isinstance(identity, str) or ":" not in identity:
            _issue(result.issues, "invalid-key", "invalid health identity")
            continue
        if not isinstance(observation, dict):
            _issue(result.issues, "invalid-entry", "health observation must be an object", key=identity)
            continue
        state = observation.get("state")
        if not isinstance(state, str) or state not in HEALTH_STATES:
            # An array/object cannot be interpreted as a state: reject that row,
            # keep every other observation.
            _issue(result.issues, "invalid-field", "invalid health state", key=identity, field_name="state")
            continue
        category: str | None = None
        category_field = "category" if "category" in observation else "reason"
        if category_field in observation:
            category = _normalize_health_category(
                observation.get(category_field),
                issues=result.issues,
                identity=identity,
                field_name=category_field,
            )
        if "category" in observation and "reason" in observation:
            other = _normalize_health_category(
                observation.get("reason"),
                issues=result.issues,
                identity=identity,
                field_name="reason",
            )
            if category is not None and other is not None and category != other:
                _issue(result.issues, "health-category-conflict", "health category and reason disagree", key=identity, field_name="category")
            elif category is None and other is not None:
                category = other
        if state == "unavailable" and category in {"available", "unobserved"}:
            _issue(
                result.issues,
                "health-category-state-mismatch",
                "health category does not match the unavailable state",
                key=identity,
                field_name="category",
            )
            category = None
        entry: dict[str, Any] = {"state": state, "category": category or "unspecified"}
        checked_at = observation.get("checkedAt")
        if checked_at is not None:
            if (
                not _text(checked_at, 64)
                or not HEALTH_CHECKED_AT_RE.fullmatch(checked_at)
            ):
                _issue(result.issues, "invalid-field", "checkedAt must be an ISO-8601 UTC timestamp", key=identity, field_name="checkedAt")
            else:
                entry["checkedAt"] = checked_at
        http_status = observation.get("httpStatus")
        if http_status is not None:
            if (
                isinstance(http_status, bool)
                or not isinstance(http_status, int)
                or not 100 <= http_status <= 599
            ):
                _issue(result.issues, "invalid-field", "invalid httpStatus", key=identity, field_name="httpStatus")
            else:
                entry["httpStatus"] = http_status
        for name in set(observation) - {"state", "category", "reason", "checkedAt", "httpStatus"}:
            _issue(result.issues, "unsupported-field", "unsupported health field", key=identity, field_name=str(name)[:32])
        result.observations[identity] = entry
    return result


def load_disabled(path: str | os.PathLike[str]) -> DisabledInput:
    return parse_disabled(_read_json(path, "disabled model overrides"))


def parse_disabled(document: Any) -> DisabledInput:
    if not isinstance(document, dict):
        raise MetadataError("disabled overrides must be a JSON object")
    result = DisabledInput()
    raw_models = document.get("disabledModels", {})
    if not isinstance(raw_models, dict):
        _issue(result.issues, "invalid-section", "disabledModels must be an object")
        raw_models = {}
    for identity, value in raw_models.items():
        if not isinstance(identity, str) or ":" not in identity:
            _issue(result.issues, "invalid-key", "invalid disabled model identity")
            continue
        if value is True:
            result.disabled_models.add(identity)
        elif value is not False:
            _issue(result.issues, "invalid-field", "disabled model value must be boolean", key=identity)
    raw_providers = document.get("disabledProviders", {})
    if not isinstance(raw_providers, dict):
        _issue(result.issues, "invalid-section", "disabledProviders must be an object")
        raw_providers = {}
    for provider_id, value in raw_providers.items():
        if not isinstance(provider_id, str) or not PROVIDER_ID_RE.fullmatch(provider_id):
            _issue(result.issues, "invalid-key", "invalid disabled provider identity")
            continue
        if value is True:
            result.disabled_providers.add(provider_id)
        elif value is not False:
            _issue(result.issues, "invalid-field", "disabled provider value must be boolean", key=provider_id)
    for section in set(document) - {"disabledModels", "disabledProviders"}:
        _issue(result.issues, "unsupported-section", "unsupported disabled section", field_name=str(section)[:32])
    return result


def load_prices(path: str | os.PathLike[str]) -> PriceInput:
    return parse_prices(_read_json(path, "user price overrides"))


def parse_prices(document: Any) -> PriceInput:
    if not isinstance(document, dict) or document.get("schemaVersion") != PRICE_SCHEMA_VERSION:
        raise MetadataError("price overrides must use schemaVersion 1", code="PRICE_INPUT_INVALID")
    raw = document.get("prices")
    if not isinstance(raw, dict):
        raise MetadataError("price overrides must contain a prices object")
    result = PriceInput()
    for identity, raw_price in raw.items():
        if not isinstance(identity, str) or ":" not in identity:
            _issue(result.issues, "invalid-key", "invalid price identity")
            continue
        if not isinstance(raw_price, dict):
            _issue(result.issues, "invalid-entry", "price must be an object", key=identity)
            continue
        fields: dict[str, Any] = {}
        for name in set(raw_price) - set(PRICE_FIELDS) - {"currency", "unit"}:
            _issue(result.issues, "unsupported-field", "unsupported price field", key=identity, field_name=str(name)[:32])
        for name in PRICE_FIELDS:
            value = raw_price.get(name)
            if value is None:
                continue
            if not _number(value):
                _issue(result.issues, "invalid-field", "price must be a non-negative number", key=identity, field_name=name)
                continue
            fields[name] = float(value)
        if "inputPerMtok" not in fields or "outputPerMtok" not in fields:
            _issue(
                result.issues,
                "invalid-entry",
                "price must include valid input and output rates",
                key=identity,
            )
            continue
        currency = raw_price.get("currency")
        if currency is not None and (not isinstance(currency, str) or currency not in {"USD", "CNY"}):
            _issue(result.issues, "invalid-field", "currency must be USD or CNY", key=identity, field_name="currency")
            continue
        unit = raw_price.get("unit", "per_mtok")
        if unit != "per_mtok":
            _issue(result.issues, "invalid-field", "price unit must be per_mtok", key=identity, field_name="unit")
            continue
        result.prices[identity] = {
            **fields,
            "currency": currency,
            "unit": "per_mtok",
        }
    return result


def _catalog_reference_price(record: Mapping[str, Any], issues: list[dict[str, Any]], identity: str) -> dict[str, Any] | None:
    cost = record.get("cost")
    if not isinstance(cost, dict):
        return None
    fields: dict[str, Any] = {}
    for source, target in (
        ("input", "inputPerMtok"),
        ("output", "outputPerMtok"),
        ("cacheRead", "cacheReadPerMtok"),
        ("cacheWrite", "cacheWritePerMtok"),
    ):
        value = cost.get(source)
        if value is None:
            continue
        if not _number(value):
            _issue(issues, "invalid-field", "catalog price field is not numeric", key=identity, field_name=source)
            continue
        fields[target] = float(value)
    if not fields:
        return None
    return {**fields, "currency": None, "unit": "per_mtok"}


def _clean_price(price: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not price:
        return None
    result = {name: price.get(name) for name in PRICE_FIELDS}
    result["currency"] = price.get("currency")
    result["unit"] = "per_mtok"
    result["source"] = price["source"]
    return result


def _health_projection(observation: Mapping[str, Any] | None) -> dict[str, Any]:
    """Project a display-safe state/category/description.

    Supplier diagnostics never reach the output: the category is an allowlisted
    token and the description is fixed text scoped to that token.  ``reason`` is
    retained as the canonical category token for unavailable states; unknown
    and unobserved states keep ``reason`` null so callers can distinguish
    "no evidence" from "known failure".
    """
    if observation is None:
        category = "unobserved"
        return {
            "state": "unknown",
            "reason": None,
            "category": category,
            "description": HEALTH_CATEGORIES[category],
            "checkedAt": None,
            "httpStatus": None,
            "source": "none",
        }
    state = observation["state"]
    supplied = observation.get("category", "unspecified")
    if state == "available":
        category = "available"
        reason = None
    elif state == "unknown":
        category = "unspecified"
        reason = None
    else:
        category = supplied if supplied in HEALTH_CATEGORY_SET else "unspecified"
        reason = category
    return {
        "state": state,
        "reason": reason,
        "category": category,
        "description": HEALTH_CATEGORIES[category],
        "checkedAt": observation.get("checkedAt"),
        "httpStatus": observation.get("httpStatus"),
        "source": "health-observation",
    }


def build_selector_catalog(
    *,
    providers_document: Any = _UNSET,
    provider_models_document: Any = _UNSET,
    providers_path: str | os.PathLike[str] | None = None,
    provider_models_path: str | os.PathLike[str] | None = None,
    overrides: UserOverrides | None = None,
    observed_metadata: Mapping[str, Mapping[str, Any]] | None = None,
    force_overrides: Mapping[str, Mapping[str, Any]] | None = None,
    health: HealthInput | None = None,
    disabled: DisabledInput | None = None,
    prices: PriceInput | None = None,
    engine: str = "claude-code",
    provider_filter: str | None = None,
) -> dict[str, Any]:
    issues: list[dict[str, Any]] = []
    providers_doc, preset_state, preset_error = _load_document(
        providers_document, providers_path, DEFAULT_PROVIDERS_PATH, "provider presets", issues
    )
    provider_models_doc, provider_models_state, provider_models_error = _load_document(
        provider_models_document,
        provider_models_path,
        DEFAULT_PROVIDER_MODELS_PATH,
        "provider model catalog",
        issues,
    )
    if provider_models_doc is not None and not (
        isinstance(provider_models_doc, dict)
        and provider_models_doc.get("schemaVersion") == 1
        and isinstance(provider_models_doc.get("providers"), dict)
    ):
        _issue(issues, "catalog-invalid", "provider model catalog has an unexpected shape")
        provider_models_doc = None
        provider_models_state = "unavailable"
        provider_models_error = "provider model catalog has an unexpected shape"
    if providers_doc is not None and not isinstance(providers_doc, dict):
        _issue(issues, "catalog-invalid", "provider presets have an unexpected shape")
        providers_doc = None
        preset_state = "unavailable"
        preset_error = "provider presets have an unexpected shape"

    provider_models = _provider_models(provider_models_doc, issues) if provider_models_doc else {}
    presets, provider_names = _preset_index(providers_doc, issues)
    def optional_mapping(value: Any, label: str) -> Mapping[str, Any]:
        if value is None:
            return {}
        if not isinstance(value, Mapping):
            _issue(issues, "invalid-optional-input", f"{label} must be a structured object")
            return {}
        return value

    def optional_input(value: Any, expected: type, label: str) -> Any:
        if value is None:
            return expected()
        if not isinstance(value, expected):
            _issue(issues, "invalid-optional-input", f"{label} must be a structured object")
            return expected()
        return value

    observed_raw = optional_mapping(observed_metadata, "observed metadata")
    force_raw = optional_mapping(force_overrides, "force overrides")
    observed: dict[str, dict[str, Any]] = {}
    for identity, raw in observed_raw.items():
        fields = sanitize_metadata(
            raw, issues=issues, key=str(identity), allow_retired_status=True
        )
        if fields and isinstance(identity, str):
            observed[identity] = fields
        elif fields:
            _issue(issues, "invalid-key", "observed metadata key must be a string")
    forced: dict[str, dict[str, Any]] = {}
    for identity, raw in force_raw.items():
        identity_text = str(identity)
        if not isinstance(raw, dict):
            _issue(issues, "invalid-force", "force override must be an object", key=identity_text)
            continue
        reason = raw.get("reason")
        if not _text(reason, 256):
            _issue(issues, "force-missing-reason", "force override requires a reason", key=identity_text)
            continue
        fields = sanitize_metadata(
            raw.get("fields"), issues=issues, key=identity_text, allow_retired_status=True
        )
        if fields and isinstance(identity, str):
            forced[identity] = fields
        elif fields:
            _issue(issues, "invalid-key", "force override key must be a string")
    override_data = optional_input(overrides, UserOverrides, "user overrides")
    health_data = optional_input(health, HealthInput, "health observations")
    disabled_data = optional_input(disabled, DisabledInput, "disabled overrides")
    price_data = optional_input(prices, PriceInput, "price overrides")

    provider_ids = sorted(set(provider_models) | set(presets))
    rows: list[dict[str, Any]] = []
    applied_overrides: set[str] = set()
    for provider_id in provider_ids:
        if provider_filter is not None and provider_id != provider_filter:
            continue
        provider_name = provider_names.get(provider_id, provider_id)
        provider_models_rows = provider_models.get(provider_id) or []
        preset = presets.get(provider_id)
        preset_by_id: dict[str, dict[str, Any]] = {}
        if preset is not None:
            for model in preset.get("models") or []:
                if not isinstance(model, dict):
                    _issue(issues, "invalid-preset-model", "invalid preset model", key=provider_id)
                    continue
                model_id = model.get("id")
                engines = model.get("engines")
                if engines is not None and (not isinstance(engines, list) or engine not in engines):
                    continue
                if not isinstance(model_id, str) or not MODEL_ID_RE.fullmatch(model_id):
                    continue
                if model_id in preset_by_id:
                    _issue(
                        issues,
                        "duplicate-preset-model",
                        "duplicate preset model id was skipped",
                        key=f"{provider_id}:{model_id}",
                    )
                    continue
                preset_by_id[model_id] = model
        preset_rows = list(preset_by_id.values())
        use_provider_models = bool(provider_models_rows)
        chosen = provider_models_rows if use_provider_models else preset_rows
        for record in chosen:
            model_id = record["id"]
            identity = f"{provider_id}:{model_id}"
            preset_record = preset_by_id.get(model_id)
            preset_fields = sanitize_metadata(
                _preset_model_fields(preset_record, engine) if preset_record else {},
                issues=issues,
                key=identity,
                allow_retired_status=True,
            )
            provider_fields = sanitize_metadata(
                _provider_model_fields(record) if use_provider_models else {},
                issues=issues,
                key=identity,
                allow_retired_status=True,
            )
            user_base = override_data.base_models.get(model_id)
            patch = override_data.patches.get(identity)
            if user_base is not None:
                applied_overrides.add(f"base:{model_id}")
            if patch is not None and (
                patch.get("base") or patch.get("perAgent", {}).get(engine)
            ):
                applied_overrides.add(identity)
            layers: list[tuple[str, Mapping[str, Any] | None]] = [
                ("upstream-preset-catalog", preset_fields),
                ("upstream-provider-catalog", provider_fields),
                ("provider-observed", observed.get(identity)),
                ("verified-force-override", forced.get(identity)),
                ("user-override", user_base),
            ]
            if patch is not None:
                layers.append(("user-override", patch.get("base")))
                per_agent = patch.get("perAgent", {}).get(engine)
                layers.append(("user-override", per_agent))
            merged, sources = _merge_layers(layers)
            context_window = merged.get("contextWindow")
            max_output = merged.get("maxOutputTokens")
            if (
                isinstance(context_window, int)
                and isinstance(max_output, int)
                and max_output > context_window
            ):
                _issue(
                    issues,
                    "context-limit-inconsistent",
                    "maxOutputTokens exceeds contextWindow",
                    key=identity,
                )
            catalog_price = (
                _catalog_reference_price(record, issues, identity)
                if use_provider_models
                else None
            )
            user_price = price_data.prices.get(identity)
            if user_price is not None:
                price = _clean_price({**user_price, "source": "user-override"})
                price_source = "user-override"
            elif catalog_price is not None:
                price = _clean_price({**catalog_price, "source": "upstream-provider-catalog"})
                price_source = "upstream-provider-catalog"
            else:
                price = None
                price_source = "unknown"
            observation = health_data.observations.get(identity)
            health_row = _health_projection(observation)
            provider_disabled = provider_id in disabled_data.disabled_providers
            model_disabled = identity in disabled_data.disabled_models
            is_disabled = provider_disabled or model_disabled
            status = merged.get("status") or "unknown"
            blocked_reason = None
            if provider_disabled:
                blocked_reason = "disabled-provider"
            elif model_disabled:
                blocked_reason = "disabled-model"
            elif status == "retired":
                blocked_reason = "retired"
            elif health_row["state"] == "unavailable":
                blocked_reason = "health-unavailable"
            selectable = blocked_reason is None
            name = merged.get("name")
            row = {
                "identity": identity,
                "providerId": provider_id,
                "providerName": provider_name,
                "modelId": model_id,
                "name": name,
                "displayName": name or model_id,
                "nameSource": sources.get("name", "unknown"),
                "description": merged.get("description"),
                "group": merged.get("group"),
                "officialDocs": merged.get("officialDocs"),
                "mode": merged.get("mode"),
                "status": status,
                "statusSource": sources.get("status", "unknown"),
                "contextWindow": merged.get("contextWindow"),
                "contextWindowSource": sources.get("contextWindow", "unknown"),
                "maxOutputTokens": merged.get("maxOutputTokens"),
                "maxOutputTokensSource": sources.get("maxOutputTokens", "unknown"),
                "modalities": merged.get("modalities"),
                "efforts": merged.get("efforts"),
                "effortsSource": sources.get("efforts", "unknown"),
                "defaultEffort": merged.get("defaultEffort"),
                "defaultEffortSource": sources.get("defaultEffort", "unknown"),
                "supportsImageInput": merged.get("supportsImageInput"),
                "supportsImageInputSource": sources.get("supportsImageInput", "unknown"),
                "supportsFastMode": merged.get("supportsFastMode"),
                "supportsFastModeSource": sources.get("supportsFastMode", "unknown"),
                "supportsReasoning": merged.get("supportsReasoning"),
                "supportsReasoningSource": sources.get("supportsReasoning", "unknown"),
                "supportsToolCalls": merged.get("supportsToolCalls"),
                "supportsToolCallsSource": sources.get("supportsToolCalls", "unknown"),
                "price": price,
                "priceSource": price_source,
                "disabled": is_disabled,
                "blockedReason": blocked_reason,
                "selectable": selectable,
                "health": health_row,
                "sources": dict(sources),
            }
            rows.append(row)
    rows.sort(key=lambda row: (row["providerId"], row["modelId"]))
    if provider_models_state == "available" and provider_models:
        catalog_state = "available"
    elif preset_state == "available" and presets:
        catalog_state = "fallback"
    elif provider_models_state == "available" and provider_models_doc is not None:
        # A valid but empty provider catalog is still a successful read.
        catalog_state = "available"
    else:
        catalog_state = "unavailable"
    dormant = len(override_data.base_models) + len(override_data.patches) - len(applied_overrides)
    health_counts = {"available": 0, "unavailable": 0, "unknown": 0}
    for row in rows:
        health_counts[row["health"]["state"]] += 1
    return {
        "schemaVersion": SELECTOR_SCHEMA_VERSION,
        "engine": engine,
        "catalog": {
            "state": catalog_state,
            "providerModels": {
                "state": provider_models_state,
                "schemaVersion": provider_models_doc.get("schemaVersion")
                if isinstance(provider_models_doc, dict)
                else None,
                "generatedAt": provider_models_doc.get("generatedAt")
                if isinstance(provider_models_doc, dict)
                else None,
                "reason": provider_models_error,
            },
            "presets": {
                "state": preset_state,
                "reason": preset_error,
            },
            "warnings": issues,
        },
        "overrides": {
            "applied": len(applied_overrides),
            "dormant": max(0, dormant),
            "errors": override_data.issues,
        },
        "prices": {
            "applied": sum(1 for row in rows if row["priceSource"] == "user-override"),
            "errors": price_data.issues,
        },
        "health": {
            "counts": health_counts,
            "provided": len(health_data.observations),
            "errors": health_data.issues,
        },
        "disabled": {
            "models": len(disabled_data.disabled_models),
            "providers": len(disabled_data.disabled_providers),
            "errors": disabled_data.issues,
        },
        "models": rows,
    }
