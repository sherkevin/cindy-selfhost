"""Stable models-only service used by the preview agent/task UI.

The service is deliberately small:

* ``list`` / ``show`` return credential-free metadata (safe for JSON transport).
* ``resolve`` returns the credential-free selection description for one profile
  and validates that the requested model is allowed.
* ``start`` / ``resume`` run the native Claude Code CLI through
  :class:`~selfhost.models.native_claude.NativeClaudeEngine`.

The credential is read server-side from a private profile/environment and never
appears in a request payload, command line, result or error.  The contract is
versioned by ``INTERFACE_VERSION`` and documented in ``INTERFACE.zh-CN.md``.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

try:  # package import and direct script import
    from .model_config import (
        ConfigError,
        ProviderConfig,
        default_config_dir,
        list_profiles,
        load_profile,
        load_profile_metadata,
    )
    from .launch_state import (
        new_launch_record,
        read_launch_record,
        updated_launch_record,
        write_launch_record,
    )
    from .native_claude import (
        EngineError,
        NativeClaudeEngine,
        TurnResult,
        validate_session_id,
    )
except ImportError:  # pragma: no cover - direct script execution
    from model_config import (  # type: ignore[no-redef]
        ConfigError,
        ProviderConfig,
        default_config_dir,
        list_profiles,
        load_profile,
        load_profile_metadata,
    )
    from launch_state import (  # type: ignore[no-redef]
        new_launch_record,
        read_launch_record,
        updated_launch_record,
        write_launch_record,
    )
    from native_claude import (  # type: ignore[no-redef]
        EngineError,
        NativeClaudeEngine,
        TurnResult,
        validate_session_id,
    )

INTERFACE_VERSION = 1
SCHEMA_VERSION = 1


class ModelService:
    def __init__(
        self,
        config_dir: str | os.PathLike[str] | None = None,
        *,
        binary: str | None = None,
        engine: NativeClaudeEngine | None = None,
        environ: Mapping[str, str] | None = None,
        timeout: float | None = None,
        budget: float | None = None,
    ) -> None:
        self.config_dir = Path(config_dir).expanduser() if config_dir is not None else default_config_dir()
        self.environ = os.environ if environ is None else environ
        if engine is not None:
            self.engine = engine
        else:
            engine_kwargs: dict[str, Any] = {"binary": binary}
            if timeout is not None:
                engine_kwargs["timeout"] = timeout
            if budget is not None:
                engine_kwargs["budget"] = budget
            self.engine = NativeClaudeEngine(**engine_kwargs)

    def list(self) -> dict[str, Any]:
        profiles, errors = list_profiles(self.config_dir)
        return {
            "schemaVersion": SCHEMA_VERSION,
            "interfaceVersion": INTERFACE_VERSION,
            "ok": True,
            "profiles": [profile.describe() for profile in profiles],
            "errors": errors,
        }

    def show(self, profile_id: str) -> dict[str, Any]:
        metadata = load_profile_metadata(self.config_dir, profile_id)
        return {
            "schemaVersion": SCHEMA_VERSION,
            "interfaceVersion": INTERFACE_VERSION,
            "ok": True,
            "profile": metadata.describe(),
        }

    def resolve(self, profile_id: str, model: str | None = None) -> dict[str, Any]:
        metadata = load_profile_metadata(self.config_dir, profile_id)
        config = load_profile(
            self.config_dir, profile_id, model=model, environ=self.environ
        )
        return {
            "schemaVersion": SCHEMA_VERSION,
            "interfaceVersion": INTERFACE_VERSION,
            "ok": True,
            "profile": metadata.describe(),
            "selection": config.describe(),
        }

    def start(
        self,
        profile_id: str,
        prompt: str,
        *,
        state_dir: str | os.PathLike[str],
        workspace: str | os.PathLike[str] | None = None,
        tools: Sequence[str] | str | None = None,
        model: str | None = None,
        session_id: str | None = None,
        timeout: float | None = None,
        budget: float | None = None,
        max_retries: int | None = None,
        effort: str | None = None,
    ) -> dict[str, Any]:
        metadata = load_profile_metadata(self.config_dir, profile_id)
        config = load_profile(self.config_dir, profile_id, model=model, environ=self.environ)
        result = self.engine.start(
            config,
            prompt,
            state_dir=state_dir,
            workspace=workspace,
            tools=tools,
            session_id=session_id,
            timeout=timeout,
            budget=budget,
            max_retries=max_retries,
            effort=effort,
        )
        return self._result(metadata, config, result, state_dir, effort=effort)

    def resume(
        self,
        profile_id: str,
        session_id: str,
        prompt: str,
        *,
        state_dir: str | os.PathLike[str],
        workspace: str | os.PathLike[str] | None = None,
        tools: Sequence[str] | str | None = None,
        model: str | None = None,
        timeout: float | None = None,
        budget: float | None = None,
        max_retries: int | None = None,
        effort: str | None = None,
    ) -> dict[str, Any]:
        validate_session_id(session_id)
        metadata = load_profile_metadata(self.config_dir, profile_id)
        config = load_profile(self.config_dir, profile_id, model=model, environ=self.environ)
        result = self.engine.resume(
            config,
            session_id,
            prompt,
            state_dir=state_dir,
            workspace=workspace,
            tools=tools,
            timeout=timeout,
            budget=budget,
            max_retries=max_retries,
            effort=effort,
        )
        return self._result(metadata, config, result, state_dir, effort=effort)

    def launch(
        self,
        profile_id: str,
        prompt: str,
        *,
        state_dir: str | os.PathLike[str],
        workspace: str | os.PathLike[str] | None = None,
        tools: Sequence[str] | str | None = None,
        model: str | None = None,
        timeout: float | None = None,
        budget: float | None = None,
        max_retries: int | None = None,
        effort: str | None = None,
    ) -> dict[str, Any]:
        """Start a new operator session and persist a restart record."""
        existing = read_launch_record(state_dir)
        if existing is not None:
            raise EngineError(
                "LAUNCH_STATE_EXISTS",
                "state directory already has a launch record; use restart or a fresh state directory",
            )
        metadata = load_profile_metadata(self.config_dir, profile_id)
        config = load_profile(self.config_dir, profile_id, model=model, environ=self.environ)
        result = self.engine.start(
            config,
            prompt,
            state_dir=state_dir,
            workspace=workspace,
            tools=tools,
            timeout=timeout,
            budget=budget,
            max_retries=max_retries,
            effort=effort,
        )
        record = new_launch_record(
            profile_id=metadata.id,
            model=config.model,
            model_match=config.model_match,
            session_id=result.session_id,
            operation="launch",
        )
        write_launch_record(state_dir, record)
        return self._result(metadata, config, result, state_dir, launch=record, effort=effort)

    def restart(
        self,
        profile_id: str,
        prompt: str,
        *,
        state_dir: str | os.PathLike[str],
        workspace: str | os.PathLike[str] | None = None,
        tools: Sequence[str] | str | None = None,
        model: str | None = None,
        timeout: float | None = None,
        budget: float | None = None,
        max_retries: int | None = None,
        effort: str | None = None,
    ) -> dict[str, Any]:
        """Resume the recorded session after an operator/process restart."""
        record = read_launch_record(state_dir)
        if record is None:
            raise EngineError(
                "LAUNCH_STATE_MISSING",
                "state directory has no operator launch record; use launch first",
            )
        metadata = load_profile_metadata(self.config_dir, profile_id)
        config = load_profile(self.config_dir, profile_id, model=model, environ=self.environ)
        if record.get("profileId") != metadata.id:
            raise EngineError(
                "LAUNCH_PROFILE_MISMATCH",
                "launch record belongs to a different profile",
            )
        if record.get("model") != config.model or record.get("modelMatch", "exact") != config.model_match:
            raise EngineError(
                "LAUNCH_MODEL_MISMATCH",
                "launch record is pinned to a different model",
            )
        result = self.engine.resume(
            config,
            str(record["sessionId"]),
            prompt,
            state_dir=state_dir,
            workspace=workspace,
            tools=tools,
            timeout=timeout,
            budget=budget,
            max_retries=max_retries,
            effort=effort,
        )
        updated = updated_launch_record(record, operation="restart")
        write_launch_record(state_dir, updated)
        return self._result(metadata, config, result, state_dir, launch=updated, effort=effort)

    @staticmethod
    def _result(
        metadata: Any,
        config: ProviderConfig,
        result: TurnResult,
        state_dir: str | os.PathLike[str],
        *,
        launch: dict[str, Any] | None = None,
        effort: str | None = None,
    ) -> dict[str, Any]:
        payload = {
            "schemaVersion": SCHEMA_VERSION,
            "interfaceVersion": INTERFACE_VERSION,
            "ok": True,
            "profile": metadata.describe(),
            "selection": config.describe(),
            "stateDir": str(Path(state_dir).expanduser()),
            "effort": effort,
            "result": result.as_dict(),
            "finishedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        if launch is not None:
            payload["launch"] = launch
        return payload


def engine_error_payload(error: EngineError) -> dict[str, Any]:
    return {
        "schemaVersion": SCHEMA_VERSION,
        "interfaceVersion": INTERFACE_VERSION,
        "ok": False,
        "error": error.as_dict(),
    }


def config_error_payload(error: ConfigError) -> dict[str, Any]:
    return {
        "schemaVersion": SCHEMA_VERSION,
        "interfaceVersion": INTERFACE_VERSION,
        "ok": False,
        "error": error.as_dict(),
    }
