"""Receipt-level model usage and cost ledger for self-hosted tasks (S08).

The ledger accepts the execution facts already emitted by the native Claude
Code result and by the upstream task cost/usage panel shape:

* ``modelUsage`` / ``turnUsageDetails.perModelTokens`` token counters;
* ``turnUsageDetails.perModelCost`` and ``turnCost`` money facts;
* ``billingSource``, provider, engine and the four token columns used by
  ``daily_token_attribution``;
* the account, partner, project, task and round identifiers supplied by the
  operator/task adapter.

Only allow-listed facts are persisted.  Prompts, messages, credentials,
endpoints and private paths are never copied into the ledger.  Prices are
looked up once at import time and snapshotted on the receipt, so a later price
change can explain new receipts without rewriting history.

The implementation uses only the Python standard library and the existing
``model_metadata`` price-override parser; it makes no network or model call.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import stat
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

try:  # package import and direct script import
    from .model_metadata import MetadataError, MODEL_ID_RE, PRICE_FIELDS, load_prices
except ImportError:  # pragma: no cover - direct script execution
    from model_metadata import MetadataError, MODEL_ID_RE, PRICE_FIELDS, load_prices  # type: ignore[no-redef]

LEDGER_SCHEMA_VERSION = 1
LEDGER_INTERFACE_VERSION = 1
MAX_RECEIPT_FILE_BYTES = 4 * 1024 * 1024
MAX_RECEIPTS_PER_IMPORT = 1000
MAX_LIST_RECEIPTS = 10000
MAX_ID_LENGTH = 128
MAX_MODEL_LENGTH = 256

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$")
ENGINE_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
ENGINE_ALIASES = {
    "claude": "claude-code",
    "claude-code": "claude-code",
    "codex": "codex",
    "pi": "pi",
    "auxiliary": "auxiliary",
    "unknown": "unknown",
}
BILLING_SOURCES = frozenset({"subscription", "cindy-ai", "provider", "platform-gift", "unknown"})
BILLING_ALIASES = {
    "subscription": "subscription",
    "cindy-ai": "cindy-ai",
    "gateway": "cindy-ai",
    "provider": "provider",
    "api": "provider",
    "platform-gift": "platform-gift",
    "gift": "platform-gift",
    "free": "platform-gift",
    "unknown": "unknown",
    "": "unknown",
}
TOKEN_FIELDS = ("inputTokens", "outputTokens", "cacheReadTokens", "cacheCreateTokens")
TOKEN_ALIASES = {
    "inputTokens": ("inputTokens", "input_tokens", "promptTokens", "prompt_tokens", "input"),
    "outputTokens": ("outputTokens", "output_tokens", "completionTokens", "completion_tokens", "output"),
    "cacheReadTokens": (
        "cacheReadTokens", "cache_read_tokens", "cacheReadInputTokens", "cache_read_input_tokens",
        "cachedInputTokens", "cached_input_tokens",
    ),
    "cacheCreateTokens": (
        "cacheCreateTokens", "cache_create_tokens", "cacheCreationInputTokens",
        "cache_creation_input_tokens", "cacheWriteTokens", "cache_write_tokens",
    ),
}
TOTAL_ALIASES = ("totalTokens", "total_tokens", "total")
MONEY_FIELDS = {
    "amount": ("amount", "cost", "costUsd", "cost_usd"),
    "currency": ("currency",),
    "kind": ("kind",),
    "approximate": ("approximate",),
}
FORBIDDEN_FIELDS = frozenset({
    "messages", "prompt", "prompts", "content", "credential", "credentials",
    "token", "apiKey", "api_key", "authorization", "baseUrl", "base_url",
    "endpoint", "endpoints", "workspace", "path", "filePath", "file_path",
})


class LedgerError(Exception):
    """A ledger input/configuration error with a stable code."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        category: str = "ledger_invalid",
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


def _parse_time(value: Any, warnings: list[str]) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        seconds = float(value)
        if seconds > 10_000_000_000:  # milliseconds since epoch
            seconds /= 1000.0
        try:
            return _iso(datetime.fromtimestamp(seconds, timezone.utc))
        except (OverflowError, OSError, ValueError):
            warnings.append("invalid-timestamp")
            return _iso(_utcnow())
    if isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return _iso(parsed)
        except ValueError:
            warnings.append("invalid-timestamp")
    return _iso(_utcnow())


def _first(mapping: Mapping[str, Any], names: Sequence[str]) -> Any:
    for name in names:
        if name in mapping and mapping[name] is not None:
            return mapping[name]
    return None


def _safe_id(value: Any, label: str, *, required: bool = False) -> str | None:
    if value is None or value == "":
        if required:
            raise LedgerError("RECEIPT_METADATA_MISSING", f"receipt is missing {label}", category="config_invalid")
        return None
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise LedgerError("RECEIPT_METADATA_INVALID", f"receipt {label} is not a safe identifier", category="config_invalid")
    return value


def _model_id(value: Any, *, required: bool = True) -> str | None:
    if value is None or value == "":
        if required:
            raise LedgerError("RECEIPT_MODEL_MISSING", "receipt is missing a model identifier", category="config_invalid")
        return None
    if not isinstance(value, str) or not MODEL_ID_RE.fullmatch(value):
        raise LedgerError("RECEIPT_MODEL_INVALID", "receipt model identifier is invalid", category="config_invalid")
    return value


def _engine(value: Any, warnings: list[str]) -> str:
    if value is None or value == "":
        return "unknown"
    if not isinstance(value, str) or not ENGINE_RE.fullmatch(value):
        raise LedgerError("RECEIPT_ENGINE_INVALID", "receipt engine is invalid", category="config_invalid")
    normalized = ENGINE_ALIASES.get(value.lower())
    if normalized is None:
        raise LedgerError("RECEIPT_ENGINE_INVALID", "receipt engine is not supported", category="config_invalid")
    return normalized


def _billing_source(value: Any, warnings: list[str]) -> str:
    if value is None or value == "":
        return "unknown"
    if not isinstance(value, str):
        warnings.append("invalid-billing-source")
        return "unknown"
    normalized = BILLING_ALIASES.get(value.strip().lower())
    if normalized is None:
        warnings.append("unknown-billing-source")
        return "unknown"
    return normalized


def _integer(value: Any, label: str, warnings: list[str]) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        warnings.append("invalid-token-count")
        return None
    if isinstance(value, int):
        number = value
    elif isinstance(value, float) and math.isfinite(value) and value.is_integer():
        number = int(value)
    else:
        warnings.append("invalid-token-count")
        return None
    if number < 0:
        warnings.append("invalid-token-count")
        return None
    return number


