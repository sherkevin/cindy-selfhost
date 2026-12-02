"""Credential-free operator launch record for start/restart.

The record lives next to the native runtime state (``launch.json``, mode
``0600``) and contains only the profile id, pinned model, model-match mode,
session id and timestamps.  It never contains a credential, endpoint or prompt
text, so it is safe to keep on disk for an operator restart and safe to show in
status output.

Route pinning remains the engine's responsibility (``route.json``); this record
adds the profile identity and the session id needed to restart without asking
the operator to remember a session UUID.
"""

from __future__ import annotations

import json
import os
import re
import stat
import time
from pathlib import Path
from typing import Any

try:  # package import and direct script import
    from .native_claude import EngineError, _validate_state_dir, validate_session_id
except ImportError:  # pragma: no cover - direct script execution
    from native_claude import (  # type: ignore[no-redef]
        EngineError,
        _validate_state_dir,
        validate_session_id,
    )

LAUNCH_SCHEMA_VERSION = 1
LAUNCH_FILENAME = "launch.json"
MAX_LAUNCH_BYTES = 32_768
PROFILE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def launch_record_path(state_dir: str | os.PathLike[str]) -> Path:
    return Path(state_dir).expanduser() / LAUNCH_FILENAME


def _invalid(message: str) -> EngineError:
    return EngineError("LAUNCH_STATE_INVALID", message)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def read_launch_record(
    state_dir: str | os.PathLike[str],
) -> dict[str, Any] | None:
    """Read and validate the record; ``None`` when no launch has happened."""
    path = launch_record_path(state_dir)
    if not path.exists():
        return None
    if path.is_symlink():
        raise _invalid("operator launch record must not be a symlink")
    try:
        info = path.stat()
    except OSError as exc:
        raise _invalid(f"cannot stat operator launch record: {exc.strerror or exc}") from None
    if not stat.S_ISREG(info.st_mode):
        raise _invalid("operator launch record is not a regular file")
    if info.st_size > MAX_LAUNCH_BYTES:
        raise _invalid("operator launch record is too large")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise _invalid("operator launch record must be private (chmod 600)")
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise _invalid("operator launch record is unreadable") from None
    if not isinstance(document, dict):
        raise _invalid("operator launch record must be a JSON object")
    if document.get("schemaVersion") != LAUNCH_SCHEMA_VERSION:
        raise _invalid("operator launch record has an unsupported schemaVersion")

    profile_id = document.get("profileId")
    if not isinstance(profile_id, str) or not PROFILE_ID_RE.fullmatch(profile_id):
        raise _invalid("operator launch record has an invalid profileId")
    model = document.get("model")
    if not isinstance(model, str) or not model.strip():
        raise _invalid("operator launch record has an invalid model")
    model_match = document.get("modelMatch", "exact")
    if model_match not in {"exact", "base"}:
        raise _invalid("operator launch record has an invalid modelMatch")
    session_id = document.get("sessionId")
    try:
        validate_session_id(session_id)
    except EngineError:
        raise _invalid("operator launch record has an invalid sessionId") from None
    operation_count = document.get("operationCount")
    if isinstance(operation_count, bool) or not isinstance(operation_count, int) or operation_count < 1:
        raise _invalid("operator launch record has an invalid operationCount")
    for key in ("createdAt", "updatedAt", "lastOperation"):
        if not isinstance(document.get(key), str) or not document[key].strip():
            raise _invalid(f"operator launch record has an invalid {key}")
    return document


def write_launch_record(
    state_dir: str | os.PathLike[str],
    record: dict[str, Any],
) -> Path:
    """Atomically write a validated, credential-free launch record."""
    directory = _validate_state_dir(state_dir, create=True)
    path = directory / LAUNCH_FILENAME
    if path.exists() and path.is_symlink():
        raise _invalid("operator launch record must not be a symlink")
    payload = json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if len(payload.encode("utf-8")) > MAX_LAUNCH_BYTES:
        raise _invalid("operator launch record is too large")
    temporary = directory / f".{LAUNCH_FILENAME}.{os.getpid()}.tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(descriptor, payload.encode("utf-8"))
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    try:
        os.replace(temporary, path)
    except OSError:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise
    os.chmod(path, 0o600)
    return path


def new_launch_record(
    *,
    profile_id: str,
    model: str,
    model_match: str,
    session_id: str,
    operation: str,
    now: str | None = None,
) -> dict[str, Any]:
    timestamp = now or _now()
    return {
        "schemaVersion": LAUNCH_SCHEMA_VERSION,
        "profileId": profile_id,
        "model": model,
        "modelMatch": model_match,
        "sessionId": session_id,
        "operationCount": 1,
        "lastOperation": operation,
        "createdAt": timestamp,
        "updatedAt": timestamp,
    }


def updated_launch_record(
    record: dict[str, Any],
    *,
    operation: str,
    now: str | None = None,
) -> dict[str, Any]:
    updated = dict(record)
    updated["operationCount"] = int(record["operationCount"]) + 1
    updated["lastOperation"] = operation
    updated["updatedAt"] = now or _now()
    return updated
