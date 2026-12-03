"""Remote execution frame contract for shared-provider owners (M05 preparation).

This module is transport-free: the actual device-link/WebRTC transport is not
implemented here.  It defines and validates the owner-side request/response
frame, then dispatches to the same atomic claim + owner-local runner path used
by the CLI.  Physical two-machine acceptance remains a controller step.
"""
from __future__ import annotations

import os
import math
from typing import Any, Mapping

try:  # package import and direct script execution
    from .provider_sharing import ShareError, authorize_execution
    from .provider_sharing_runner import RunnerError, run_shared_task
except ImportError:  # pragma: no cover - direct script execution
    from provider_sharing import ShareError, authorize_execution  # type: ignore[no-redef]
    from provider_sharing_runner import RunnerError, run_shared_task  # type: ignore[no-redef]

REMOTE_PROTOCOL = "provider-share-remote-v1"
FRAME_VERSION = 1
MAX_REMOTE_PROMPT = 16_000
REQUEST_FIELDS = frozenset({"protocol", "version", "action", "taskId", "ticket", "model", "prompt", "timeoutMs", "maxBudgetUsd"})


class RemoteFrameError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": str(self), "category": "remote_frame", "detail": None, "retryable": False}


def validate_request(frame: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(frame, Mapping):
        raise RemoteFrameError("REMOTE_FRAME_INVALID", "remote frame must be an object")
    if set(frame) - REQUEST_FIELDS:
        raise RemoteFrameError("REMOTE_FRAME_INVALID", "remote frame has unsupported fields")
    if frame.get("protocol") != REMOTE_PROTOCOL or frame.get("version") != FRAME_VERSION:
        raise RemoteFrameError("REMOTE_FRAME_INVALID", "remote protocol/version is not supported")
    if frame.get("action") != "execute":
        raise RemoteFrameError("REMOTE_FRAME_INVALID", "remote action is not supported")
    task_id = frame.get("taskId")
    ticket = frame.get("ticket")
    model = frame.get("model")
    prompt = frame.get("prompt")
    if not isinstance(task_id, str) or not task_id or len(task_id) > 128:
        raise RemoteFrameError("REMOTE_FRAME_INVALID", "remote taskId is invalid")
    if not isinstance(ticket, str) or not ticket:
        raise RemoteFrameError("REMOTE_FRAME_INVALID", "remote ticket is missing")
    if not isinstance(model, str) or not model:
        raise RemoteFrameError("REMOTE_FRAME_INVALID", "remote model is missing")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_REMOTE_PROMPT:
        raise RemoteFrameError("REMOTE_FRAME_INVALID", "remote prompt is invalid")
    timeout = frame.get("timeoutMs")
    if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 0 < timeout <= 600_000):
        raise RemoteFrameError("REMOTE_FRAME_INVALID", "remote timeoutMs is invalid")
    budget = frame.get("maxBudgetUsd")
    if budget is not None and (isinstance(budget, bool) or not isinstance(budget, (int, float)) or not math.isfinite(budget) or budget < 0):
        raise RemoteFrameError("REMOTE_FRAME_INVALID", "remote maxBudgetUsd is invalid")
    return {
        "taskId": task_id, "ticket": ticket, "model": model, "prompt": prompt,
        "timeoutMs": float(timeout) if timeout is not None else None,
        "maxBudgetUsd": float(budget) if budget is not None else None,
    }


def execute_frame(
    frame: Mapping[str, Any],
    *,
    config_path: str | os.PathLike[str],
    state_path: str | os.PathLike[str],
    auth_key_path: str | os.PathLike[str],
    profile_dir: str | os.PathLike[str],
    profile_id: str,
    state_dir: str | os.PathLike[str],
    workspace: str | os.PathLike[str] | None = None,
    receipt_id: str | None = None,
    now: Any = None,
) -> dict[str, Any]:
    request = validate_request(frame)
    # The signed ticket owns share/member/model/task; the frame can only repeat
    # that identity, never widen it.
    admission = authorize_execution(config_path, state_path, auth_key_path, request["ticket"], now=now)
    if admission["taskId"] != request["taskId"] or admission["model"] != request["model"]:
        raise RemoteFrameError("REMOTE_FRAME_INVALID", "remote task/model does not match the execution ticket")
    try:
        result = run_shared_task(
            config_path=config_path, state_path=state_path, auth_key_path=auth_key_path,
            execution_ticket=request["ticket"], profile_dir=profile_dir, profile_id=profile_id,
            state_dir=state_dir, prompt_text=request["prompt"], workspace=workspace,
            receipt_id=receipt_id, timeout=(request["timeoutMs"] / 1000 if request["timeoutMs"] is not None else None),
            max_budget_usd=request["maxBudgetUsd"], now=now,
        )
    except ShareError as exc:
        raise RemoteFrameError(exc.code, str(exc)) from None
    except RunnerError as exc:
        raise RemoteFrameError(exc.code, str(exc)) from None
    # The response carries no credential, endpoint, profile path or prompt.
    return {
        "protocol": REMOTE_PROTOCOL, "version": FRAME_VERSION, "ok": True,
        "taskId": result["taskId"], "ticketId": result["ticketId"],
        "shareId": result["shareId"], "memberId": result["memberId"],
        "model": result["model"], "text": result["text"], "sessionId": result["sessionId"],
        "usage": result["usage"], "receipt": result["receipt"],
        "credential": {"source": "owner-local-profile", "providerKeyExposed": False},
    }