def _tokens(mapping: Mapping[str, Any], warnings: list[str]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for field, aliases in TOKEN_ALIASES.items():
        result[field] = _integer(_first(mapping, aliases), field, warnings)
    total = _integer(_first(mapping, TOTAL_ALIASES), "total", warnings)
    result["reportedTotalTokens"] = total
    if all(result[field] is not None for field in TOKEN_FIELDS):
        computed = sum(result[field] for field in TOKEN_FIELDS)
        result["totalTokens"] = computed
        result["status"] = "exact"
        if total is not None and total != computed:
            warnings.append("token-total-mismatch")
    elif any(result[field] is not None for field in TOKEN_FIELDS):
        result["totalTokens"] = None
        result["status"] = "partial"
    else:
        result["totalTokens"] = None
        result["status"] = "missing"
    return result


def _money(value: Any, warnings: list[str], *, default_currency: str | None = None,
           default_kind: str = "actual-cost") -> dict[str, Any] | None:
    if value is None:
        return None
    amount_raw: Any
    currency: Any = default_currency
    kind: Any = default_kind
    approximate: Any = None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        amount_raw = value
    elif isinstance(value, Mapping):
        amount_raw = _first(value, MONEY_FIELDS["amount"])
        currency = _first(value, MONEY_FIELDS["currency"]) or currency
        kind = _first(value, MONEY_FIELDS["kind"]) or kind
        approximate = _first(value, MONEY_FIELDS["approximate"])
    else:
        warnings.append("invalid-money")
        return None
    if isinstance(amount_raw, bool) or not isinstance(amount_raw, (int, float)) or not math.isfinite(amount_raw) or amount_raw < 0:
        warnings.append("invalid-money")
        return None
    if currency not in {None, "USD", "CNY"}:
        warnings.append("invalid-currency")
        return None
    if kind not in {"actual-cost", "value-estimate"}:
        warnings.append("invalid-money-kind")
        return None
    return {
        "amount": round(float(amount_raw), 12),
        "currency": currency,
        "kind": kind,
        "approximate": bool(approximate) if isinstance(approximate, bool) else kind == "value-estimate",
    }


def _money_key(money: Mapping[str, Any]) -> tuple[str | None, str]:
    return money.get("currency"), str(money.get("kind"))


def _sum_money(items: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[tuple[str | None, str], dict[str, Any]] = {}
    for item in items:
        key = _money_key(item)
        if key[0] is None:
            continue
        if key not in buckets:
            buckets[key] = {
                "amount": 0.0,
                "currency": key[0],
                "kind": key[1],
                "approximate": False,
            }
        bucket = buckets[key]
        bucket["amount"] = round(bucket["amount"] + float(item["amount"]), 12)
        bucket["approximate"] = bucket["approximate"] or bool(item.get("approximate"))
    return [buckets[key] for key in sorted(buckets, key=lambda item: (str(item[0]), item[1]))]


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _normalized_payload(raw: Mapping[str, Any]) -> Mapping[str, Any]:
    """Unwrap a ModelService result or upstream agentMeta while retaining safe metadata."""
    merged = dict(raw)
    result = raw.get("result")
    if isinstance(result, Mapping):
        merged.pop("result", None)
        for key, value in result.items():
            if key == "modelIdentity":
                continue
            merged.setdefault(key, value)
    selection = raw.get("selection")
    if isinstance(selection, Mapping):
        for source, target in (("engine", "engine"), ("providerId", "providerId"), ("model", "model")):
            if merged.get(target) is None and selection.get(source) is not None:
                merged[target] = selection[source]
    for container_name in ("agentMeta", "agent_meta", "meta"):
        container = raw.get(container_name)
        if isinstance(container, Mapping):
            for key in (
                "turnCost", "turnCostUsd", "turnCostIsEstimate", "turnUsageDetails",
                "model", "providerId", "provider_id", "engine", "harness", "billingSource",
                "billing_source",
            ):
                if key in container and merged.get(key) is None:
                    merged[key] = container[key]
    return merged


def _price_map(path: str | os.PathLike[str] | None, warnings: list[str]) -> dict[str, dict[str, Any]]:
    if path is None:
        return {}
    try:
        loaded = load_prices(path)
    except MetadataError as exc:
        raise LedgerError("PRICE_FILE_INVALID", "price override file is invalid", category="config_invalid", detail=exc.code) from None
    for issue in loaded.issues:
        # Never copy supplier/private issue text; keep only the stable issue code.
        code = issue.get("code") if isinstance(issue, dict) else None
        if isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,31}", code):
            warnings.append("price-file-" + code)
    return dict(loaded.prices)


def _lookup_price(
    price_map: Mapping[str, Mapping[str, Any]],
    provider_id: str | None,
    model: str,
    warnings: list[str],
) -> dict[str, Any] | None:
    identity: str | None = None
    if provider_id:
        candidate = f"{provider_id}:{model}"
        if candidate in price_map:
            identity = candidate
    if identity is None:
        matches = [key for key in price_map if key.endswith(":" + model)]
        if len(matches) == 1:
            identity = matches[0]
        elif len(matches) > 1:
            warnings.append("ambiguous-price-identity")
            return None
    if identity is None:
        return None
    raw = price_map[identity]
    fields = {field: raw.get(field) for field in PRICE_FIELDS}
    if fields["inputPerMtok"] is None or fields["outputPerMtok"] is None:
        warnings.append("price-incomplete")
        return None
    currency = raw.get("currency")
    if currency not in {None, "USD", "CNY"}:
        warnings.append("invalid-currency")
        return None
    return {
        "identity": identity,
        "currency": currency,
        "unit": "per_mtok",
        "source": "user-override",
        **fields,
    }


def _estimate(tokens: Mapping[str, Any], price: Mapping[str, Any] | None, warnings: list[str]) -> dict[str, Any] | None:
    if price is None or tokens.get("status") != "exact":
        return None
    if tokens.get("totalTokens") is None:
        return None
    if price.get("currency") not in {"USD", "CNY"}:
        warnings.append("price-currency-missing")
        return None
    total = 0.0
    for field, rate_field in (
        ("inputTokens", "inputPerMtok"),
        ("outputTokens", "outputPerMtok"),
        ("cacheReadTokens", "cacheReadPerMtok"),
        ("cacheCreateTokens", "cacheWritePerMtok"),
    ):
        count = tokens.get(field)
        rate = price.get(rate_field)
        if count is None:
            return None
        if count == 0:
            continue
        if rate is None:
            warnings.append("price-cache-rate-missing:" + rate_field)
            return None
        total += float(count) * float(rate) / 1_000_000.0
    return {
        "amount": round(total, 12),
        "currency": price["currency"],
        "kind": "value-estimate",
        "approximate": True,
    }


def _embedded_price(raw: Mapping[str, Any], provider: str | None, model: str) -> dict[str, Any] | None:
    value = raw.get("price")
    if value is None:
        value = raw.get("pricing")
    if not isinstance(value, Mapping):
        return None
    fields = {field: value.get(field) for field in PRICE_FIELDS}
    if fields["inputPerMtok"] is None or fields["outputPerMtok"] is None:
        return None
    currency = value.get("currency")
    if currency not in {None, "USD", "CNY"}:
        return None
    return {
        "identity": f"{provider}:{model}" if provider else model,
        "currency": currency,
        "unit": "per_mtok",
        "source": "receipt-price",
        **fields,
    }


def _has_usage_values(value: Mapping[str, Any]) -> bool:
    if any(_first(value, aliases) is not None for aliases in TOKEN_ALIASES.values()):
        return True
    return _first(value, TOTAL_ALIASES) is not None


def _normalize_model_rows(
    raw: Mapping[str, Any],
    top_tokens: Mapping[str, Any],
    top_model: str | None,
    top_provider: str | None,
    top_engine: str,
    top_billing: str,
    price_map: Mapping[str, Mapping[str, Any]],
    warnings: list[str],
) -> list[dict[str, Any]]:
    details = raw.get("turnUsageDetails")
    details = details if isinstance(details, Mapping) else {}
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add_row(model: Any, token_source: Mapping[str, Any], cost_value: Any = None,
                provider: str | None = None, engine: str | None = None,
                billing: str | None = None, cost_currency: str | None = None) -> None:
        model_id = _model_id(model, required=False)
        if model_id is None:
            return
        key = (model_id, provider or top_provider or "", engine or top_engine, billing or top_billing)
        if any((row["model"], row.get("providerId") or "", row["engine"], row["billingSource"]) == key for row in rows):
            return
        local_warnings: list[str] = []
        tokens = _tokens(token_source, local_warnings)
        pricing = _lookup_price(price_map, provider or top_provider, model_id, local_warnings)
        estimated = _estimate(tokens, pricing, local_warnings)
        rows.append({
            "model": model_id,
            "engine": engine or top_engine,
            "providerId": provider or top_provider,
            "billingSource": billing or top_billing,
            "usage": tokens,
            "reportedCost": (
                _money(cost_value, local_warnings, default_currency=cost_currency)
                if cost_value is not None else None
            ),
            "estimatedCosts": [estimated] if estimated else [],
            "pricing": pricing,
            "warnings": local_warnings,
        })
        warnings.extend(local_warnings)
        seen.add(model_id)

    per_tokens = details.get("perModelTokens")
    if isinstance(per_tokens, list):
        for item in per_tokens:
            if not isinstance(item, Mapping):
                continue
            model = item.get("model")
            value = item.get("usage") if isinstance(item.get("usage"), Mapping) else item
            if not _has_usage_values(value):
                continue
            add_row(model, value, provider=item.get("providerId") or item.get("provider_id"),
                    billing=item.get("billingSource") or item.get("billing_source"))
    per_cost = details.get("perModelCost")
    cost_map: dict[str, Any] = {}
    if isinstance(per_cost, list):
        for item in per_cost:
            if isinstance(item, Mapping) and isinstance(item.get("model"), str):
                value = item.get("money")
                if value is None and "costUSD" in item:
                    value = {"amount": item["costUSD"], "currency": "USD", "kind": "actual-cost"}
                if value is None and "costUsd" in item:
                    value = {"amount": item["costUsd"], "currency": "USD", "kind": "actual-cost"}
                if value is None:
                    value = {key: item[key] for key in ("amount", "currency", "kind", "approximate") if key in item}
                if value:
                    cost_map[item["model"]] = value
    model_usage = raw.get("modelUsage")
    if not isinstance(model_usage, Mapping):
        model_usage = raw.get("model_usage")
    if isinstance(model_usage, Mapping):
        entries = [(model, item) for model, item in model_usage.items() if isinstance(item, Mapping)]
        has_split_usage = any(
            _has_usage_values(item.get("usage") if isinstance(item.get("usage"), Mapping) else item)
            for _, item in entries
        )
        for model, item in entries:
            usage = item.get("usage") if isinstance(item.get("usage"), Mapping) else item
            cost = item.get("money")
            cost_currency = None
            if cost is None and "costUSD" in item:
                cost = item["costUSD"]
                cost_currency = "USD"
            matches = [row for row in rows if row["model"] == model]
            if matches:
                for row in matches:
                    if row["reportedCost"] is None and cost is not None:
                        row["reportedCost"] = _money(
                            cost, row["warnings"], default_currency=cost_currency
                        )
            elif has_split_usage and _has_usage_values(usage):
                add_row(model, usage, cost_value=cost, cost_currency=cost_currency)
            elif not rows and not has_split_usage and len(entries) == 1:
                # A canonical-model-only map still names the one model; keep the
                # aggregate top-level token counters rather than losing them.
                add_row(model, top_tokens, cost_value=cost, cost_currency=cost_currency)
    if not rows and top_model:
        add_row(top_model, top_tokens, cost_value=None)
    # Attach per-model costs after rows are known.
    for row in rows:
        if row["reportedCost"] is None and row["model"] in cost_map:
            row["reportedCost"] = _money(cost_map[row["model"]], row["warnings"])
    if not rows and not top_model:
        warnings.append("missing-model")
    return rows


def _aggregate_model_tokens(rows: Sequence[Mapping[str, Any]], fallback: Mapping[str, Any], warnings: list[str]) -> dict[str, Any]:
    if not rows:
        return dict(fallback)
    result: dict[str, Any] = {}
    for field in TOKEN_FIELDS:
        values = [row["usage"].get(field) for row in rows]
        result[field] = sum(values) if all(value is not None for value in values) else None
    result["reportedTotalTokens"] = None
    if all(result[field] is not None for field in TOKEN_FIELDS):
        result["totalTokens"] = sum(result[field] for field in TOKEN_FIELDS)
        result["status"] = "exact"
    elif any(result[field] is not None for field in TOKEN_FIELDS):
        result["totalTokens"] = None
        result["status"] = "partial"
    else:
        result["totalTokens"] = None
        result["status"] = "missing"
    return result


def normalize_receipt(
    raw: Mapping[str, Any],
    *,
    fallback: Mapping[str, Any] | None = None,
    price_map: Mapping[str, Mapping[str, Any]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise LedgerError("RECEIPT_INVALID", "receipt must be a JSON object", category="config_invalid")
    raw = _normalized_payload(raw)
    fallback = fallback or {}
    warnings: list[str] = []
    redacted = sum(1 for key in raw if key in FORBIDDEN_FIELDS)
    account = _safe_id(_first(raw, ("accountId", "account_id", "account")) or fallback.get("account"),
                       "account", required=True)
    partner = _safe_id(_first(raw, ("partnerId", "partner_id", "partner")) or fallback.get("partner"),
                       "partner")
    project = _safe_id(_first(raw, ("projectId", "project_id", "project")) or fallback.get("project"),
                       "project", required=True)
    task = _safe_id(_first(raw, ("taskId", "task_id", "task")) or fallback.get("task"),
                    "task", required=True)
    round_id = _safe_id(_first(raw, ("roundId", "round_id", "round", "turnId", "turn_id")) or fallback.get("round"),
                        "round")
    engine = _engine(_first(raw, ("engine", "harness", "agent")) or fallback.get("engine"), warnings)
    provider = _safe_id(_first(raw, ("providerId", "provider_id", "provider")) or fallback.get("provider"),
                        "provider")
    billing = _billing_source(
        _first(raw, ("billingSource", "billing_source", "billing")) or fallback.get("billing_source"),
        warnings,
    )
    model = _model_id(
        _first(raw, ("model", "modelId", "model_id", "usageModel")) or fallback.get("model"),
        required=False,
    )
    raw_timestamp = _first(raw, ("at", "timestamp", "recordedAt", "recorded_at", "finishedAt", "finished_at"))
    timestamp = _parse_time(raw_timestamp, warnings)
    if raw_timestamp is None:
        warnings.append("missing-timestamp")
    if redacted:
        warnings.append("sensitive-fields-ignored")
    price_map = price_map or {}
    details = raw.get("turnUsageDetails")
    details = details if isinstance(details, Mapping) else {}
    top_tokens = _tokens(details if details else raw.get("usage", raw) if isinstance(raw.get("usage"), Mapping) else raw, warnings)
    models = _normalize_model_rows(raw, top_tokens, model, provider, engine, billing, price_map, warnings)
    for row in models:
        if row.get("pricing") is None:
            embedded = _embedded_price(raw, row.get("providerId"), row["model"])
            if embedded is not None:
                row["pricing"] = embedded
                row["estimatedCosts"] = [
                    item for item in [_estimate(row["usage"], embedded, row["warnings"])] if item
                ]
    if model is None and models:
        model = models[0]["model"]
    if model is None:
        raise LedgerError("RECEIPT_MODEL_MISSING", "receipt is missing a model identifier", category="config_invalid")
    aggregate_tokens = _aggregate_model_tokens(models, top_tokens, warnings)
    if aggregate_tokens.get("status") == "partial":
        warnings.append("partial-token-usage")
    elif aggregate_tokens.get("status") == "missing":
        warnings.append("missing-token-usage")

    reported: dict[str, Any] | None = None
    for key in ("turnCost", "turn_cost", "reportedCost", "reported_cost", "cost"):
        if key in raw and raw[key] is not None:
            reported = _money(raw[key], warnings)
            break
    if reported is None:
        for key, currency in (("total_cost_usd", "USD"), ("totalCostUsd", "USD"), ("costUSD", "USD"), ("costUsd", "USD"), ("turnCostUsd", "USD")):
            if key in raw and raw[key] is not None:
                number = _money(raw[key], warnings, default_currency=currency)
                if number is not None:
                    reported = number
                    break
    if reported is None:
        per_model = [row["reportedCost"] for row in models if row.get("reportedCost")]
        if per_model and len({_money_key(item) for item in per_model}) == 1:
            reported = {
                "amount": round(sum(float(item["amount"]) for item in per_model), 12),
                "currency": per_model[0]["currency"],
                "kind": per_model[0]["kind"],
                "approximate": any(item["approximate"] for item in per_model),
            }
        elif len(per_model) > 1:
            warnings.append("mixed-model-costs")
    estimated_costs: list[dict[str, Any]] = []
    for model_row in models:
        estimated_costs.extend(model_row.get("estimatedCosts") or [])
    estimated_costs = _sum_money(estimated_costs)
    if len({item["currency"] for item in estimated_costs}) > 1:
        warnings.append("mixed-estimate-currencies")
    if reported is not None:
        cost_status = "reported"
        primary_cost = reported
    elif billing in {"subscription", "platform-gift"}:
        cost_status = "subscription-value" if billing == "subscription" and estimated_costs else (
            "platform-gift-value" if billing == "platform-gift" and estimated_costs else (
                "subscription-no-price" if billing == "subscription" else "platform-gift-no-price"
            )
        )
        primary_cost = estimated_costs[0] if len(estimated_costs) == 1 else None
    elif aggregate_tokens.get("status") == "missing":
        cost_status = "missing-tokens"
        primary_cost = None
    elif estimated_costs:
        cost_status = "estimated"
        primary_cost = estimated_costs[0] if len(estimated_costs) == 1 else None
    elif any(row.get("pricing") is None for row in models):
        cost_status = "missing-price"
        primary_cost = None
    else:
        cost_status = "missing-currency"
        primary_cost = None
    if any(row.get("pricing") is None for row in models) and cost_status not in {"subscription-no-price", "platform-gift-no-price"}:
        if cost_status != "reported":
            warnings.append("missing-price")
    pricing = next((row.get("pricing") for row in models if row.get("pricing")), None)
    # The receipt identity is based on execution facts, not on a later price
    # lookup.  Re-importing the same receipt after a price change must remain
    # idempotent and keep the original price snapshot.
    fact_models = [
        {
            "model": row["model"],
            "engine": row["engine"],
            "providerId": row.get("providerId"),
            "billingSource": row["billingSource"],
            "usage": row["usage"],
            "reportedCost": row.get("reportedCost"),
        }
        for row in models
    ]
    fact_canonical = {
        "accountId": account,
        "partnerId": partner,
        "projectId": project,
        "taskId": task,
        "roundId": round_id,
        "engine": engine,
        "providerId": provider,
        "billingSource": billing,
        "model": model,
        "usage": aggregate_tokens,
        "reportedCost": reported,
        "models": fact_models,
    }
    content_hash = hashlib.sha256(_json(fact_canonical).encode()).hexdigest()
    receipt_id = _safe_id(
        _first(raw, ("receiptId", "receipt_id", "id")) or fallback.get("receipt_id"),
        "receipt id",
    ) or ("derived-" + content_hash[:24])
    dedupe_key = "receipt:" + receipt_id
    logical_key = None
    if round_id:
        logical_key = "round:" + hashlib.sha256(_json({
            "account": account, "project": project, "task": task, "round": round_id,
            "engine": engine, "provider": provider, "model": model,
        }).encode()).hexdigest()
    result = {
        "schemaVersion": LEDGER_SCHEMA_VERSION,
        "receiptId": receipt_id,
        "dedupeKey": dedupe_key,
        "logicalKey": logical_key,
        "contentHash": content_hash,
        "accountId": account,
        "partnerId": partner,
        "projectId": project,
        "taskId": task,
        "roundId": round_id,
        "engine": engine,
        "providerId": provider,
        "billingSource": billing,
        "model": model,
        "at": timestamp,
        "usage": aggregate_tokens,
        "reportedCost": reported,
        "estimatedCosts": estimated_costs,
        "costStatus": cost_status,
        "pricing": pricing,
        "models": models,
        "cost": primary_cost,
        "warnings": sorted(set(warnings)),
        "redactedFieldCount": redacted,
        "importedAt": _iso(now or _utcnow()),
    }
    result["day"] = result["at"][:10]
    return result


def _receipt_from_file_document(document: Any) -> list[Mapping[str, Any]]:
    if isinstance(document, list):
        return [item for item in document if isinstance(item, Mapping)]
    if isinstance(document, Mapping):
        for key in ("receipts", "items", "records"):
            value = document.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, Mapping)]
        return [document]
    raise LedgerError("RECEIPT_INVALID", "receipt file must contain an object, array or receipts list", category="config_invalid")


def load_receipts(path: str | os.PathLike[str]) -> list[Mapping[str, Any]]:
    source = Path(path).expanduser()
    try:
        info = source.stat()
    except OSError as exc:
        raise LedgerError("RECEIPT_FILE_UNREADABLE", "receipt file is unreadable", category="config_invalid") from None
    if not source.is_file() or info.st_size > MAX_RECEIPT_FILE_BYTES:
        raise LedgerError("RECEIPT_FILE_INVALID", "receipt file is not a bounded regular file", category="config_invalid")
    try:
        text = source.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise LedgerError("RECEIPT_FILE_UNREADABLE", "receipt file is not UTF-8 text", category="config_invalid") from None
    stripped = text.strip()
    if not stripped:
        raise LedgerError("RECEIPT_INVALID", "receipt file is empty", category="config_invalid")
    try:
        document = json.loads(stripped)
        records = _receipt_from_file_document(document)
    except json.JSONDecodeError:
        records = []
        for line in stripped.splitlines():
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                raise LedgerError("RECEIPT_INVALID", "receipt file is not valid JSON or JSONL", category="config_invalid") from None
            if not isinstance(value, Mapping):
                raise LedgerError("RECEIPT_INVALID", "JSONL receipt line is not an object", category="config_invalid")
            records.append(value)
    if not records:
        raise LedgerError("RECEIPT_INVALID", "receipt file contains no receipt objects", category="config_invalid")
    if len(records) > MAX_RECEIPTS_PER_IMPORT:
        raise LedgerError("RECEIPT_LIMIT", f"at most {MAX_RECEIPTS_PER_IMPORT} receipts can be imported at once", category="config_invalid")
    return records


def _open_ledger(path: str | os.PathLike[str], *, create: bool) -> sqlite3.Connection | None:
    target = Path(path).expanduser()
    if target.exists() and target.is_symlink():
        raise LedgerError("LEDGER_INVALID", "ledger must not be a symlink", category="config_invalid")
    if not target.exists():
        if not create:
            return None
        parent = target.parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.chmod(parent, 0o700)
        except OSError:
            pass
    try:
        connection = sqlite3.connect(str(target), timeout=30.0, isolation_level=None)
    except sqlite3.Error:
        raise LedgerError("LEDGER_INVALID", "ledger database is unreadable", category="config_invalid") from None
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA busy_timeout=30000")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=DELETE")
        connection.execute("PRAGMA synchronous=FULL")
        if create:
            _ensure_schema(connection)
            os.chmod(target, 0o600)
        else:
            _check_schema(connection)
    except sqlite3.Error:
        connection.close()
        raise LedgerError("LEDGER_INVALID", "ledger database schema is invalid", category="config_invalid") from None
    return connection


