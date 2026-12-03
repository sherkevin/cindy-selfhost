"""Server-side launcher for the native Claude Code CLI.

This is the reusable interface behind the preview agent/task UI.  Callers pass
only a resolved :class:`~selfhost.models.model_config.ProviderConfig` (or a
profile id through :mod:`selfhost.models.service`), a prompt, a private state
directory, an optional workspace and an explicit tool grant.  The credential is
passed to the child process through its environment and never appears in argv,
stdout, stderr or the returned result.

The prompt is written to the child's stdin, not passed as a command-line
argument, so task text is not visible in the process list.

A state directory is pinned to one provider route (provider id + model + base
URL hash).  Reusing it with another route fails with ``STATE_ROUTE_MISMATCH``,
which prevents accidentally resuming an authorized DeepSeek session with a
different provider.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

try:  # package import and direct script import
    from .model_config import (
        ProviderConfig,
        build_isolated_env,
        classify_failure,
        model_identity,
        redact,
        secret_variants,
        summarize_failure,
    )
except ImportError:  # pragma: no cover - direct script execution
    from model_config import (  # type: ignore[no-redef]
        ProviderConfig,
        build_isolated_env,
        classify_failure,
        model_identity,
        redact,
        secret_variants,
        summarize_failure,
    )

INTERFACE_VERSION = 1
DEFAULT_TIMEOUT_SECONDS = 600.0
DEFAULT_BUDGET_USD = 2.0
MAX_PROMPT_CHARS = 200_000
MAX_TOOLS = 32

# The native CLI exposes a reserved no-op tool for deferred tool loading.  It
# is not a caller-granted action and is intentionally omitted from toolCalls.
INTERNAL_PLACEHOLDER_TOOLS = frozenset({"DeferredToolPlaceholder"})

SESSION_ID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
TOOL_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")


class EngineError(Exception):
    """Stable launch failure with a machine-readable code and redacted detail."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int | None = None,
        retryable: bool = False,
        detail: str | None = None,
        session_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.retryable = retryable
        self.detail = detail
        self.session_id = session_id

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": str(self),
            "status": self.status,
            "retryable": self.retryable,
            "detail": self.detail,
            "sessionId": self.session_id,
        }


@dataclasses.dataclass(frozen=True)
class RunOutput:
    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool
    duration_ms: float


@dataclasses.dataclass(frozen=True)
class TurnResult:
    operation: str
    session_id: str
    text: str
    model_identity: dict[str, Any]
    num_turns: int | None
    cost_usd: float | None
    duration_ms: float
    tool_calls: tuple[dict[str, str], ...]
    transcript_found: bool
    transcript_sha256: str | None
    artifacts_scanned: int = 0
    credential_occurrences: int = 0
    usage: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "operation": self.operation,
            "sessionId": self.session_id,
            "text": self.text,
            "modelIdentity": self.model_identity,
            "numTurns": self.num_turns,
            "costUsd": self.cost_usd,
            "durationMs": self.duration_ms,
            "toolCalls": list(self.tool_calls),
            "transcriptFound": self.transcript_found,
            "transcriptSha256": self.transcript_sha256,
            "artifacts": {
                "filesScanned": self.artifacts_scanned,
                "credentialOccurrences": self.credential_occurrences,
            },
            "usage": self.usage,
            "interfaceVersion": INTERFACE_VERSION,
        }


Runner = Callable[[Sequence[str], Mapping[str, str], Path, float, str], RunOutput]


