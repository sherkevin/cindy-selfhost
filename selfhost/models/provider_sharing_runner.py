"""Minimal owner-local runner adapter for shared provider execution tickets.

The adapter verifies an authenticated execution ticket, then invokes the
owner-local native model profile and records the resulting usage receipt.  The
ticket contains only share/member/model facts; the provider credential remains
in the owner-local profile/environment and is never passed to or returned by
this adapter.
"""
from __future__ import annotations

import os
import pathlib
import re
import uuid
from typing import Any, Mapping

try:  # package import and direct script import
    from .model_config import ConfigError
    from .native_claude import EngineError
    from .provider_sharing import ShareError, authorize_execution, record
    from .service import ModelService
except ImportError:  # pragma: no cover - direct script execution
    from model_config import ConfigError  # type: ignore[no-redef]
    from native_claude import EngineError  # type: ignore[no-redef]
    from provider_sharing import ShareError, authorize_execution, record  # type: ignore[no-redef]
    from service import ModelService  # type: ignore[no-redef]

MAX_PROMPT_CHARS = 16_000
FINAL_TEXT_LIMIT = 4_000


class RunnerError(Exception):
    def __init__(self, code: str, message: str, *, detail: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.detail = detail

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": str(self), "category": "runner_error", "detail": self.detail, "retryable": False}


def _read_prompt(path: str | os.PathLike[str]) -> str:
    target = pathlib.Path(path).expanduser()
    try:
        text = target.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise RunnerError("PROMPT_UNREADABLE", "prompt file is unreadable") from None
    if not text.strip() or len(text) > MAX_PROMPT_CHARS:
        raise RunnerError("PROMPT_INVALID", "prompt must be nonempty and bounded")
    return text


def run_shared_task(
    *,
    config_path: str | os.PathLike[str],
    state_path: str | os.PathLike[str],
    auth_key_path: str | os.PathLike[str],
    execution_ticket: str,
    profile_dir: str | os.PathLike[str],
    profile_id: str,
    state_dir: str | os.PathLike[str],
    prompt_file: str | os.PathLike[str],
    workspace: str | os.PathLike[str] | None = None,
    receipt_id: str | None = None,
    timeout: float | None = None,
    max_budget_usd: float | None = None,
    now: Any = None,
) -> dict[str, Any]:
    admission = authorize_execution(config_path, state_path, auth_key_path, execution_ticket, now=now)
    # Refuse to run a profile whose pinned model differs from the ticket.  The
    # profile's credential reference is resolved only inside this owner process.
    service = ModelService(profile_dir, timeout=timeout, budget=max_budget_usd)
    try:
        selection = service.resolve(profile_id, model=admission["model"])
    except (ConfigError, EngineError) as exc:
        raise RunnerError(getattr(exc, "code", "PROFILE_INVALID"), "owner-local profile is not usable") from None
    selected_model = (selection.get("selection") or {}).get("model")
    if selected_model != admission["model"]:
        raise RunnerError("MODEL_MISMATCH", "owner-local profile does not match the execution ticket")
    prompt = _read_prompt(prompt_file)
    rid = receipt_id or ("shared-run-" + uuid.uuid4().hex)
    try:
        payload = service.start(
            profile_id, prompt, state_dir=state_dir, workspace=workspace,
            model=admission["model"], timeout=timeout, budget=max_budget_usd,
        )
    except (ConfigError, EngineError) as exc:
        # A failed execution is still an auditable receipt, but it never
        # consumes the member budget.
        try:
            failed = record(
                config_path, state_path, share_id=admission["shareId"],
                member_id=admission["memberId"], receipt={
                    "receiptId": rid, "status": "failed", "model": admission["model"],
                    "accountId": admission["memberId"], "providerId": admission["providerId"],
                }, execution_ticket=execution_ticket, auth_key_path=auth_key_path, now=now,
            )
        except ShareError:
            failed = None
        raise RunnerError(
            getattr(exc, "code", "ENGINE_FAILED"),
            "owner-local model execution failed",
            detail=(failed or {}).get("receiptId"),
        ) from None
    result = payload.get("result") or {}
    usage = result.get("usage")
    receipt_payload = {
        **result,
        "receiptId": rid,
        "accountId": admission["memberId"],
        "providerId": admission["providerId"],
        "model": admission["model"],
        "engine": admission["engine"],
        "status": "completed",
    }
    recorded = record(
        config_path, state_path, share_id=admission["shareId"],
        member_id=admission["memberId"], receipt=receipt_payload,
        execution_ticket=execution_ticket, auth_key_path=auth_key_path, now=now,
    )
    text = str(result.get("text") or "")[:FINAL_TEXT_LIMIT]
    return {
        "schemaVersion": 1,
        "ok": True,
        "shareId": admission["shareId"],
        "memberId": admission["memberId"],
        "providerId": admission["providerId"],
        "providerLabel": admission["providerLabel"],
        "engine": admission["engine"],
        "model": admission["model"],
        "sessionId": result.get("sessionId"),
        "text": text,
        "numTurns": result.get("numTurns"),
        "usage": usage,
        "credential": {"source": "owner-local-profile", "providerKeyExposed": False},
        "receipt": recorded,
    }