def _ensure_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS ledger_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS receipts (
            receipt_id TEXT PRIMARY KEY,
            dedupe_key TEXT NOT NULL UNIQUE,
            logical_key TEXT UNIQUE,
            account_id TEXT NOT NULL,
            partner_id TEXT,
            project_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            round_id TEXT,
            engine TEXT NOT NULL,
            provider_id TEXT,
            billing_source TEXT NOT NULL,
            model TEXT NOT NULL,
            received_at TEXT NOT NULL,
            day TEXT NOT NULL,
            input_tokens INTEGER,
            output_tokens INTEGER,
            cache_read_tokens INTEGER,
            cache_create_tokens INTEGER,
            total_tokens INTEGER,
            reported_total_tokens INTEGER,
            token_status TEXT NOT NULL,
            cost_amount REAL,
            cost_currency TEXT,
            cost_kind TEXT,
            cost_approximate INTEGER,
            reported_cost_amount REAL,
            reported_cost_currency TEXT,
            reported_cost_kind TEXT,
            reported_cost_approximate INTEGER,
            cost_status TEXT NOT NULL,
            estimate_json TEXT NOT NULL,
            pricing_json TEXT,
            models_json TEXT NOT NULL,
            warnings_json TEXT NOT NULL,
            redacted_field_count INTEGER NOT NULL,
            content_hash TEXT NOT NULL,
            imported_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS receipt_models (
            receipt_id TEXT NOT NULL REFERENCES receipts(receipt_id) ON DELETE CASCADE,
            position INTEGER NOT NULL,
            model TEXT NOT NULL,
            engine TEXT NOT NULL,
            provider_id TEXT,
            billing_source TEXT NOT NULL,
            input_tokens INTEGER,
            output_tokens INTEGER,
            cache_read_tokens INTEGER,
            cache_create_tokens INTEGER,
            total_tokens INTEGER,
            token_status TEXT NOT NULL,
            reported_amount REAL,
            reported_currency TEXT,
            reported_kind TEXT,
            estimate_json TEXT NOT NULL,
            pricing_json TEXT,
            warnings_json TEXT NOT NULL,
            PRIMARY KEY(receipt_id, position)
        );
        CREATE TABLE IF NOT EXISTS price_snapshots (
            pricing_key TEXT PRIMARY KEY,
            identity TEXT NOT NULL,
            model TEXT NOT NULL,
            currency TEXT,
            input_per_mtok REAL,
            output_per_mtok REAL,
            cache_read_per_mtok REAL,
            cache_write_per_mtok REAL,
            source TEXT NOT NULL,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS receipt_prices (
            receipt_id TEXT NOT NULL REFERENCES receipts(receipt_id) ON DELETE CASCADE,
            pricing_key TEXT NOT NULL REFERENCES price_snapshots(pricing_key),
            PRIMARY KEY(receipt_id, pricing_key)
        );
        CREATE INDEX IF NOT EXISTS receipts_account_idx ON receipts(account_id, project_id, task_id);
        CREATE INDEX IF NOT EXISTS receipts_model_idx ON receipts(model, engine);
        CREATE INDEX IF NOT EXISTS receipts_day_idx ON receipts(day);
        """
    )
    connection.execute(
        "INSERT OR IGNORE INTO ledger_meta(key, value) VALUES('schemaVersion', ?)",
        (str(LEDGER_SCHEMA_VERSION),),
    )


def _check_schema(connection: sqlite3.Connection) -> None:
    try:
        row = connection.execute("SELECT value FROM ledger_meta WHERE key='schemaVersion'").fetchone()
        if row is None or str(row[0]) != str(LEDGER_SCHEMA_VERSION):
            raise sqlite3.DatabaseError("unsupported ledger schema")
        connection.execute("SELECT receipt_id FROM receipts LIMIT 0")
    except sqlite3.DatabaseError:
        raise LedgerError("LEDGER_INVALID", "ledger database has an unsupported schema", category="config_invalid") from None


def _pricing_key(pricing: Mapping[str, Any], model: str) -> str:
    raw = {
        "model": model,
        "identity": pricing.get("identity"),
        "currency": pricing.get("currency"),
        "input": pricing.get("inputPerMtok"),
        "output": pricing.get("outputPerMtok"),
        "cacheRead": pricing.get("cacheReadPerMtok"),
        "cacheWrite": pricing.get("cacheWritePerMtok"),
        "source": pricing.get("source"),
    }
    return hashlib.sha256(_json(raw).encode()).hexdigest()[:32]


def _model_estimate(money: Sequence[Mapping[str, Any]] | None) -> str:
    return _json(list(money or []))


def _insert_receipt(connection: sqlite3.Connection, receipt: Mapping[str, Any]) -> None:
    usage = receipt["usage"]
    cost = receipt.get("reportedCost") or {}
    connection.execute(
        """INSERT INTO receipts(
            receipt_id, dedupe_key, logical_key, account_id, partner_id, project_id,
            task_id, round_id, engine, provider_id, billing_source, model, received_at,
            day, input_tokens, output_tokens, cache_read_tokens, cache_create_tokens,
            total_tokens, reported_total_tokens, token_status, cost_amount, cost_currency,
            cost_kind, cost_approximate, reported_cost_amount, reported_cost_currency,
            reported_cost_kind, reported_cost_approximate, cost_status, estimate_json, pricing_json,
            models_json, warnings_json, redacted_field_count, content_hash, imported_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            receipt["receiptId"], receipt["dedupeKey"], receipt["logicalKey"],
            receipt["accountId"], receipt.get("partnerId"), receipt["projectId"],
            receipt["taskId"], receipt.get("roundId"), receipt["engine"],
            receipt.get("providerId"), receipt["billingSource"], receipt["model"],
            receipt["at"], receipt["day"],
            usage.get("inputTokens"), usage.get("outputTokens"),
            usage.get("cacheReadTokens"), usage.get("cacheCreateTokens"),
            usage.get("totalTokens"), usage.get("reportedTotalTokens"), usage.get("status"),
            (receipt.get("cost") or {}).get("amount"), (receipt.get("cost") or {}).get("currency"),
            (receipt.get("cost") or {}).get("kind"),
            1 if (receipt.get("cost") or {}).get("approximate") else 0,
            cost.get("amount"), cost.get("currency"), cost.get("kind"),
            1 if cost.get("approximate") else 0, receipt["costStatus"],
            _model_estimate(receipt.get("estimatedCosts")), _json(receipt.get("pricing")) if receipt.get("pricing") else None,
            _json(receipt.get("models")), _json(receipt.get("warnings")),
            int(receipt.get("redactedFieldCount", 0)), receipt["contentHash"], receipt["importedAt"],
        ),
    )
    for position, model_row in enumerate(receipt.get("models") or []):
        model_usage = model_row.get("usage") or {}
        model_cost = model_row.get("reportedCost") or {}
        connection.execute(
            """INSERT INTO receipt_models(
                receipt_id, position, model, engine, provider_id, billing_source,
                input_tokens, output_tokens, cache_read_tokens, cache_create_tokens,
                total_tokens, token_status, reported_amount, reported_currency,
                reported_kind, estimate_json, pricing_json, warnings_json
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                receipt["receiptId"], position, model_row["model"], model_row["engine"],
                model_row.get("providerId"), model_row["billingSource"],
                model_usage.get("inputTokens"), model_usage.get("outputTokens"),
                model_usage.get("cacheReadTokens"), model_usage.get("cacheCreateTokens"),
                model_usage.get("totalTokens"), model_usage.get("status"),
                model_cost.get("amount"), model_cost.get("currency"), model_cost.get("kind"),
                _model_estimate(model_row.get("estimatedCosts")),
                _json(model_row.get("pricing")) if model_row.get("pricing") else None,
                _json(model_row.get("warnings")),
            ),
        )
        pricing = model_row.get("pricing")
        if pricing:
            key = _pricing_key(pricing, model_row["model"])
            connection.execute(
                """INSERT INTO price_snapshots(
                    pricing_key, identity, model, currency, input_per_mtok, output_per_mtok,
                    cache_read_per_mtok, cache_write_per_mtok, source, first_seen, last_seen
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(pricing_key) DO UPDATE SET last_seen=excluded.last_seen""",
                (
                    key, pricing.get("identity"), model_row["model"], pricing.get("currency"),
                    pricing.get("inputPerMtok"), pricing.get("outputPerMtok"),
                    pricing.get("cacheReadPerMtok"), pricing.get("cacheWritePerMtok"),
                    pricing.get("source", "user-override"), receipt["importedAt"], receipt["importedAt"],
                ),
            )
            connection.execute(
                "INSERT OR IGNORE INTO receipt_prices(receipt_id, pricing_key) VALUES(?,?)",
                (receipt["receiptId"], key),
            )


def _receipt_summary_row(row: Mapping[str, Any]) -> dict[str, Any]:
    row = dict(row)
    cost = None
    if row.get("cost_amount") is not None:
        cost = {
            "amount": row["cost_amount"], "currency": row["cost_currency"],
            "kind": row["cost_kind"], "approximate": bool(row["cost_approximate"]),
        }
    return {
        "receiptId": row["receipt_id"],
        "accountId": row["account_id"],
        "partnerId": row["partner_id"],
        "projectId": row["project_id"],
        "taskId": row["task_id"],
        "roundId": row["round_id"],
        "engine": row["engine"],
        "providerId": row["provider_id"],
        "billingSource": row["billing_source"],
        "model": row["model"],
        "at": row["received_at"],
        "day": row["day"],
        "usage": {
            "inputTokens": row["input_tokens"],
            "outputTokens": row["output_tokens"],
            "cacheReadTokens": row["cache_read_tokens"],
            "cacheCreateTokens": row["cache_create_tokens"],
            "totalTokens": row["total_tokens"],
            "reportedTotalTokens": row["reported_total_tokens"],
            "status": row["token_status"],
        },
        "inputTokens": row["input_tokens"],
        "outputTokens": row["output_tokens"],
        "cacheReadTokens": row["cache_read_tokens"],
        "cacheCreateTokens": row["cache_create_tokens"],
        "totalTokens": row["total_tokens"],
        "currency": (cost or {}).get("currency") if cost else None,
        "cost": cost,
        "reportedCost": (
            {"amount": row["reported_cost_amount"], "currency": row["reported_cost_currency"],
             "kind": row["reported_cost_kind"], "approximate": bool(row["reported_cost_approximate"])}
            if row["reported_cost_amount"] is not None else None
        ),
        "costStatus": row["cost_status"],
        "turnCost": cost,
        "turnCostIsEstimate": bool(cost and cost.get("kind") == "value-estimate"),
        "turnUsageDetails": {
            "inputTokens": row["input_tokens"],
            "outputTokens": row["output_tokens"],
            "cacheReadTokens": row["cache_read_tokens"],
            "cacheCreateTokens": row["cache_create_tokens"],
            "totalTokens": row["total_tokens"],
            "model": row["model"],
            "perModelTokens": [],
        },
        "estimatedCosts": json.loads(row["estimate_json"] or "[]"),
        "pricing": json.loads(row["pricing_json"]) if row["pricing_json"] else None,
        "warnings": json.loads(row["warnings_json"] or "[]"),
        "redactedFieldCount": row["redacted_field_count"],
        "contentHash": row["content_hash"],
    }


def _receipt_detail(connection: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    detail = _receipt_summary_row(row)
    models = []
    for item in connection.execute(
        "SELECT * FROM receipt_models WHERE receipt_id=? ORDER BY position", (row["receipt_id"],)
    ):
        models.append({
            "model": item["model"],
            "engine": item["engine"],
            "providerId": item["provider_id"],
            "billingSource": item["billing_source"],
            "usage": {
                "inputTokens": item["input_tokens"],
                "outputTokens": item["output_tokens"],
                "cacheReadTokens": item["cache_read_tokens"],
                "cacheCreateTokens": item["cache_create_tokens"],
                "totalTokens": item["total_tokens"],
                "status": item["token_status"],
            },
            "reportedCost": (
                {"amount": item["reported_amount"], "currency": item["reported_currency"], "kind": item["reported_kind"], "approximate": item["reported_kind"] == "value-estimate"}
                if item["reported_amount"] is not None else None
            ),
            "estimatedCosts": json.loads(item["estimate_json"] or "[]"),
            "pricing": json.loads(item["pricing_json"]) if item["pricing_json"] else None,
            "warnings": json.loads(item["warnings_json"] or "[]"),
        })
    detail["models"] = models
    detail["turnUsageDetails"]["perModelTokens"] = [
        {"model": item["model"], **item["usage"]} for item in models
    ]
    detail["turnUsageDetails"]["perModelCost"] = [
        {"model": item["model"], "money": item["reportedCost"]}
        for item in models if item.get("reportedCost")
    ]
    detail["schemaVersion"] = LEDGER_SCHEMA_VERSION
    detail["contentHash"] = row["content_hash"]
    return detail


def _load_checked(connection: sqlite3.Connection) -> None:
    _check_schema(connection)


def import_receipts(
    ledger_path: str | os.PathLike[str],
    receipts: Sequence[Mapping[str, Any]],
    *,
    price_path: str | os.PathLike[str] | None = None,
    fallback: Mapping[str, Any] | None = None,
    dry_run: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    if not receipts:
        raise LedgerError("RECEIPT_INVALID", "no receipts were supplied", category="config_invalid")
    if len(receipts) > MAX_RECEIPTS_PER_IMPORT:
        raise LedgerError("RECEIPT_LIMIT", f"at most {MAX_RECEIPTS_PER_IMPORT} receipts can be imported at once", category="config_invalid")
    warnings: list[str] = []
    price_map = _price_map(price_path, warnings)
    normalized = [
        normalize_receipt(item, fallback=fallback, price_map=price_map, now=now)
        for item in receipts
    ]
    result = {
        "schemaVersion": LEDGER_SCHEMA_VERSION,
        "interfaceVersion": LEDGER_INTERFACE_VERSION,
        "ok": True,
        "dryRun": bool(dry_run),
        "received": len(normalized),
        "imported": 0,
        "duplicates": 0,
        "conflicts": 0,
        "receiptIds": [item["receiptId"] for item in normalized],
        "warnings": sorted(set(warnings)),
        "priceSnapshots": sum(1 for item in normalized for row in item.get("models", []) if row.get("pricing")),
    }
    if dry_run:
        return result
    connection = _open_ledger(ledger_path, create=True)
    assert connection is not None
    try:
        connection.execute("BEGIN IMMEDIATE")
        for receipt in normalized:
            existing = connection.execute(
                "SELECT content_hash FROM receipts WHERE dedupe_key=?", (receipt["dedupeKey"],)
            ).fetchone()
            if existing is not None:
                if existing["content_hash"] == receipt["contentHash"]:
                    result["duplicates"] += 1
                    continue
                raise LedgerError("RECEIPT_CONFLICT", "receipt id was reused with different content", category="config_invalid")
            if receipt.get("logicalKey"):
                logical = connection.execute(
                    "SELECT content_hash FROM receipts WHERE logical_key=?", (receipt["logicalKey"],)
                ).fetchone()
                if logical is not None:
                    if logical["content_hash"] == receipt["contentHash"]:
                        result["duplicates"] += 1
                        continue
                    raise LedgerError("RECEIPT_CONFLICT", "a different receipt for this task round already exists", category="config_invalid")
            _insert_receipt(connection, receipt)
            result["imported"] += 1
        connection.execute("COMMIT")
    except Exception:
        connection.execute("ROLLBACK")
        raise
    finally:
        connection.close()
    return result


def _filters(args: Mapping[str, Any]) -> dict[str, str | None]:
    return {
        "account": args.get("account"),
        "partner": args.get("partner"),
        "project": args.get("project"),
        "task": args.get("task"),
        "model": args.get("model"),
        "engine": args.get("engine"),
        "currency": args.get("currency"),
        "day": args.get("day"),
    }


def _where(filters: Mapping[str, Any]) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    values: list[Any] = []
    for key, column in (
        ("account", "account_id"), ("partner", "partner_id"), ("project", "project_id"),
        ("task", "task_id"), ("model", "model"), ("engine", "engine"), ("day", "day"),
    ):
        value = filters.get(key)
        if value is not None:
            clauses.append(f"{column}=?")
            values.append(value)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", values


def _matches_currency(receipt: Mapping[str, Any], currency: str | None) -> bool:
    if currency is None:
        return True
    if (receipt.get("cost") or {}).get("currency") == currency:
        return True
    if any(item.get("currency") == currency for item in receipt.get("estimatedCosts") or []):
        return True
    if (receipt.get("pricing") or {}).get("currency") == currency:
        return True
    if any((row.get("pricing") or {}).get("currency") == currency for row in receipt.get("models") or []):
        return True
    return False


def list_receipts(
    ledger_path: str | os.PathLike[str],
    *,
    filters: Mapping[str, Any] | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    filters = filters or {}
    limit = max(1, min(int(limit), MAX_LIST_RECEIPTS))
    connection = _open_ledger(ledger_path, create=False)
    if connection is None:
        return {"schemaVersion": LEDGER_SCHEMA_VERSION, "interfaceVersion": LEDGER_INTERFACE_VERSION,
                "ok": True, "count": 0, "receipts": [], "filters": filters, "ledgerExists": False}
    try:
        _load_checked(connection)
        where, values = _where(filters)
        rows = connection.execute(
            f"SELECT * FROM receipts{where} ORDER BY received_at DESC, receipt_id LIMIT ?",
            (*values, MAX_LIST_RECEIPTS),
        ).fetchall()
        receipts = [_receipt_detail(connection, row) for row in rows]
        if filters.get("currency"):
            receipts = [item for item in receipts if _matches_currency(item, filters["currency"])]
        receipts = receipts[:limit]
        return {
            "schemaVersion": LEDGER_SCHEMA_VERSION,
            "interfaceVersion": LEDGER_INTERFACE_VERSION,
            "ok": True,
            "count": len(receipts),
            "receipts": receipts,
            "filters": filters,
            "ledgerExists": True,
        }
    finally:
        connection.close()


def _empty_group(key: str) -> dict[str, Any]:
    return {
        key: None,
        "receiptCount": 0,
        "tokenStatus": {"exact": 0, "partial": 0, "missing": 0},
        "tokens": {"inputTokens": None, "outputTokens": None, "cacheReadTokens": None, "cacheCreateTokens": None, "totalTokens": None, "completeReceipts": 0},
        "costState": {},
        "costs": [],
        "unknownCostReceipts": 0,
    }


def _add_to_group(group: dict[str, Any], receipt: Mapping[str, Any]) -> None:
    group["receiptCount"] += 1
    status = (receipt.get("usage") or {}).get("status")
    if status in group["tokenStatus"]:
        group["tokenStatus"][status] += 1
    usage = receipt.get("usage") or {}
    for field in TOKEN_FIELDS:
        value = usage.get(field)
        if value is not None:
            group["tokens"][field] = value if group["tokens"][field] is None else group["tokens"][field] + value
    if usage.get("totalTokens") is not None:
        group["tokens"]["totalTokens"] = (
            usage["totalTokens"] if group["tokens"]["totalTokens"] is None
            else group["tokens"]["totalTokens"] + usage["totalTokens"]
        )
        group["tokens"]["completeReceipts"] += 1
    state = receipt.get("costStatus")
    group["costState"][state] = group["costState"].get(state, 0) + 1
    if receipt.get("cost") and receipt["cost"].get("currency"):
        amounts = [receipt["cost"]]
    elif receipt.get("estimatedCosts"):
        # A receipt with several estimate currencies has no single primary cost;
        # preserve each original currency bucket separately.
        amounts = [item for item in receipt["estimatedCosts"] if item.get("currency")]
    else:
        amounts = []
    if amounts:
        for amount in amounts:
            key = _money_key(amount)
            for item in group["costs"]:
                if _money_key(item) == key:
                    item["amount"] = round(item["amount"] + amount["amount"], 12)
                    item["approximate"] = item["approximate"] or bool(amount.get("approximate"))
                    item["receiptCount"] += 1
                    break
            else:
                group["costs"].append({
                    "currency": key[0], "kind": key[1], "amount": amount["amount"],
                    "approximate": bool(amount.get("approximate")), "receiptCount": 1,
                })
    else:
        group["unknownCostReceipts"] += 1


def summary(
    ledger_path: str | os.PathLike[str],
    *,
    filters: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    filters = filters or {}
    listed = list_receipts(ledger_path, filters=filters, limit=MAX_LIST_RECEIPTS)
    receipts = listed["receipts"]
    total = _empty_group("all")
    for receipt in receipts:
        _add_to_group(total, receipt)
    dimensions: dict[str, dict[str, dict[str, Any]]] = {
        key: {} for key in ("account", "partner", "project", "task", "model", "engine")
    }
    field_by_dimension = {
        "account": "accountId", "partner": "partnerId", "project": "projectId",
        "task": "taskId", "model": "model", "engine": "engine",
    }
    for receipt in receipts:
        for dimension, field in field_by_dimension.items():
            value = receipt.get(field)
            if value is None:
                continue
            group = dimensions[dimension].setdefault(value, _empty_group("value"))
            group["value"] = value
            _add_to_group(group, receipt)
    def sorted_groups(groups: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
        return [dict(item) for _, item in sorted(groups.items())]
    return {
        "schemaVersion": LEDGER_SCHEMA_VERSION,
        "interfaceVersion": LEDGER_INTERFACE_VERSION,
        "ok": True,
        "filters": filters,
        "ledgerExists": listed["ledgerExists"],
        "receiptCount": len(receipts),
        "totals": total,
        "costsByCurrency": total["costs"],
        "usage": total["tokens"],
        "byAccount": sorted_groups(dimensions["account"]),
        "byPartner": sorted_groups(dimensions["partner"]),
        "byProject": sorted_groups(dimensions["project"]),
        "byTask": sorted_groups(dimensions["task"]),
        "byModel": sorted_groups(dimensions["model"]),
        "byEngine": sorted_groups(dimensions["engine"]),
        "notes": [
            "Tokens are summed only from receipts that reported that component; missing fields are never zero.",
            "Costs are grouped by original currency and kind; different currencies are never added together.",
        ],
    }


def show_receipt(ledger_path: str | os.PathLike[str], receipt_id: str) -> dict[str, Any]:
    receipt_id = _safe_id(receipt_id, "receipt id", required=True)
    assert receipt_id is not None
    connection = _open_ledger(ledger_path, create=False)
    if connection is None:
        raise LedgerError("RECEIPT_NOT_FOUND", "ledger or receipt does not exist", category="config_invalid")
    try:
        _load_checked(connection)
        row = connection.execute("SELECT * FROM receipts WHERE receipt_id=?", (receipt_id,)).fetchone()
        if row is None:
            raise LedgerError("RECEIPT_NOT_FOUND", "receipt does not exist", category="config_invalid")
        detail = _receipt_detail(connection, row)
        detail.update({"ok": True, "schemaVersion": LEDGER_SCHEMA_VERSION, "interfaceVersion": LEDGER_INTERFACE_VERSION})
        return detail
    finally:
        connection.close()


def price_history(ledger_path: str | os.PathLike[str]) -> dict[str, Any]:
    connection = _open_ledger(ledger_path, create=False)
    if connection is None:
        return {"schemaVersion": LEDGER_SCHEMA_VERSION, "interfaceVersion": LEDGER_INTERFACE_VERSION,
                "ok": True, "prices": [], "ledgerExists": False}
    try:
        _load_checked(connection)
        rows = connection.execute(
            """SELECT p.*, COUNT(rp.receipt_id) AS receipt_count
               FROM price_snapshots p LEFT JOIN receipt_prices rp ON rp.pricing_key=p.pricing_key
               GROUP BY p.pricing_key ORDER BY p.identity, p.first_seen"""
        ).fetchall()
        prices = [{
            "identity": row["identity"],
            "model": row["model"],
            "currency": row["currency"],
            "inputPerMtok": row["input_per_mtok"],
            "outputPerMtok": row["output_per_mtok"],
            "cacheReadPerMtok": row["cache_read_per_mtok"],
            "cacheWritePerMtok": row["cache_write_per_mtok"],
            "source": row["source"],
            "firstSeen": row["first_seen"],
            "lastSeen": row["last_seen"],
            "receiptCount": row["receipt_count"],
        } for row in rows]
        return {
            "schemaVersion": LEDGER_SCHEMA_VERSION, "interfaceVersion": LEDGER_INTERFACE_VERSION,
            "ok": True, "prices": prices, "ledgerExists": True,
        }
    finally:
        connection.close()