def _subprocess_runner(
    command: Sequence[str],
    env: Mapping[str, str],
    cwd: Path,
    timeout: float,
    prompt: str,
) -> RunOutput:
    started = time.monotonic() * 1000.0
    try:
        completed = subprocess.run(
            list(command),
            cwd=str(cwd),
            env=dict(env),
            input=prompt,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return RunOutput(
            returncode=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
            timed_out=False,
            duration_ms=round(time.monotonic() * 1000.0 - started, 1),
        )
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
        stderr = exc.stderr if isinstance(exc.stderr, str) else (exc.stderr or b"").decode("utf-8", "replace")
        return RunOutput(
            returncode=None,
            stdout=stdout or "",
            stderr=stderr or "",
            timed_out=True,
            duration_ms=round(time.monotonic() * 1000.0 - started, 1),
        )
    except OSError as exc:
        return RunOutput(
            returncode=None,
            stdout="",
            stderr=f"failed to start native binary: {exc.strerror or exc}",
            timed_out=False,
            duration_ms=round(time.monotonic() * 1000.0 - started, 1),
        )


def validate_session_id(value: Any) -> str:
    if not isinstance(value, str) or not SESSION_ID_RE.fullmatch(value):
        raise EngineError("SESSION_ID_INVALID", "session id must be a UUID")
    return value.lower()


def validate_prompt(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise EngineError("PROMPT_INVALID", "prompt must be a non-empty string")
    if len(value) > MAX_PROMPT_CHARS:
        raise EngineError("PROMPT_INVALID", f"prompt is longer than {MAX_PROMPT_CHARS} characters")
    if "\x00" in value:
        raise EngineError("PROMPT_INVALID", "prompt must not contain NUL")
    return value


def validate_tools(tools: Sequence[str] | str | None) -> tuple[str, ...]:
    if tools is None:
        return ()
    if isinstance(tools, str):
        items = [item for item in re.split(r"[,\s]+", tools) if item]
    else:
        items = [str(item) for item in tools]
    if len(items) > MAX_TOOLS:
        raise EngineError("TOOLS_INVALID", f"at most {MAX_TOOLS} tools may be granted")
    seen: set[str] = set()
    normalized: list[str] = []
    for item in items:
        item = item.strip()
        if not item:
            continue
        if not TOOL_NAME_RE.fullmatch(item):
            raise EngineError("TOOLS_INVALID", f"invalid tool name: {item!r}")
        if item in seen:
            raise EngineError("TOOLS_INVALID", f"duplicate tool name: {item!r}")
        seen.add(item)
        normalized.append(item)
    return tuple(normalized)


def _validate_number(value: Any, label: str, *, default: float) -> float:
    if value is None:
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise EngineError("INVALID_ARGUMENT", f"{label} must be a number") from None
    if not (number > 0) or number != number or number in (float("inf"), float("-inf")):
        raise EngineError("INVALID_ARGUMENT", f"{label} must be a positive finite number")
    return number


def _validate_state_dir(state_dir: str | os.PathLike[str], *, create: bool) -> Path:
    path = Path(state_dir).expanduser()
    if not path.is_absolute():
        raise EngineError("STATE_DIR_INVALID", "state directory must be an absolute path")
    if path.exists():
        if path.is_symlink():
            raise EngineError("STATE_DIR_INSECURE", "state directory must not be a symlink")
        if not path.is_dir():
            raise EngineError("STATE_DIR_INVALID", "state directory is not a directory")
        mode = os.stat(path).st_mode & 0o777
        if mode & 0o077:
            raise EngineError("STATE_DIR_INSECURE", "state directory must be private (chmod 700)")
    else:
        if not create:
            raise EngineError("STATE_DIR_MISSING", "state directory does not exist")
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def _route_payload(config: ProviderConfig) -> dict[str, Any]:
    return {
        "schemaVersion": 2,
        "profileId": config.profile_id,
        "providerId": config.provider_id,
        "model": config.model,
        "modelMatch": config.model_match,
        "baseUrlSha256": hashlib.sha256(config.base_url.encode("utf-8")).hexdigest(),
    }


def _read_route(path: Path) -> dict[str, Any] | None:
    route_file = path / "route.json"
    if not route_file.exists():
        return None
    try:
        document = json.loads(route_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise EngineError("STATE_ROUTE_INVALID", "state route metadata is unreadable") from None
    if not isinstance(document, dict) or document.get("schemaVersion") != 2:
        raise EngineError("STATE_ROUTE_INVALID", "state route metadata has an unexpected shape")
    return document


def pin_route(config: ProviderConfig, state_dir: str | os.PathLike[str], *, create: bool) -> Path:
    """Check or create the provider-route pin in a private state directory."""
    path = _validate_state_dir(state_dir, create=create)
    current = _route_payload(config)
    existing = _read_route(path)
    if existing is None:
        if not create:
            raise EngineError(
                "STATE_ROUTE_MISSING",
                "state directory has no route metadata; start a new session instead of resuming",
            )
        route_file = path / "route.json"
        descriptor = os.open(route_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(descriptor, (json.dumps(current, indent=2) + "\n").encode("utf-8"))
        finally:
            os.close(descriptor)
        os.chmod(route_file, 0o600)
        return path
    for key in ("profileId", "providerId", "model", "modelMatch", "baseUrlSha256"):
        if existing.get(key) != current[key]:
            raise EngineError(
                "STATE_ROUTE_MISMATCH",
                "state directory is pinned to a different profile/provider/model; "
                "use a fresh state directory",
            )
    return path


def _validate_workspace(workspace: str | os.PathLike[str] | None, state_dir: Path) -> Path:
    if workspace is None:
        path = state_dir / "workspace"
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(path, 0o700)
        return path
    path = Path(workspace).expanduser()
    if not path.is_absolute():
        raise EngineError("WORKSPACE_INVALID", "workspace must be an absolute path")
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        raise EngineError("WORKSPACE_INVALID", "workspace does not exist") from None
    if not resolved.is_dir():
        raise EngineError("WORKSPACE_INVALID", "workspace is not a directory")
    return resolved


def _binary_path(binary: str | None, *, require_native: bool) -> str:
    candidate = binary or os.environ.get("CINDY_CLAUDE_BINARY") or shutil.which("claude")
    if not candidate:
        raise EngineError("ENGINE_MISSING", "native Claude Code binary is not on PATH")
    path = os.path.abspath(os.path.expanduser(str(candidate)))
    if not (os.path.isfile(path) and os.access(path, os.X_OK)):
        raise EngineError("ENGINE_MISSING", "native Claude Code binary is not executable")
    if require_native:
        try:
            with open(path, "rb") as stream:
                magic = stream.read(4)
        except OSError:
            raise EngineError("ENGINE_MISSING", "native Claude Code binary is unreadable") from None
        if magic != b"\x7fELF":
            raise EngineError(
                "ENGINE_NOT_NATIVE", "expected a native Claude Code ELF executable"
            )
    return path


def _build_args(
    config: ProviderConfig,
    session_id: str,
    tools: Sequence[str],
    budget: float,
    *,
    resume: bool,
    effort: str | None = None,
) -> list[str]:
    args = [
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--model",
        config.model,
    ]
    if resume:
        args.extend(["--resume", session_id])
    else:
        args.extend(["--session-id", session_id])
    args.extend(
        [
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
        ]
    )
    args.extend(tools if tools else [""])
    if tools:
        args.extend(["--allowedTools", *tools])
    if effort is not None:
        args.extend(["--effort", effort])
    return args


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
    result = next((event for event in reversed(events) if event.get("type") == "result"), None)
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


def _model_keys(result: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(result, dict):
        return []
    usage = result.get("modelUsage")
    return [str(key) for key in usage] if isinstance(usage, dict) else []


_USAGE_TOKEN_KEYS = (
    "inputTokens", "outputTokens", "cacheReadTokens", "cacheCreateTokens",
    "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens",
    "cacheReadInputTokens", "cacheCreationInputTokens", "totalTokens", "total_tokens",
)


def _usage_payload(result: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Copy only numeric provider usage counters into the safe result payload.

    Prompts, messages, paths, endpoint addresses and credentials are never
    copied.  A modelUsage entry worth keeping must contain at least one numeric
    token or cost field; model names are bounded strings.
    """
    if not isinstance(result, Mapping):
        return None
    usage = result.get("usage")
    payload: dict[str, Any] = {}
    if isinstance(usage, Mapping):
        for key in _USAGE_TOKEN_KEYS:
            value = usage.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                payload[key] = value
    models = result.get("modelUsage")
    per_model: dict[str, dict[str, Any]] = {}
    if isinstance(models, Mapping):
        for model, value in models.items():
            if not isinstance(model, str) or not model or len(model) > 256 or not isinstance(value, Mapping):
                continue
            row: dict[str, Any] = {}
            for key in _USAGE_TOKEN_KEYS:
                item = value.get(key)
                if isinstance(item, int) and not isinstance(item, bool) and item >= 0:
                    row[key] = item
            for key in ("costUSD", "costUsd"):
                item = value.get(key)
                if isinstance(item, (int, float)) and not isinstance(item, bool) and item >= 0:
                    row[key] = float(item)
            if row:
                per_model[model] = row
    if per_model:
        payload["modelUsage"] = per_model
    return payload or None


def _find_transcript(config_dir: str, session_id: str) -> Path | None:
    matches = sorted(Path(config_dir).rglob(f"{session_id}.jsonl"))
    return matches[0] if matches else None


ARTIFACT_SCAN_MAX_FILES = 300
ARTIFACT_SCAN_MAX_TOTAL_BYTES = 8 * 1024 * 1024
ARTIFACT_SCAN_MAX_FILE_BYTES = 2 * 1024 * 1024


def scan_state_artifacts(
    state_dir: str | os.PathLike[str],
    config: ProviderConfig,
    *,
    session_id: str,
) -> tuple[int, int, list[str]]:
    """Check generated state files for the configured credential.

    Returns ``(files_scanned, occurrences, relative_hit_files)``.  Only regular
    files under the private state tree are read, with per-file and total byte
    limits; user workspaces outside the state tree are not scanned.  Contents
    are never returned or logged.
    """
    root = Path(state_dir)
    variants = [variant.encode("utf-8") for variant in secret_variants([config.credential])]
    files_scanned = 0
    total_bytes = 0
    occurrences = 0
    hit_files: list[str] = []
    try:
        candidates = root.rglob("*")
        for path in candidates:
            if files_scanned >= ARTIFACT_SCAN_MAX_FILES or total_bytes >= ARTIFACT_SCAN_MAX_TOTAL_BYTES:
                break
            if path.is_symlink() or not path.is_file():
                continue
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size <= 0 or size > ARTIFACT_SCAN_MAX_FILE_BYTES:
                continue
            try:
                data = path.read_bytes()
            except OSError:
                continue
            files_scanned += 1
            total_bytes += len(data)
            count = sum(data.count(variant) for variant in variants)
            if count:
                occurrences += count
                try:
                    hit_files.append(str(path.relative_to(root)))
                except ValueError:
                    hit_files.append(path.name)
    except OSError:
        pass
    return files_scanned, occurrences, hit_files


def _failure_code(category: str) -> str:
    return {
        "unavailable": "PROVIDER_UNREACHABLE",
        "provider_unavailable": "PROVIDER_UNAVAILABLE",
        "auth": "AUTH_REJECTED",
        "model_unavailable": "MODEL_UNAVAILABLE",
        "rate_limited": "RATE_LIMITED",
        "invalid_request": "INVALID_REQUEST",
        "budget_exceeded": "BUDGET_EXCEEDED",
    }.get(category, "UNKNOWN_FAILURE")


def _looks_like_session_not_found(text: str) -> bool:
    lowered = (text or "").lower()
    markers = (
        "no conversation found",
        "session not found",
        "session does not exist",
        "no session found",
        "invalid session",
        "no rollout found",
    )
    return any(marker in lowered for marker in markers)


class NativeClaudeEngine:
    """Start/resume native Claude Code turns with a resolved provider route.

    ``runner`` is injectable for offline tests.  When the default subprocess
    runner is used, the binary must be a native ELF executable.
    """

    def __init__(
        self,
        binary: str | None = None,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        budget: float = DEFAULT_BUDGET_USD,
        runner: Runner | None = None,
        max_retries: int = 0,
        require_model_identity: bool = True,
    ) -> None:
        self.binary = binary
        self.timeout = _validate_number(timeout, "timeout", default=DEFAULT_TIMEOUT_SECONDS)
        self.budget = _validate_number(budget, "budget", default=DEFAULT_BUDGET_USD)
        self.runner = runner or _subprocess_runner
        self._injected_runner = runner is not None
        if isinstance(max_retries, bool) or not isinstance(max_retries, int) or not 0 <= max_retries <= 10:
            raise EngineError("INVALID_ARGUMENT", "max_retries must be an integer between 0 and 10")
        self.max_retries = max_retries
        self.require_model_identity = require_model_identity

    def start(
        self,
        config: ProviderConfig,
        prompt: str,
        *,
        state_dir: str | os.PathLike[str],
        workspace: str | os.PathLike[str] | None = None,
        tools: Sequence[str] | str | None = None,
        session_id: str | None = None,
        timeout: float | None = None,
        budget: float | None = None,
        max_retries: int | None = None,
        effort: str | None = None,
    ) -> TurnResult:
        sid = validate_session_id(session_id) if session_id else str(uuid.uuid4())
        return self._run_turn(
            config,
            prompt,
            state_dir=state_dir,
            workspace=workspace,
            tools=tools,
            session_id=sid,
            operation="start",
            timeout=timeout,
            budget=budget,
            max_retries=max_retries,
            effort=effort,
            create_state=True,
        )

    def resume(
        self,
        config: ProviderConfig,
        session_id: str,
        prompt: str,
        *,
        state_dir: str | os.PathLike[str],
        workspace: str | os.PathLike[str] | None = None,
        tools: Sequence[str] | str | None = None,
        timeout: float | None = None,
        budget: float | None = None,
        max_retries: int | None = None,
        effort: str | None = None,
    ) -> TurnResult:
        return self._run_turn(
            config,
            prompt,
            state_dir=state_dir,
            workspace=workspace,
            tools=tools,
            session_id=validate_session_id(session_id),
            operation="resume",
            timeout=timeout,
            budget=budget,
            max_retries=max_retries,
            effort=effort,
            create_state=False,
        )

    def _run_turn(
        self,
        config: ProviderConfig,
        prompt: str,
        *,
        state_dir: str | os.PathLike[str],
        workspace: str | os.PathLike[str] | None,
        tools: Sequence[str] | str | None,
        session_id: str,
        operation: str,
        timeout: float | None,
        budget: float | None,
        max_retries: int | None,
        effort: str | None = None,
        create_state: bool,
    ) -> TurnResult:
        prompt = validate_prompt(prompt)
        if effort is not None and (
            not isinstance(effort, str)
            or effort not in {"minimal", "low", "medium", "high", "xhigh", "max", "ultra"}
        ):
            raise EngineError("INVALID_ARGUMENT", "effort is invalid")
        granted_tools = validate_tools(tools)
        effective_timeout = _validate_number(timeout, "timeout", default=self.timeout)
        effective_budget = _validate_number(budget, "budget", default=self.budget)
        if max_retries is None:
            effective_retries = self.max_retries
        elif isinstance(max_retries, bool) or not isinstance(max_retries, int) or not 0 <= max_retries <= 10:
            raise EngineError("INVALID_ARGUMENT", "max_retries must be an integer between 0 and 10")
        else:
            effective_retries = max_retries

        binary = _binary_path(self.binary, require_native=not self._injected_runner)
        pinned_state = pin_route(config, state_dir, create=create_state)
        workspace_path = _validate_workspace(workspace, pinned_state)
        env = build_isolated_env(config, pinned_state)
        env["CLAUDE_CODE_MAX_RETRIES"] = str(effective_retries)
        args = _build_args(
            config,
            session_id,
            granted_tools,
            effective_budget,
            resume=operation == "resume",
            effort=effort,
        )
        run = self.runner([binary, *args], env, workspace_path, effective_timeout, prompt)
        events, result = _parse_stream(run.stdout)
        combined = "\n".join([run.stdout, run.stderr])
        endpoint_origins = [config.base_url]

        if run.timed_out:
            raise EngineError(
                "TIMEOUT",
                f"native Claude Code exceeded {effective_timeout:g}s",
                retryable=True,
                detail=summarize_failure(combined, [config.credential], endpoint_origins=endpoint_origins),
                session_id=session_id if operation == "resume" else None,
            )
        if run.returncode is None:
            raise EngineError(
                "ENGINE_MISSING",
                "native Claude Code could not be started",
                detail=summarize_failure(combined, [config.credential], endpoint_origins=endpoint_origins),
                session_id=session_id if operation == "resume" else None,
            )

        if not isinstance(result, dict):
            if run.returncode != 0:
                raise self._error_from_text(
                    combined, config, operation, session_id, result=None
                )
            raise EngineError(
                "ENGINE_PROTOCOL_ERROR",
                "native Claude Code produced no result event",
                detail=summarize_failure(combined, [config.credential], endpoint_origins=endpoint_origins),
                session_id=session_id if operation == "resume" else None,
            )

        if result.get("is_error") or run.returncode != 0:
            text = "\n".join([str(result.get("result") or ""), combined])
            raise self._error_from_text(text, config, operation, session_id, result=result)

        returned_session = str(result.get("session_id") or "")
        if returned_session != session_id:
            raise EngineError(
                "SESSION_ID_MISMATCH",
                "native session id does not match the requested session",
                detail=f"requested {session_id}, reported {returned_session or '<missing>'}",
                session_id=returned_session or session_id,
            )

        keys = _model_keys(result)
        identity = model_identity(config.model, keys)
        if not keys and self.require_model_identity:
            raise EngineError(
                "MODEL_IDENTITY_MISSING",
                "native CLI did not report a model identity for this turn",
                session_id=session_id,
            )
        allowed_matches = {"exact"} if config.model_match == "exact" else {"exact", "base"}
        if identity["match"] not in allowed_matches:
            raise EngineError(
                "MODEL_MISMATCH",
                "native CLI reported a different model than the exact pinned route",
                detail=summarize_failure(
                    json.dumps(identity, ensure_ascii=False),
                    [config.credential],
                    endpoint_origins=endpoint_origins,
                ),
                session_id=session_id,
            )

        denials = result.get("permission_denials") or []
        if denials:
            raise EngineError(
                "TOOL_DENIED",
                "one or more requested tool actions were denied",
                detail=f"{len(denials)} permission denial(s)",
                session_id=session_id,
            )

        tool_calls: list[dict[str, str]] = []
        for block in _assistant_tool_uses(events)[:100]:
            name = str(block.get("name") or "")
            if not name or name in INTERNAL_PLACEHOLDER_TOOLS:
                continue
            entry = {"name": name}
            inputs = block.get("input")
            if name == "Write" and isinstance(inputs, dict) and isinstance(inputs.get("file_path"), str):
                entry["filePath"] = redact(
                    inputs["file_path"],
                    [config.credential],
                    endpoint_origins=endpoint_origins,
                )
            tool_calls.append(entry)

        transcript = _find_transcript(env["CLAUDE_CONFIG_DIR"], session_id)
        if operation == "resume" and transcript is None:
            raise EngineError(
                "SESSION_NOT_FOUND",
                "native session transcript was not found after resume",
                session_id=session_id,
            )
        transcript_sha = None
        if transcript is not None:
            try:
                transcript_sha = hashlib.sha256(transcript.read_bytes()).hexdigest()
            except OSError:
                transcript_sha = None

        artifacts_scanned, occurrences, hit_files = scan_state_artifacts(
            pinned_state, config, session_id=session_id
        )
        if occurrences:
            raise EngineError(
                "CREDENTIAL_IN_ARTIFACT",
                "the configured credential was found in generated state artifacts",
                detail=(
                    f"{occurrences} occurrence(s) in {len(hit_files)} file(s); "
                    "contents were not logged"
                ),
                session_id=session_id,
            )

        text = redact(
            str(result.get("result") or ""),
            [config.credential],
            endpoint_origins=endpoint_origins,
        )
        cost = result.get("total_cost_usd")
        return TurnResult(
            operation=operation,
            session_id=session_id,
            text=text,
            model_identity=identity,
            num_turns=result.get("num_turns") if isinstance(result.get("num_turns"), int) else None,
            cost_usd=float(cost) if isinstance(cost, (int, float)) else None,
            duration_ms=run.duration_ms,
            tool_calls=tuple(tool_calls),
            transcript_found=transcript is not None,
            transcript_sha256=transcript_sha,
            artifacts_scanned=artifacts_scanned,
            credential_occurrences=occurrences,
            usage=_usage_payload(result),
        )

    def _error_from_text(
        self,
        text: str,
        config: ProviderConfig,
        operation: str,
        session_id: str,
        *,
        result: Mapping[str, Any] | None,
    ) -> EngineError:
        classification = classify_failure(text)
        if operation == "resume" and _looks_like_session_not_found(text):
            code = "SESSION_NOT_FOUND"
            message = "native session could not be resumed"
        else:
            code = _failure_code(classification["category"])
            message = {
                "AUTH_REJECTED": "provider rejected the configured credential",
                "MODEL_UNAVAILABLE": "configured model is unavailable at the provider",
                "PROVIDER_UNREACHABLE": "provider endpoint is unreachable",
                "PROVIDER_UNAVAILABLE": "provider is temporarily unavailable",
                "RATE_LIMITED": "provider rate limit reached",
                "INVALID_REQUEST": "provider rejected the request",
                "BUDGET_EXCEEDED": "native CLI budget was exhausted",
            }.get(code, "native Claude Code failed")
        reported_session = None
        if isinstance(result, Mapping):
            reported_session = result.get("session_id")
        return EngineError(
            code,
            message,
            status=classification["status"],
            retryable=bool(classification["retryable"]),
            detail=summarize_failure(text, [config.credential], endpoint_origins=[config.base_url]),
            session_id=str(reported_session or (session_id if operation == "resume" else "")) or None,
        )
