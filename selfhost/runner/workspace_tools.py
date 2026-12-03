"""A task-local file tool for the M01 Claude execution entry.

The runner exposes only one fixed artifact file through the same native MCP
tool protocol already used by the project delivery feature.  The tool never
accepts a path outside its per-session directory and never executes commands.
"""
from __future__ import annotations
import hashlib
import os
import re
from pathlib import Path
from typing import Any

from project_tools import project_tools

ARTIFACT = "artifact.md"
MAX_TEXT = 32768
_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,39}\.md$")
_STATE: dict[Path, int] = {}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read(store: Path) -> tuple[str | None, str | None]:
    path = store / ARTIFACT
    if not path.is_file() or path.is_symlink():
        return None, None
    text = path.read_text(encoding="utf-8")
    return text, _sha(text)


def invoke(tool: str, arguments: dict[str, Any], operation: str, *, store: Path) -> dict[str, Any]:
    store = Path(store)
    store.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(store, 0o700)
    if tool == "list_files":
        text, sha = _read(store)
        return {"files": [{"name": ARTIFACT, "writable": True, "exists": text is not None,
                           "sha256": sha}]}
    if tool == "check_delivery":
        text, sha = _read(store)
        return {"ok": text is not None and bool(text.strip()), "files": {ARTIFACT: sha}}
    name = arguments.get("name")
    if name != ARTIFACT or not _NAME_RE.fullmatch(str(name)):
        raise ValueError("FILE_NOT_ALLOWED")
    if tool == "read_file":
        text, sha = _read(store)
        return {"name": ARTIFACT, "text": text, "sha256": sha, "exists": text is not None}
    if tool == "write_file":
        text = arguments.get("text")
        if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_TEXT:
            raise ValueError("FILE_TEXT_INVALID")
        previous = arguments.get("previousSha256")
        current, current_sha = _read(store)
        if previous is not None and previous != current_sha:
            raise ValueError("FILE_REVISION_CONFLICT")
        if previous is None and current is not None:
            raise ValueError("FILE_ALREADY_EXISTS")
        path = store / ARTIFACT
        temporary = store / (".artifact." + operation + ".tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(text)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            os.chmod(path, 0o600)
        finally:
            temporary.unlink(missing_ok=True)
        return {"name": ARTIFACT, "sha256": _sha(text), "bytes": len(text.encode("utf-8")),
                "created": current is None}
    raise ValueError("TOOL_NOT_ALLOWED")


def workspace_tools(lane: Path):
    store = Path(lane) / "m01-artifact"
    store.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(store, 0o700)
    return project_tools(Path(lane), lambda tool, arguments, operation: invoke(
        tool, arguments, operation, store=store))
