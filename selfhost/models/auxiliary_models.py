"""Explicit auxiliary-model fallback selection and one-shot execution (M08).

The auxiliary chain is a user-ordered list of explicitly configured models.  A
candidate may be skipped when its catalog row is missing/disabled/unhealthy;
an actual one-shot failure advances to the next explicit candidate.  It must
never fall back to an implicit default paid model.  This module does not read
credentials and does not construct a provider route by itself: the caller
supplies a profile and an executor, while the returned plan only contains
public provider/model metadata.

Efforts are adapted to the catalog row's declared capabilities.  A normal
request uses the closest supported effort at or below the requested level; a
fallback (plugin one-shot) uses ``low`` then ``medium`` when available and
never invents ``minimal``.
"""
from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max", "ultra")
EFFORT_ORDER = {value: index for index, value in enumerate(EFFORTS)}
_ALLOWED_CANDIDATE_FIELDS = frozenset({"providerId", "model", "effort"})
_MAX_CHAIN_ITEMS = 128


class AuxiliaryError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        detail: str | None = None,
        category: str = "auxiliary_invalid",
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.detail = detail
        self.category = category
        self.retryable = retryable

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": str(self),
            "category": self.category,
            "detail": self.detail,
            "retryable": self.retryable,
        }


def _valid_effort(value: Any, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in EFFORT_ORDER:
        raise AuxiliaryError(
            "AUXILIARY_EFFORT_INVALID",
            f"{label} must be one of: {', '.join(EFFORTS)}",
        )
    return value


def _valid_identity(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 256:
        raise AuxiliaryError("AUXILIARY_CHAIN_INVALID", f"{label} must be a non-empty string")
    return value


def _validate_chain(chain: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    if isinstance(chain, (str, bytes, bytearray)) or isinstance(chain, Mapping) or not isinstance(
        chain, Sequence
    ):
        raise AuxiliaryError("AUXILIARY_CHAIN_INVALID", "auxiliary chain must be an array")
    if len(chain) > _MAX_CHAIN_ITEMS:
        raise AuxiliaryError("AUXILIARY_CHAIN_INVALID", "auxiliary chain has too many entries")
    result: list[dict[str, Any]] = []
    for index, raw in enumerate(chain):
        if not isinstance(raw, Mapping):
            raise AuxiliaryError(
                "AUXILIARY_CHAIN_INVALID", f"candidate {index} must be an object"
            )
        unknown = set(raw) - _ALLOWED_CANDIDATE_FIELDS
        if unknown:
            raise AuxiliaryError(
                "AUXILIARY_CHAIN_INVALID", f"candidate {index} has an unknown field"
            )
        result.append(
            {
                "providerId": _valid_identity(raw.get("providerId"), f"candidate {index} providerId"),
                "model": _valid_identity(raw.get("model"), f"candidate {index} model"),
                "effort": _valid_effort(raw.get("effort"), f"candidate {index} effort"),
            }
        )
    return result


def _validate_catalog(catalog: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    if isinstance(catalog, (str, bytes, bytearray)) or isinstance(catalog, Mapping) or not isinstance(
        catalog, Sequence
    ):
        raise AuxiliaryError("AUXILIARY_CATALOG_INVALID", "catalog must be an array")
    rows: list[Mapping[str, Any]] = []
    for index, row in enumerate(catalog):
        if not isinstance(row, Mapping):
            raise AuxiliaryError("AUXILIARY_CATALOG_INVALID", f"catalog row {index} must be an object")
        provider = row.get("providerId")
        model = row.get("modelId", row.get("model"))
        if not isinstance(provider, str) or not provider or not isinstance(model, str) or not model:
            raise AuxiliaryError("AUXILIARY_CATALOG_INVALID", f"catalog row {index} has no identity")
        rows.append(row)
    return rows


def _row_index(catalog: Sequence[Mapping[str, Any]]) -> dict[tuple[str, str], Mapping[str, Any]]:
    rows: dict[tuple[str, str], Mapping[str, Any]] = {}
    for row in _validate_catalog(catalog):
        key = (str(row["providerId"]), str(row.get("modelId", row.get("model"))))
        if key in rows:
            raise AuxiliaryError("AUXILIARY_CATALOG_INVALID", "catalog contains a duplicate identity")
        rows[key] = row
    return rows


def _supported_efforts(row: Mapping[str, Any]) -> tuple[str, ...] | None:
    raw = row.get("efforts")
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)):
        raise AuxiliaryError("AUXILIARY_CATALOG_INVALID", "catalog efforts must be an array")
    values: list[str] = []
    for item in raw:
        if not isinstance(item, str) or item not in EFFORT_ORDER:
            raise AuxiliaryError("AUXILIARY_CATALOG_INVALID", "catalog contains an invalid effort")
        if item not in values:
            values.append(item)
    return tuple(values)


def _adapt_effort(
    row: Mapping[str, Any],
    desired: str | None,
    *,
    lightest: bool,
) -> str | None:
    supported = _supported_efforts(row)
    if supported is None or not supported:
        # No declared executable effort: omit the flag instead of inventing one.
        return None
    supported_set = set(supported)
    if lightest:
        for preferred in ("low", "medium"):
            if preferred in supported_set:
                return preferred
        if desired is not None and desired != "minimal" and desired in supported_set:
            return desired
        default = row.get("defaultEffort")
        if isinstance(default, str) and default != "minimal" and default in supported_set:
            return default
        return None
    if desired is not None:
        if desired in supported_set:
            return desired
        wanted = EFFORT_ORDER[desired]
        lower = [item for item in supported if EFFORT_ORDER[item] <= wanted]
        if lower:
            return max(lower, key=lambda item: EFFORT_ORDER[item])
        return min(supported, key=lambda item: EFFORT_ORDER[item])
    default = row.get("defaultEffort")
    if isinstance(default, str) and default in supported_set:
        return default
    return min(supported, key=lambda item: EFFORT_ORDER[item])


def _positive_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _route(
    candidate: Mapping[str, Any],
    row: Mapping[str, Any],
    *,
    requested_effort: str | None,
    lightest: bool,
) -> dict[str, Any]:
    identity = f"{candidate['providerId']}:{candidate['model']}"
    desired = requested_effort if requested_effort is not None else candidate.get("effort")
    supported = _supported_efforts(row)
    adaptation: dict[str, Any] = {
        "requested": desired,
        "selected": None,
        "reason": "no-declared-efforts",
    }
    effort = _adapt_effort(row, desired, lightest=lightest)
    adaptation["selected"] = effort
    if effort is not None:
        adaptation["reason"] = "supported" if desired in (supported or ()) else "adapted"
    if lightest:
        adaptation["mode"] = "fallback-lightest"
        adaptation["reason"] = "fallback-lightest"
    health = row.get("health") if isinstance(row.get("health"), Mapping) else {}
    return {
        "schemaVersion": 1,
        "ok": True,
        "providerId": candidate["providerId"],
        "model": candidate["model"],
        "modelName": row.get("displayName") if isinstance(row.get("displayName"), str) else row.get("name") if isinstance(row.get("name"), str) else None,
        "effort": effort,
        "identity": identity,
        "source": "auxiliary-chain",
        "efforts": list(supported) if supported is not None else None,
        "defaultEffort": row.get("defaultEffort"),
        "contextWindow": _positive_int(row.get("contextWindow")),
        "maxOutputTokens": _positive_int(row.get("maxOutputTokens")),
        "health": {
            "state": health.get("state") if isinstance(health.get("state"), str) else "unknown",
            "category": health.get("category") if isinstance(health.get("category"), str) else "unobserved",
            "description": health.get("description") if isinstance(health.get("description"), str) else None,
        },
        "effortAdaptation": adaptation,
    }


def _skip_state(row: Mapping[str, Any] | None) -> str | None:
    if row is None:
        return "missing"
    if row.get("disabled") or row.get("blockedReason") or row.get("selectable") is False:
        return "disabled"
    if row.get("status") == "retired":
        return "retired"
    health = row.get("health") if isinstance(row.get("health"), Mapping) else {}
    if health.get("state") == "unavailable":
        return "unavailable"
    return None


def resolve_auxiliary_chain(
    chain: Sequence[Mapping[str, Any]],
    catalog: Sequence[Mapping[str, Any]],
    *,
    requested_effort: str | None = None,
) -> dict[str, Any]:
    """Return the first usable explicitly configured auxiliary model.

    Candidates are considered only in the supplied chain order.  A missing
    catalog row, disabled/retired model or unavailable health is skipped with
    an explainable reason; all failures return no route, never a default.
    """
    candidates = _validate_chain(chain)
    requested = _valid_effort(requested_effort, "requested effort")
    rows = _row_index(catalog)
    attempts: list[dict[str, Any]] = []
    for index, candidate in enumerate(candidates):
        key = (candidate["providerId"], candidate["model"])
        row = rows.get(key)
        skipped = _skip_state(row)
        if skipped is not None:
            attempts.append(
                {"index": index, "identity": f"{key[0]}:{key[1]}", "state": skipped}
            )
            continue
        route = _route(
            candidate,
            row,  # type: ignore[arg-type]
            requested_effort=requested,
            lightest=False,
        )
        route["attempts"] = attempts
        return route
    raise AuxiliaryError(
        "AUXILIARY_CHAIN_UNAVAILABLE",
        "no usable auxiliary model; refusing an implicit default model",
        detail="attempts=" + ",".join(item["state"] for item in attempts) if attempts else "empty-chain",
        category="auxiliary_unavailable",
    )


def execute_auxiliary_chain(
    chain: Sequence[Mapping[str, Any]],
    catalog: Sequence[Mapping[str, Any]],
    execute: Callable[[dict[str, Any]], Any],
    *,
    requested_effort: str | None = None,
) -> dict[str, Any]:
    """Run one explicit one-shot candidate, advancing on actual failure.

    ``execute`` receives the credential-free route plan and must perform the
    real request.  Exceptions are reduced to a stable code; messages and
    provider text are not copied into the result.  If every explicit candidate
    fails, no default model is used.
    """
    if not callable(execute):
        raise AuxiliaryError("AUXILIARY_EXECUTOR_INVALID", "executor must be callable")
    candidates = _validate_chain(chain)
    requested = _valid_effort(requested_effort, "requested effort")
    rows = _row_index(catalog)
    attempts: list[dict[str, Any]] = []
    execution_count = 0
    for index, candidate in enumerate(candidates):
        key = (candidate["providerId"], candidate["model"])
        row = rows.get(key)
        skipped = _skip_state(row)
        if skipped is not None:
            attempts.append(
                {"index": index, "identity": f"{key[0]}:{key[1]}", "state": skipped}
            )
            continue
        route = _route(
            candidate,
            row,  # type: ignore[arg-type]
            requested_effort=requested,
            lightest=execution_count > 0,
        )
        try:
            result = execute(route)
        except Exception as exc:  # executor/provider failure is a fallback signal
            code = getattr(exc, "code", type(exc).__name__)
            attempts.append(
                {
                    "index": index,
                    "identity": route["identity"],
                    "state": "failed",
                    "errorCode": str(code)[:64],
                }
            )
            execution_count += 1
            continue
        execution_count += 1
        attempts.append(
            {"index": index, "identity": route["identity"], "state": "used"}
        )
        route["attempts"] = attempts
        route["execution"] = result
        return route
    raise AuxiliaryError(
        "AUXILIARY_CHAIN_EXECUTION_FAILED",
        "every explicit auxiliary candidate failed; refusing an implicit default model",
        detail="attempts="
        + ",".join(f"{item['identity']}:{item['state']}" for item in attempts)
        if attempts
        else "empty-chain",
        category="auxiliary_unavailable",
    )
