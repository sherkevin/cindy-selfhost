"""Explicit auxiliary-model fallback selection (M08 closure).

The desktop auxiliary chain is a user-ordered list of explicitly configured
models.  It may skip a missing/disabled/unhealthy candidate and try the next
one, but it must never fall back to an implicit default paid model.  This
module implements that ordering decision against the already projected
``model_metadata`` catalog rows; actual one-shot invocation remains the
caller's responsibility and no credential is read here.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence


class AuxiliaryError(Exception):
    def __init__(self, code: str, message: str, *, detail: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.detail = detail

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": str(self), "category": "auxiliary_invalid", "detail": self.detail, "retryable": False}


def _candidate(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    provider = value.get("providerId")
    model = value.get("model")
    if not isinstance(provider, str) or not provider or not isinstance(model, str) or not model:
        return None
    effort = value.get("effort")
    if effort is not None and effort not in {"low", "medium", "high"}:
        effort = None
    return {"providerId": provider, "model": model, "effort": effort}


def resolve_auxiliary_chain(
    chain: Sequence[Mapping[str, Any]],
    catalog: Sequence[Mapping[str, Any]],
    *,
    requested_effort: str | None = None,
) -> dict[str, Any]:
    """Return the first usable explicitly configured auxiliary model.

    Candidates are considered only in the supplied chain order.  A missing
    catalog row, disabled/blocked model or unavailable health is skipped with
    an explainable reason; all failures return no route, never a default.
    """
    rows = {str(row.get("identity")): row for row in catalog if isinstance(row, Mapping)}
    attempts: list[dict[str, Any]] = []
    for index, raw in enumerate(chain):
        candidate = _candidate(raw)
        if candidate is None:
            attempts.append({"index": index, "state": "invalid"})
            continue
        identity = f"{candidate['providerId']}:{candidate['model']}"
        row = rows.get(identity)
        if row is None:
            attempts.append({"index": index, "identity": identity, "state": "missing"})
            continue
        health = row.get("health") if isinstance(row.get("health"), Mapping) else {}
        if row.get("disabled") or row.get("blockedReason") or row.get("selectable") is False:
            attempts.append({"index": index, "identity": identity, "state": "disabled"})
            continue
        if health.get("state") == "unavailable":
            attempts.append({"index": index, "identity": identity, "state": "unavailable"})
            continue
        effort = requested_effort or candidate.get("effort")
        return {
            "schemaVersion": 1,
            "ok": True,
            "providerId": candidate["providerId"],
            "model": candidate["model"],
            "effort": effort,
            "identity": identity,
            "source": "auxiliary-chain",
            "attempts": attempts,
        }
    raise AuxiliaryError(
        "AUXILIARY_CHAIN_UNAVAILABLE",
        "no usable auxiliary model; refusing an implicit default model",
        detail="attempts=" + ",".join(item["state"] for item in attempts),
    )
