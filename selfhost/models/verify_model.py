#!/usr/bin/env python3
"""Verify a BYOK provider with the native Claude Code engine.

What the tool does, using the official headless ``claude -p`` interface:

1. validates an isolated provider route (native settings JSON, ambient env, or
   the upstream ``@cindy/model-providers`` preset catalog);
2. makes a real health call and checks the model identity reported by the CLI;
3. asks the model to perform a real ``Write`` tool action and verifies the file;
4. resumes the same native session and verifies the nonce is recalled;
5. exercises provider error paths against local loopback mocks (unreachable
   endpoint, rejected credential, unknown model) with retries disabled;
6. scans every captured byte for the configured credential before emitting a
   report.  The credential is never written to disk by this tool.

The verifier never falls back to an Anthropic default model: the ambient
``ANTHROPIC_*_MODEL`` alias variables are pinned to the selected model and the
child process starts from an empty environment with a fresh
``CLAUDE_CONFIG_DIR``.

Exit codes: 0 pass, 1 verification failure, 2 configuration error.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

try:  # script execution and package import both work
    from .model_config import (
        ConfigError,
        ProviderConfig,
        build_isolated_env,
        classify_failure,
        contains_secret,
        endpoint_kind,
        load_from_env,
        load_from_preset,
        load_from_settings,
        model_identity,
        redact,
        summarize_failure,
        validate_base_url,
    )
except ImportError:  # pragma: no cover - exercised when run as a file
    from model_config import (  # type: ignore[no-redef]
        ConfigError,
        ProviderConfig,
        build_isolated_env,
        classify_failure,
        contains_secret,
        endpoint_kind,
        load_from_env,
        load_from_preset,
        load_from_settings,
        model_identity,
        redact,
        summarize_failure,
        validate_base_url,
    )

REPORT_SCHEMA_VERSION = 1
DEFAULT_TIMEOUT_SECONDS = 240
DEFAULT_BUDGET_USD = 1.0
HEALTH_TOKEN = "MODEL_HEALTHY"
TOOL_TOKEN = "TOOL_OK"
NOTE_FILE = "note.txt"
DUMMY_TOKEN = "preview-loopback-dummy-credential"
SYSTEM_PROMPT = (
    "You are a model connection verification harness. Follow the user's exact output "
    "instruction. Do not add explanations, Markdown fences or punctuation."
)
TOOL_SYSTEM_PROMPT = (
    "You are a model tool-execution verification harness. Use the available Write tool "
    "exactly once, then answer with the exact requested token and nothing else."
)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _monotonic_ms() -> float:
    return time.monotonic() * 1000.0


def _json_safe(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return str(value)


def _run_binary(
    binary: str,
    args: Sequence[str],
    *,
    env: Mapping[str, str],
    cwd: Path,
    timeout: float,
) -> dict[str, Any]:
    started = _monotonic_ms()
    command = [binary, *args]
    try:
        completed = subprocess.run(
            command,
            cwd=str(cwd),
            env=dict(env),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return {
            "returncode": completed.returncode,
            "stdout": completed.stdout or "",
            "stderr": completed.stderr or "",
            "timedOut": False,
            "durationMs": round(_monotonic_ms() - started, 1),
        }
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
        stderr = exc.stderr if isinstance(exc.stderr, str) else (exc.stderr or b"").decode("utf-8", "replace")
        return {
            "returncode": None,
            "stdout": stdout or "",
            "stderr": stderr or "",
            "timedOut": True,
            "durationMs": round(_monotonic_ms() - started, 1),
        }
    except OSError as exc:
        return {
            "returncode": None,
            "stdout": "",
            "stderr": f"failed to start native binary: {exc.strerror or exc}",
            "timedOut": False,
            "durationMs": round(_monotonic_ms() - started, 1),
        }


def _parse_stream(stdout: str) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    events: list[dict[str, Any]] = []
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            events.append(value)
    result = next(
        (event for event in reversed(events) if event.get("type") == "result"),
        None,
    )
    return events, result


def _assistant_tool_uses(events: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for event in events:
        if event.get("type") != "assistant":
            continue
        message = event.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                found.append(block)
    return found


def _clean_answer(text: str) -> str:
    value = (text or "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'`":
        value = value[1:-1].strip()
    if value.endswith("."):
        value = value[:-1].strip()
    return value


def _model_keys(result: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(result, dict):
        return []
    usage = result.get("modelUsage")
    return [str(key) for key in usage] if isinstance(usage, dict) else []


def _combined_output(run: Mapping[str, Any], result: Mapping[str, Any] | None) -> str:
    parts = [str(run.get("stdout") or ""), str(run.get("stderr") or "")]
    if isinstance(result, dict):
        parts.append(str(result.get("result") or ""))
    return "\n".join(parts)


def _public_check(check: Mapping[str, Any]) -> dict[str, Any]:
    """Drop internal (raw/scratch) keys before a check enters the report."""
    return {key: value for key, value in check.items() if not key.startswith("_")}


def _summary_for_failure(
    config: ProviderConfig,
    run: Mapping[str, Any],
    result: Mapping[str, Any] | None,
) -> dict[str, Any]:
    text = _combined_output(run, result)
    classification = classify_failure(text)
    return {
        "exitCode": run.get("returncode"),
        "timedOut": bool(run.get("timedOut")),
        "category": classification["category"],
        "status": classification["status"],
        "retryable": classification["retryable"],
        "reselectHint": classification["reselectHint"],
        "detail": summarize_failure(
            (result or {}).get("result", "") or run.get("stderr", ""),
            [config.credential],
            endpoint_origins=[config.base_url],
        ),
    }


def _positive_args(
    config: ProviderConfig,
    *,
    session_id: str | None = None,
    tools: str,
    allowed_tools: str | None = None,
    budget: float = DEFAULT_BUDGET_USD,
) -> list[str]:
    args = [
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--model",
        config.model,
        "--max-budget-usd",
        f"{budget:g}",
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
        "--setting-sources",
        "",
        "--settings",
        '{"disableAllHooks":true}',
        "--disable-slash-commands",
        "--permission-mode",
        "dontAsk",
        "--tools",
        tools,
    ]
    if allowed_tools:
        args.extend(["--allowedTools", allowed_tools])
    if session_id:
        args.extend(["--resume", session_id])
    return args


def _with_prompt(args: list[str], prompt: str) -> list[str]:
    """Insert the positional prompt right after ``-p``.

    ``--tools <tools...>`` is variadic; keeping the prompt before every option
    prevents it from being consumed as a tool name.
    """
    return [args[0], prompt, *args[1:]]


def _health_prompt() -> str:
    return f"Reply with exactly: {HEALTH_TOKEN}"


def _tool_prompt(nonce: str) -> str:
    return (
        f"Use the Write tool exactly once to create the file {NOTE_FILE} in the current "
        f"working directory. The file content must be exactly {nonce} (no newline). "
        f"After the file is written, reply with exactly: {TOOL_TOKEN}"
    )


def _resume_prompt() -> str:
    return (
        f"Without using tools, reply with the exact text that was written to {NOTE_FILE} "
        "earlier in this session. Output only that text."
    )


def _check_health(
    config: ProviderConfig,
    binary: str,
    env: Mapping[str, str],
    workspace: Path,
    timeout: float,
    budget: float,
) -> dict[str, Any]:
    started = _monotonic_ms()
    run = _run_binary(
        binary,
        _with_prompt(_positive_args(config, tools="", budget=budget), _health_prompt()),
        env=env,
        cwd=workspace,
        timeout=timeout,
    )
    events, result = _parse_stream(run["stdout"])
    keys = _model_keys(result)
    identity = model_identity(config.model, keys)
    answer = _clean_answer(str((result or {}).get("result", "")))
    failures: list[str] = []
    if run["timedOut"]:
        failures.append("timeout")
    if run["returncode"] != 0:
        failures.append("nonzero-exit")
    if not isinstance(result, dict):
        failures.append("no-result-event")
    elif result.get("is_error"):
        failures.append("is-error")
    if answer != HEALTH_TOKEN:
        failures.append("unexpected-answer")
    if identity["match"] == "mismatch":
        failures.append("model-mismatch")
    detail = {
        "answerMatched": answer == HEALTH_TOKEN,
        "sessionId": (result or {}).get("session_id"),
        "modelIdentity": identity,
        "numTurns": (result or {}).get("num_turns"),
        "costUsd": (result or {}).get("total_cost_usd"),
        "durationMs": round(_monotonic_ms() - started, 1),
    }
    if failures:
        detail.update({"failures": failures, **_summary_for_failure(config, run, result)})
    return {
        "name": "health",
        "ok": not failures,
        "detail": detail,
        "_rawText": _combined_output(run, result),
    }


def _check_tool(
    config: ProviderConfig,
    binary: str,
    env: Mapping[str, str],
    workspace: Path,
    timeout: float,
    budget: float,
) -> dict[str, Any]:
    started = _monotonic_ms()
    nonce = "PREVIEW_" + secrets.token_hex(8).upper()
    note_path = (workspace / NOTE_FILE).resolve()
    run = _run_binary(
        binary,
        _with_prompt(
            _positive_args(
                config,
                tools="Write",
                allowed_tools="Write",
                budget=budget,
            ),
            _tool_prompt(nonce),
        ),
        env=env,
        cwd=workspace,
        timeout=timeout,
    )
    events, result = _parse_stream(run["stdout"])
    tool_uses = _assistant_tool_uses(events)
    write_uses: list[dict[str, Any]] = []
    outside: list[str] = []
    targets_note = False
    for block in tool_uses:
        if block.get("name") != "Write":
            continue
        inputs = block.get("input") if isinstance(block.get("input"), dict) else {}
        raw_path = str(inputs.get("file_path") or "")
        targets_this_note = False
        try:
            resolved = Path(raw_path)
            if not resolved.is_absolute():
                resolved = workspace / resolved
            resolved = resolved.resolve()
            resolved.relative_to(workspace.resolve())
            targets_this_note = resolved == note_path
            if targets_this_note:
                targets_note = True
        except (OSError, ValueError):
            outside.append(raw_path)
        write_uses.append(
            {
                "targetsNote": targets_this_note,
                "contentMatches": str(inputs.get("content", "")).strip() == nonce,
            }
        )
    correct_write = any(
        usage["targetsNote"] and usage["contentMatches"] for usage in write_uses
    )
    file_content = ""
    file_present = note_path.is_file()
    if file_present:
        try:
            file_content = note_path.read_text(encoding="utf-8", errors="replace")[:4096]
        except OSError:
            file_content = ""
    file_matches = file_content.strip() == nonce
    keys = _model_keys(result)
    identity = model_identity(config.model, keys)
    answer = _clean_answer(str((result or {}).get("result", "")))
    denials = (result or {}).get("permission_denials") or []
    failures: list[str] = []
    if run["timedOut"]:
        failures.append("timeout")
    if run["returncode"] != 0:
        failures.append("nonzero-exit")
    if not isinstance(result, dict):
        failures.append("no-result-event")
    elif result.get("is_error"):
        failures.append("is-error")
    if not write_uses:
        failures.append("no-write-tool-call")
    if write_uses and not targets_note:
        failures.append("write-target-mismatch")
    if write_uses and not correct_write:
        failures.append("write-content-mismatch")
    if outside:
        failures.append("write-outside-workspace")
    if not file_matches:
        failures.append("file-content-mismatch")
    if answer != TOOL_TOKEN:
        failures.append("unexpected-answer")
    if identity["match"] == "mismatch":
        failures.append("model-mismatch")
    if denials:
        failures.append("permission-denied")
    detail = {
        "tool": "Write",
        "toolCalls": len(write_uses),
        "toolTargetedNote": targets_note,
        "file": NOTE_FILE,
        "filePresent": file_present,
        "fileContentMatches": file_matches,
        "fileSha256": hashlib.sha256(file_content.encode("utf-8")).hexdigest() if file_present else None,
        "answerMatched": answer == TOOL_TOKEN,
        "sessionId": (result or {}).get("session_id"),
        "modelIdentity": identity,
        "numTurns": (result or {}).get("num_turns"),
        "costUsd": (result or {}).get("total_cost_usd"),
        "permissionDenials": len(denials),
        "durationMs": round(_monotonic_ms() - started, 1),
    }
    if failures:
        detail.update({"failures": failures, **_summary_for_failure(config, run, result)})
    return {
        "name": "toolAction",
        "ok": not failures,
        "detail": detail,
        "_sessionId": (result or {}).get("session_id"),
        "_nonce": nonce,
        "_rawText": _combined_output(run, result),
    }


def _check_resume(
    config: ProviderConfig,
    binary: str,
    env: Mapping[str, str],
    workspace: Path,
    session_id: str | None,
    nonce: str,
    timeout: float,
    budget: float,
) -> dict[str, Any]:
    started = _monotonic_ms()
    if not session_id:
        return {
            "name": "resume",
            "ok": False,
            "detail": {"failures": ["no-session-id-from-tool-check"]},
        }
    run = _run_binary(
        binary,
        _with_prompt(
            _positive_args(config, session_id=session_id, tools="", budget=budget),
            _resume_prompt(),
        ),
        env=env,
        cwd=workspace,
        timeout=timeout,
    )
    events, result = _parse_stream(run["stdout"])
    keys = _model_keys(result)
    identity = model_identity(config.model, keys)
    answer = _clean_answer(str((result or {}).get("result", "")))
    returned_session = (result or {}).get("session_id")
    failures: list[str] = []
    if run["timedOut"]:
        failures.append("timeout")
    if run["returncode"] != 0:
        failures.append("nonzero-exit")
    if not isinstance(result, dict):
        failures.append("no-result-event")
    elif result.get("is_error"):
        failures.append("is-error")
    if answer != nonce:
        failures.append("nonce-not-recalled")
    if returned_session != session_id:
        failures.append("session-id-changed")
    if identity["match"] == "mismatch":
        failures.append("model-mismatch")
    detail = {
        "sessionId": returned_session,
        "sameSession": returned_session == session_id,
        "nonceRecalled": answer == nonce,
        "modelIdentity": identity,
        "numTurns": (result or {}).get("num_turns"),
        "costUsd": (result or {}).get("total_cost_usd"),
        "durationMs": round(_monotonic_ms() - started, 1),
    }
    if failures:
        detail.update({"failures": failures, **_summary_for_failure(config, run, result)})
    return {
        "name": "resume",
        "ok": not failures,
        "detail": detail,
        "_rawText": _combined_output(run, result),
    }


def _check_transcript(
    config: ProviderConfig,
    config_dir: Path,
    session_id: str | None,
    nonce: str,
    workspace: Path,
) -> dict[str, Any]:
    if not session_id:
        return {
            "name": "transcript",
            "ok": False,
            "detail": {"failures": ["no-session-id"]},
        }
    matches = sorted(config_dir.rglob(f"{session_id}.jsonl"))
    if not matches:
        return {
            "name": "transcript",
            "ok": False,
            "detail": {"failures": ["session-transcript-not-found"]},
        }
    transcript = matches[0]
    try:
        raw = transcript.read_bytes()
    except OSError:
        return {
            "name": "transcript",
            "ok": False,
            "detail": {"failures": ["session-transcript-unreadable"]},
        }
    text = raw.decode("utf-8", "replace")
    detail = {
        "found": True,
        "path": str(transcript.relative_to(config_dir)),
        "sizeBytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "noncePresent": nonce in text,
        "writeToolPresent": "tool_use" in text and '"Write"' in text,
        "workspaceTranscript": str(workspace) in text,
        "candidateCount": len(matches),
    }
    failures: list[str] = []
    if not detail["noncePresent"]:
        failures.append("nonce-missing-from-transcript")
    if not detail["writeToolPresent"]:
        failures.append("write-tool-missing-from-transcript")
    if contains_secret(text, [config.credential]):
        failures.append("credential-in-transcript")
    if failures:
        detail["failures"] = failures
    return {"name": "transcript", "ok": not failures, "detail": detail}


class _MockProvider:
    """Loopback-only Anthropic-style error endpoint.  Never logs or stores headers."""

    def __init__(self, status: int, error_type: str, message: str) -> None:
        self.status = status
        self.error_type = error_type
        self.message = message
        self.requests: list[dict[str, Any]] = []
        handler = self._handler()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.server.daemon_threads = True
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:  # noqa: D401 - silence
                return

            def do_POST(self) -> None:  # noqa: N802 - http.server API
                try:
                    length = int(self.headers.get("Content-Length", 0))
                except (TypeError, ValueError):
                    length = 0
                if length > 0:
                    self.rfile.read(min(length, 4_000_000))
                mock.requests.append({"path": self.path.split("?")[0], "bytes": length})
                payload = json.dumps(
                    {
                        "type": "error",
                        "error": {"type": mock.error_type, "message": mock.message},
                    }
                ).encode("utf-8")
                self.send_response(mock.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        return Handler

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"

    def __enter__(self) -> "_MockProvider":
        self._thread.start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.server.shutdown()
        self.server.server_close()


def _closed_loopback_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


def _negative_env(config: ProviderConfig, base_url: str, root: Path) -> dict[str, str]:
    negative = dataclasses.replace(
        config,
        base_url=validate_base_url(base_url),
        credential=DUMMY_TOKEN,
        credential_kind="auth_token",
        credential_source="negative-test-dummy",
        provider_id="negative-test",
        provider_name="Loopback negative test",
        extra_env={},
    )
    env = build_isolated_env(negative, root)
    env["CLAUDE_CODE_MAX_RETRIES"] = "0"
    env["API_TIMEOUT_MS"] = "5000"
    env["CLAUDE_CODE_CONNECT_TIMEOUT_MS"] = "3000"
    env["ANTHROPIC_MODEL"] = config.model
    return env


def _run_negative(
    config: ProviderConfig,
    binary: str,
    root: Path,
    *,
    base_url: str,
    expected_category: str,
    expected_status: int | None,
    label: str,
    timeout: float,
    require_reselect_hint: bool = False,
) -> dict[str, Any]:
    started = _monotonic_ms()
    workspace = root / f"negative-{label}"
    workspace.mkdir(mode=0o700, exist_ok=True)
    env = _negative_env(config, base_url, root / f"negative-{label}-runtime")
    run = _run_binary(
        binary,
        _with_prompt(
            _positive_args(config, tools="", budget=0.01),
            _health_prompt(),
        ),
        env=env,
        cwd=workspace,
        timeout=timeout,
    )
    events, result = _parse_stream(run["stdout"])
    text = _combined_output(run, result)
    classification = classify_failure(text)
    failures: list[str] = []
    if not run["timedOut"] and run["returncode"] == 0:
        failures.append("unexpected-success")
    if classification["category"] != expected_category:
        failures.append(f"category-{classification['category']}-expected-{expected_category}")
    if expected_status is not None and classification["status"] != expected_status:
        failures.append(f"status-{classification['status']}-expected-{expected_status}")
    if require_reselect_hint and not classification["reselectHint"]:
        failures.append("missing-model-reselect-hint")
    if contains_secret(text, [config.credential]):
        failures.append("credential-leak")
    detail = {
        "probe": label,
        "category": classification["category"],
        "status": classification["status"],
        "retryable": classification["retryable"],
        "reselectHint": classification["reselectHint"],
        "exitCode": run["returncode"],
        "timedOut": bool(run["timedOut"]),
        "durationMs": round(_monotonic_ms() - started, 1),
        "detail": summarize_failure(
            (result or {}).get("result", "") or run.get("stderr", ""),
            [config.credential],
            endpoint_origins=[base_url],
        ),
    }
    observed = (result or {}).get("modelUsage")
    if observed:
        detail["unexpectedModelUsage"] = list(observed)
    if failures:
        detail["failures"] = failures
    return {
        "name": f"providerError:{label}",
        "ok": not failures,
        "detail": detail,
        "_rawText": text,
    }


def _check_negative_paths(
    config: ProviderConfig,
    binary: str,
    root: Path,
    timeout: float,
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    # 1. Unreachable endpoint: a closed loopback port.  Retries are disabled so
    # the native CLI reports ECONNREFUSED instead of hanging for minutes.
    closed_port = _closed_loopback_port()
    checks.append(
        _run_negative(
            config,
            binary,
            root,
            base_url=f"http://127.0.0.1:{closed_port}",
            expected_category="unavailable",
            expected_status=None,
            label="unreachableEndpoints",
            timeout=min(timeout, 45),
        )
    )
    # 2. Provider unavailable (HTTP 503).
    with _MockProvider(503, "overloaded_error", "mock provider is temporarily unavailable") as mock:
        check = _run_negative(
            config,
            binary,
            root,
            base_url=mock.base_url,
            expected_category="provider_unavailable",
            expected_status=503,
            label="providerUnavailable",
            timeout=min(timeout, 45),
        )
        check["detail"]["mockRequests"] = len(mock.requests)
        if len(mock.requests) < 1:
            check["ok"] = False
            check["detail"].setdefault("failures", []).append("mock-received-no-request")
        checks.append(check)
    # 3. Rejected credential (HTTP 401).
    with _MockProvider(401, "authentication_error", "invalid api key") as mock:
        check = _run_negative(
            config,
            binary,
            root,
            base_url=mock.base_url,
            expected_category="auth",
            expected_status=401,
            label="credentialRejected",
            timeout=min(timeout, 45),
        )
        check["detail"]["mockRequests"] = len(mock.requests)
        if len(mock.requests) < 1:
            check["ok"] = False
            check["detail"].setdefault("failures", []).append("mock-received-no-request")
        checks.append(check)
    # 4. Unknown model (HTTP 404) plus the CLI's native reselect hint (M04).
    with _MockProvider(404, "invalid_request_error", "model not found: preview-model") as mock:
        check = _run_negative(
            config,
            binary,
            root,
            base_url=mock.base_url,
            expected_category="model_unavailable",
            expected_status=404,
            label="modelUnavailable",
            timeout=min(timeout, 45),
            require_reselect_hint=True,
        )
        check["detail"]["mockRequests"] = len(mock.requests)
        if len(mock.requests) < 1:
            check["ok"] = False
            check["detail"].setdefault("failures", []).append("mock-received-no-request")
        checks.append(check)
    return checks


def _binary_info(path: str | None) -> dict[str, Any]:
    if not path:
        return {"present": False, "path": None, "native": False, "version": None}
    resolved = os.path.realpath(os.path.expanduser(path))
    info: dict[str, Any] = {
        "present": os.path.isfile(resolved),
        "path": path,
        "resolvedPath": resolved,
        "symlink": os.path.islink(os.path.expanduser(path)),
        "native": False,
        "version": None,
    }
    if not info["present"]:
        return info
    try:
        with open(resolved, "rb") as stream:
            info["native"] = stream.read(4) == b"\x7fELF"
    except OSError:
        info["native"] = False
    root = Path(tempfile.mkdtemp(prefix="engine-probe-"))
    try:
        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "HOME": str(root),
            "TMPDIR": str(root),
            "DISABLE_AUTOUPDATER": "1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        }
        probe = _run_binary(resolved, ["--version"], env=env, cwd=root, timeout=15)
        version = _clean_answer(str(probe.get("stdout") or probe.get("stderr") or ""))
        info["version"] = version.splitlines()[0][:120] if version else None
    finally:
        shutil.rmtree(root, ignore_errors=True)
    return info


def _codex_login_status(path: str | None) -> str:
    if not path:
        return "not-installed"
    resolved = os.path.realpath(os.path.expanduser(path))
    root = Path(tempfile.mkdtemp(prefix="codex-status-"))
    try:
        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "HOME": str(root),
            "TMPDIR": str(root),
        }
        probe = _run_binary(resolved, ["login", "status"], env=env, cwd=root, timeout=10)
        if probe.get("timedOut"):
            return "probe-timeout"
        combined = str(probe.get("stdout") or "") + "\n" + str(probe.get("stderr") or "")
        if "logged in" in combined.lower():
            return "logged-in"
        if "not logged in" in combined.lower() or "login required" in combined.lower():
            return "not-logged-in"
        return "unknown"
    finally:
        shutil.rmtree(root, ignore_errors=True)


def inspect_engines(repo_root: Path) -> dict[str, Any]:
    """Read-only inspection of installed native engines and upstream adapters."""
    claude_path = shutil.which("claude")
    codex_path = shutil.which("codex")
    pi_path = shutil.which("pi")
    adapters = {
        "claude-code": repo_root / "packages" / "maker-core" / "src" / "agents" / "claude-code" / "index.ts",
        "codex": repo_root / "packages" / "maker-core" / "src" / "agents" / "codex" / "index.ts",
        "pi": repo_root / "packages" / "maker-core" / "src" / "agents" / "pi" / "index.ts",
    }
    adapter_info: dict[str, Any] = {}
    for engine, path in adapters.items():
        entry: dict[str, Any] = {"path": str(path.relative_to(repo_root)), "present": path.is_file()}
        if path.is_file():
            try:
                raw = path.read_bytes()
                entry["sha256"] = hashlib.sha256(raw).hexdigest()
                entry["sizeBytes"] = len(raw)
            except OSError:
                entry["sha256"] = None
        adapter_info[engine] = entry
    return {
        "claude-code": {
            "binary": _binary_info(claude_path),
            "upstreamAdapter": adapter_info["claude-code"],
        },
        "codex": {
            "binary": _binary_info(codex_path),
            "authStatus": _codex_login_status(codex_path),
            "upstreamAdapter": adapter_info["codex"],
            "modelCall": "not run (would use the paid default account model)",
        },
        "pi": {
            "binary": _binary_info(pi_path),
            "upstreamAdapter": adapter_info["pi"],
            "modelCall": "not run (binary not installed)",
        },
    }


def _credential_scan(
    captured: Sequence[str],
    secrets: Sequence[str],
    report: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    blob = "\n".join(captured)
    occurrences = 0
    for variant in set(secrets):
        if variant:
            occurrences += blob.count(variant)
    if report is not None:
        serialized = json.dumps(report, ensure_ascii=False)
        for variant in set(secrets):
            if variant:
                occurrences += serialized.count(variant)
        blob += serialized
    return {
        "name": "credentialLeakage",
        "ok": occurrences == 0,
        "detail": {
            "occurrences": occurrences,
            "scannedBytes": len(blob.encode("utf-8")),
            "rawOutputsStored": False,
        },
    }


def _write_report(path: Path, report: Mapping[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(descriptor, data.encode("utf-8"))
    finally:
        os.close(descriptor)
    os.chmod(path, 0o600)


def _cleanup(root: Path, keep: bool) -> None:
    if keep or not root.exists():
        return
    shutil.rmtree(root, ignore_errors=True)


def run_verification(
    config: ProviderConfig,
    *,
    binary: str,
    work_root: Path,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    budget: float = DEFAULT_BUDGET_USD,
    skip_negative: bool = False,
    skip_resume: bool = False,
    skip_tool: bool = False,
    skip_engine_inspection: bool = False,
    repo_root: Path | None = None,
    runtime_root: Path | None = None,
    verbose: bool = False,
) -> tuple[dict[str, Any], Path]:
    """Run all checks.  Returns ``(report, runtime_root)``; caller cleans up.

    When ``runtime_root`` is supplied the caller owns cleanup; otherwise a new
    directory is created under ``work_root`` and returned.
    """
    repo_root = repo_root or Path(__file__).resolve().parents[2]
    work_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(work_root, 0o700)
    if runtime_root is None:
        runtime_root = Path(
            tempfile.mkdtemp(prefix=f"cindy-model-preview-{uuid.uuid4().hex[:8]}-", dir=work_root)
        )
    else:
        runtime_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(runtime_root, 0o700)
    workspace = runtime_root / "workspace"
    workspace.mkdir(mode=0o700, exist_ok=True)
    env = build_isolated_env(config, runtime_root / "runtime")
    config_dir = Path(env["CLAUDE_CONFIG_DIR"])
    started_at = _now()
    checks: list[dict[str, Any]] = []
    captured: list[str] = []

    if not (os.path.isfile(binary) and os.access(binary, os.X_OK)):
        raise ConfigError(f"native Claude Code binary is not executable: {binary}")
    binary_info = _binary_info(binary)
    if not binary_info["native"]:
        raise ConfigError(
            f"expected a native Claude Code executable, got a non-ELF file: {binary_info['resolvedPath']}"
        )

    engine_checks: list[dict[str, Any]] = []
    if not skip_engine_inspection:
        inspection_started = _monotonic_ms()
        engines = inspect_engines(repo_root)
        engine_checks.append(
            {
                "name": "engineInspection",
                "ok": True,
                "detail": {
                    "engines": engines,
                    "durationMs": round(_monotonic_ms() - inspection_started, 1),
                    "modelCalls": "none (read-only inspection)",
                },
            }
        )

    health = _check_health(config, binary, env, workspace, timeout, budget)
    captured.append(str(health.get("_rawText") or ""))
    checks.append(_public_check(health))

    tool_check: dict[str, Any] | None = None
    if skip_tool:
        checks.append(
            {"name": "toolAction", "ok": True, "skipped": True, "detail": {"reason": "--skip-tool"}}
        )
        checks.append(
            {"name": "resume", "ok": True, "skipped": True, "detail": {"reason": "--skip-tool"}}
        )
        checks.append(
            {"name": "transcript", "ok": True, "skipped": True, "detail": {"reason": "--skip-tool"}}
        )
    else:
        tool_check = _check_tool(config, binary, env, workspace, timeout, budget)
        captured.append(str(tool_check.get("_rawText") or ""))
        checks.append(_public_check(tool_check))
        if skip_resume:
            checks.append(
                {"name": "resume", "ok": True, "skipped": True, "detail": {"reason": "--skip-resume"}}
            )
            checks.append(
                {"name": "transcript", "ok": True, "skipped": True, "detail": {"reason": "--skip-resume"}}
            )
        else:
            resume = _check_resume(
                config,
                binary,
                env,
                workspace,
                tool_check.get("_sessionId"),
                str(tool_check.get("_nonce") or ""),
                timeout,
                budget,
            )
            captured.append(str(resume.get("_rawText") or ""))
            checks.append(_public_check(resume))
            checks.append(
                _check_transcript(
                    config,
                    config_dir,
                    tool_check.get("_sessionId"),
                    str(tool_check.get("_nonce") or ""),
                    workspace,
                )
            )

    if skip_negative:
        checks.append(
            {
                "name": "providerErrors",
                "ok": True,
                "skipped": True,
                "detail": {"reason": "--skip-negative"},
            }
        )
    else:
        for negative in _check_negative_paths(config, binary, runtime_root, timeout):
            captured.append(str(negative.get("_rawText") or ""))
            checks.append(_public_check(negative))

    finished_at = _now()
    report: dict[str, Any] = {
        "schemaVersion": REPORT_SCHEMA_VERSION,
        "tool": "cindy-selfhost-model-preview",
        "startedAt": started_at,
        "finishedAt": finished_at,
        "engine": "claude-code",
        "binary": binary_info,
        "provider": config.describe(),
        "isolation": {
            "cleanEnvironment": True,
            "freshClaudeConfigDir": True,
            "workspace": "temporary per-run directory",
            "settingsSources": "disabled; only disableAllHooks is passed",
            "mcpServers": "none",
            "defaultModelFallback": "disabled; alias/small-model env pinned to selected model",
            "credentialWrittenToDisk": False,
        },
        "checks": [*engine_checks, *checks],
        "limitations": [
            "Only the claude-code engine was exercised against a configured provider.",
            "Model identity comes from the native CLI modelUsage report; it is not provider-side attestation.",
            "Provider error paths use loopback mocks and a closed loopback port; they consume no provider quota.",
            "Codex/Pi model calls are not run: Codex would use a paid default account model and Pi is not installed.",
            "Desktop/mobile model-picker UI, routing/balance and shared-provider flows remain outside this module.",
        ],
    }
    # Capture a redacted digest of raw output only for the leak scan; raw text is
    # never stored in the report.
    captured.extend(
        str(detail.get("detail") or "")
        for check in report["checks"]
        for detail in [check.get("detail", {})]
        if isinstance(detail, dict)
    )
    scan = _credential_scan(captured, [config.credential], report)
    report["checks"].append(scan)
    report["ok"] = all(
        check.get("ok") is True
        for check in report["checks"]
        if not check.get("skipped")
    )
    if verbose:
        for check in report["checks"]:
            status = "skip" if check.get("skipped") else ("ok" if check.get("ok") else "FAIL")
            print(f"[{status}] {check.get('name')}", file=sys.stderr)
    return report, runtime_root


def _parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify a BYOK provider with native Claude Code (isolated, credential-safe).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--settings",
        type=Path,
        help="private native Claude Code settings JSON (model + env; literal credentials require 0600)",
    )
    source.add_argument(
        "--from-env",
        action="store_true",
        help="use ambient ANTHROPIC_BASE_URL and ANTHROPIC_AUTH_TOKEN/ANTHROPIC_API_KEY",
    )
    source.add_argument(
        "--preset",
        help="provider preset id from packages/model-providers/catalog/providers.json (for example deepseek)",
    )
    parser.add_argument("--preset-model", help="model id inside the selected preset")
    parser.add_argument(
        "--token-env",
        help="environment variable holding the API key (preset default: <PRESET>_API_KEY)",
    )
    parser.add_argument("--model", help="override/require the model id")
    parser.add_argument("--binary", default=None, help="native Claude Code binary (default: claude on PATH)")
    parser.add_argument("--report", type=Path, help="write the JSON report to this 0600 file")
    parser.add_argument(
        "--work-root",
        type=Path,
        default=Path(os.environ["CINDY_MODEL_PREVIEW_TMP"])
        if os.environ.get("CINDY_MODEL_PREVIEW_TMP")
        else None,
        help="parent directory for temporary run data (default: $CINDY_MODEL_PREVIEW_TMP or system temp)",
    )
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--max-budget-usd", type=float, default=DEFAULT_BUDGET_USD)
    parser.add_argument("--skip-negative", action="store_true", help="skip loopback provider error probes")
    parser.add_argument("--skip-tool", action="store_true", help="skip the real tool action")
    parser.add_argument("--skip-resume", action="store_true", help="skip session resume")
    parser.add_argument("--skip-engine-inspection", action="store_true")
    parser.add_argument("--keep-temp", action="store_true", help="keep the isolated runtime directory")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--version", action="version", version="cindy-selfhost-model-preview 1")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv if argv is not None else sys.argv[1:])
    try:
        if args.settings:
            config = load_from_settings(args.settings, model_override=args.model)
        elif args.from_env:
            config = load_from_env(model=args.model, token_env=args.token_env)
        else:
            config = load_from_preset(
                str(args.preset),
                model_id=args.preset_model or args.model,
                token_env=args.token_env,
            )
        binary = args.binary or shutil.which("claude")
        if not binary:
            raise ConfigError("native Claude Code binary is not on PATH; pass --binary")
        binary = os.path.abspath(os.path.expanduser(binary))
        work_root = args.work_root
        if work_root is None:
            work_root = Path(tempfile.gettempdir())
        work_root = Path(work_root)
        work_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(work_root, 0o700)
        # Create the runtime tree in main so it is still cleaned when a check
        # raises before returning.
        runtime_root = Path(
            tempfile.mkdtemp(
                prefix=f"cindy-model-preview-{uuid.uuid4().hex[:8]}-", dir=work_root
            )
        )
        os.chmod(runtime_root, 0o700)
        try:
            report, runtime_root = run_verification(
                config,
                binary=binary,
                work_root=work_root,
                runtime_root=runtime_root,
                timeout=args.timeout,
                budget=args.max_budget_usd,
                skip_negative=args.skip_negative,
                skip_resume=args.skip_resume,
                skip_tool=args.skip_tool,
                skip_engine_inspection=args.skip_engine_inspection,
                verbose=args.verbose,
            )
            if args.report:
                _write_report(args.report, report)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            ok = bool(report.get("ok"))
            print(
                f"model preview: {'PASS' if ok else 'FAIL'} "
                f"engine={report['engine']} model={config.model} "
                f"provider={config.provider_id} endpoint={endpoint_kind(config.base_url)} "
                f"credential=redacted",
                file=sys.stderr,
            )
            if args.keep_temp:
                print(f"runtime: {runtime_root}", file=sys.stderr)
            return 0 if ok else 1
        finally:
            if not args.keep_temp:
                _cleanup(runtime_root, keep=False)
    except ConfigError as exc:
        print(f"model preview configuration error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"model preview filesystem error: {exc.strerror or exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("model preview interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
