"""Explicit model groups with explainable source selection (M02 minimal).

The full upstream implementation lives in
``apps/desktop/src/main/model-groups`` and is driven by a desktop scheduler,
provider catalog, account pools and usage windows.  This selfhost module is a
deliberately small, scheduler-free subset:

* user-declared groups only; each group explicitly lists its allowed sources
  (engine/provider/model/effort) and does not expand or discover new members;
* the only strategy is ``order``: the first usable allowed source, with the
  current source kept while it remains usable (prompt-cache friendliness);
* quota exhaustion is supplied as an explicit synthetic/usage input.  With
  ``autoSwitch: true`` the group may move to another allowed source;
  otherwise it only returns a switch offer.  There is never a fallback to a
  model/provider outside the group or to a default paid model;
* every committed turn records the reason, source and model in a private state
  file; event ids make repeated deliveries idempotent across restarts;
* validation rejects missing configuration, missing credentials, unknown
  models, unsupported efforts/strategies and switch targets outside the group.

Local source availability is checked with the existing M04 loopback discovery
service (``GET /v1/models`` only).  No model inference, provider request,
credential value, LAN scan or default fallback is performed here.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

try:  # package import and direct script import
    from .local_models import (
        LocalModelError,
        LocalModelService,
        LocalModelSnapshot,
        load_local_config,
        snapshot_file_lock,
        write_private_json_atomic,
    )
    from .model_metadata import EFFORTS, MODEL_ID_RE
except ImportError:  # pragma: no cover - direct script execution
    from local_models import (  # type: ignore[no-redef]
        LocalModelError,
        LocalModelService,
        LocalModelSnapshot,
        load_local_config,
        snapshot_file_lock,
        write_private_json_atomic,
    )
    from model_metadata import EFFORTS, MODEL_ID_RE  # type: ignore[no-redef]

GROUP_SCHEMA_VERSION = 1
GROUP_STATE_SCHEMA_VERSION = 1
GROUP_INTERFACE_VERSION = 1
MAX_CONFIG_BYTES = 262_144
MAX_STATE_BYTES = 1_048_576
# Read tolerance for states written by the previous unbounded writer.  On the
# next committed turn the writer compacts to MAX_STATE_BYTES or fails closed.
MAX_STATE_READ_BYTES = 8 * 1_048_576
MAX_GROUPS = 8
MAX_SOURCES = 8
MAX_SESSIONS = 100
MAX_DECISIONS = 50
MAX_EVENTS = 256
MAX_SETTLED_EVENTS = 4096
MAX_OFFERS = 16
MAX_FIELD = 256
ENGINES = frozenset({"claude-code", "codex", "pi"})
STRATEGIES = frozenset({"order"})
EFFORT_SET = frozenset(EFFORTS)
GROUP_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
EVENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
OFFER_ID_RE = re.compile(r"^[a-f0-9]{16,64}$")
_EDIT_UNSET = object()


class GroupError(Exception):
    """Structured, display-safe model-group error (no credentials or message text)."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        category: str = "config_invalid",
        detail: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.category = category
        self.detail = detail

    def as_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "code": self.code,
            "message": str(self),
            "category": self.category,
            "detail": self.detail,
            "retryable": False,
        }
        return result


@dataclass(frozen=True)
class GroupSource:
    id: str
    engine: str
    provider_id: str
    local_endpoint_id: str
    model: str
    effort: str | None = None
    efforts: tuple[str, ...] = tuple(EFFORTS)
    credential_env: str | None = None
    off: bool = False

    def allows_effort(self, effort: str | None) -> bool:
        return effort is None or effort in self.efforts

    def describe(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "engine": self.engine,
            "providerId": self.provider_id,
            "localEndpointId": self.local_endpoint_id,
            "model": self.model,
            "effort": self.effort,
            "efforts": list(self.efforts),
            "credentialEnv": self.credential_env,
            "off": self.off,
        }


@dataclass(frozen=True)
class ModelGroup:
    id: str
    name: str
    strategy: str
    auto_switch: bool
    effort: str | None
    sources: tuple[GroupSource, ...]

    def source(self, source_id: str) -> GroupSource | None:
        return next((source for source in self.sources if source.id == source_id), None)

    def describe(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "strategy": self.strategy,
            "autoSwitch": self.auto_switch,
            "effort": self.effort,
            "sources": [source.describe() for source in self.sources],
        }


@dataclass(frozen=True)
class GroupConfig:
    groups: tuple[ModelGroup, ...]
    local_endpoints: tuple[Any, ...]
    local_config_path: str

    def group(self, group_id: str) -> ModelGroup:
        for group in self.groups:
            if group.id == group_id:
                return group
        raise GroupError("GROUP_NOT_FOUND", "model group does not exist", category="config_invalid")


@dataclass(frozen=True)
class QuotaStatus:
    state: str = "available"  # available | exhausted | unknown
    reset_at_ms: int | None = None

    def usable_at(self, now_ms: int) -> bool:
        if self.state != "exhausted":
            return True
        return self.reset_at_ms is not None and self.reset_at_ms <= now_ms


@dataclass(frozen=True)
class Credentials:
    present: frozenset[str] = frozenset()

    def has(self, env_name: str | None) -> bool:
        return env_name is None or env_name in self.present


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(now: datetime) -> str:
    return now.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _read_json(path: str | os.PathLike[str], label: str, max_bytes: int) -> Any:
    source = Path(path).expanduser()
    try:
        info = source.stat()
    except OSError as exc:
        raise GroupError(
            "GROUP_CONFIG_INVALID", f"cannot read {label}: {exc.strerror or exc}", category="config_invalid"
        ) from None
    if not source.is_file() or info.st_size > max_bytes:
        raise GroupError("GROUP_CONFIG_INVALID", f"{label} is not a bounded file", category="config_invalid")
    try:
        return json.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise GroupError("GROUP_CONFIG_INVALID", f"{label} is not valid JSON", category="config_invalid") from None


def _text(value: Any, limit: int = MAX_FIELD) -> bool:
    return isinstance(value, str) and 0 < len(value) <= limit and value.strip() == value and not re.search(
        r"[\x00-\x1f\x7f]", value
    )


SOURCE_FIELDS = frozenset(
    {"id", "engine", "providerId", "localEndpointId", "model", "effort", "efforts", "credentialEnv", "off"}
)
GROUP_FIELDS = frozenset({"id", "name", "strategy", "autoSwitch", "effort", "sources"})


def _parse_source(raw: Any, *, group_id: str) -> GroupSource:
    if not isinstance(raw, dict):
        raise GroupError("GROUP_CONFIG_INVALID", "group source must be an object", category="config_invalid")
    if set(raw) - SOURCE_FIELDS:
        raise GroupError("GROUP_CONFIG_INVALID", "group source has unsupported fields", category="config_invalid")
    source_id = raw.get("id")
    if not isinstance(source_id, str) or not GROUP_ID_RE.fullmatch(source_id):
        raise GroupError("GROUP_CONFIG_INVALID", "group source id is invalid", category="config_invalid")
    engine = raw.get("engine", "claude-code")
    if engine not in ENGINES:
        raise GroupError("GROUP_CONFIG_INVALID", "unsupported group source engine", category="config_invalid")
    provider_id = raw.get("providerId", raw.get("localEndpointId"))
    local_endpoint_id = raw.get("localEndpointId")
    if not isinstance(local_endpoint_id, str) or not local_endpoint_id:
        raise GroupError("GROUP_CONFIG_INVALID", "source localEndpointId is missing", category="config_invalid")
    if not isinstance(provider_id, str) or not _text(provider_id):
        raise GroupError("GROUP_CONFIG_INVALID", "source providerId is invalid", category="config_invalid")
    model = raw.get("model")
    if not isinstance(model, str) or not MODEL_ID_RE.fullmatch(model):
        raise GroupError("GROUP_CONFIG_INVALID", "source model is invalid", category="config_invalid")
    effort = raw.get("effort")
    if effort is not None and (not isinstance(effort, str) or effort not in EFFORT_SET):
        raise GroupError("GROUP_CONFIG_INVALID", "source effort is invalid", category="config_invalid")
    raw_efforts = raw.get("efforts")
    if raw_efforts is None:
        efforts = tuple(EFFORTS)
    else:
        if (
            not isinstance(raw_efforts, list)
            or len(raw_efforts) > len(EFFORTS)
            or any(not isinstance(item, str) or item not in EFFORT_SET for item in raw_efforts)
            or len(set(raw_efforts)) != len(raw_efforts)
        ):
            raise GroupError("GROUP_CONFIG_INVALID", "source efforts are invalid", category="config_invalid")
        efforts = tuple(raw_efforts)
    credential_env = raw.get("credentialEnv")
    if credential_env is not None and (
        not isinstance(credential_env, str) or not ENV_NAME_RE.fullmatch(credential_env)
    ):
        raise GroupError("GROUP_CONFIG_INVALID", "source credentialEnv is invalid", category="config_invalid")
    off = raw.get("off", False)
    if not isinstance(off, bool):
        raise GroupError("GROUP_CONFIG_INVALID", "source off flag must be boolean", category="config_invalid")
    return GroupSource(
        id=source_id,
        engine=str(engine),
        provider_id=provider_id,
        local_endpoint_id=local_endpoint_id,
        model=model,
        effort=effort,
        efforts=efforts,
        credential_env=credential_env,
        off=off,
    )


def _parse_group(raw: Any) -> ModelGroup:
    if not isinstance(raw, dict):
        raise GroupError("GROUP_CONFIG_INVALID", "group must be an object", category="config_invalid")
    if set(raw) - GROUP_FIELDS:
        raise GroupError("GROUP_CONFIG_INVALID", "group has unsupported fields", category="config_invalid")
    group_id = raw.get("id")
    if not isinstance(group_id, str) or not GROUP_ID_RE.fullmatch(group_id):
        raise GroupError("GROUP_CONFIG_INVALID", "group id is invalid", category="config_invalid")
    name = raw.get("name", group_id)
    if not isinstance(name, str) or not _text(name, 80):
        raise GroupError("GROUP_CONFIG_INVALID", "group name is invalid", category="config_invalid")
    strategy = raw.get("strategy", "order")
    if strategy not in STRATEGIES:
        raise GroupError("UNSUPPORTED_STRATEGY", "only the order strategy is supported", category="config_invalid")
    auto_switch = raw.get("autoSwitch", False)
    if not isinstance(auto_switch, bool):
        raise GroupError("GROUP_CONFIG_INVALID", "autoSwitch must be boolean", category="config_invalid")
    effort = raw.get("effort")
    if effort is not None and (not isinstance(effort, str) or effort not in EFFORT_SET):
        raise GroupError("GROUP_CONFIG_INVALID", "group effort is invalid", category="config_invalid")
    raw_sources = raw.get("sources")
    if not isinstance(raw_sources, list) or len(raw_sources) > MAX_SOURCES:
        raise GroupError("GROUP_CONFIG_INVALID", "group must list 0-8 sources", category="config_invalid")
    sources: list[GroupSource] = []
    seen: set[str] = set()
    for source_raw in raw_sources:
        source = _parse_source(source_raw, group_id=group_id)
        if source.id in seen:
            raise GroupError("GROUP_CONFIG_INVALID", "duplicate source id", category="config_invalid")
        seen.add(source.id)
        sources.append(source)
    return ModelGroup(
        id=group_id,
        name=name,
        strategy=strategy,
        auto_switch=auto_switch,
        effort=effort,
        sources=tuple(sources),
    )


def load_group_config(path: str | os.PathLike[str]) -> GroupConfig:
    source = Path(path).expanduser()
    document = _read_json(source, "model group config", MAX_CONFIG_BYTES)
    if not isinstance(document, dict) or document.get("schemaVersion") != GROUP_SCHEMA_VERSION:
        raise GroupError("GROUP_CONFIG_INVALID", "model group config must use schemaVersion 1", category="config_invalid")
    unknown = set(document) - {"schemaVersion", "localConfig", "groups"}
    if unknown:
        raise GroupError("GROUP_CONFIG_INVALID", "model group config has unsupported fields", category="config_invalid")
    local_config = document.get("localConfig")
    if not isinstance(local_config, str) or not _text(local_config, 2048):
        raise GroupError("GROUP_CONFIG_INVALID", "localConfig path is missing", category="config_invalid")
    local_path = Path(local_config).expanduser()
    if not local_path.is_absolute():
        local_path = (source.parent / local_path).resolve()
    try:
        endpoints = load_local_config(local_path)
    except LocalModelError as exc:
        raise GroupError(
            "GROUP_CONFIG_INVALID",
            "local endpoint config is invalid",
            category="config_invalid",
            detail=exc.category,
        ) from None
    endpoint_ids = {endpoint.id for endpoint in endpoints}
    raw_groups = document.get("groups")
    if not isinstance(raw_groups, list) or not 1 <= len(raw_groups) <= MAX_GROUPS:
        raise GroupError("GROUP_CONFIG_INVALID", "model group config must list 1-8 groups", category="config_invalid")
    groups: list[ModelGroup] = []
    seen_groups: set[str] = set()
    source_owners: dict[str, str] = {}
    for raw_group in raw_groups:
        group = _parse_group(raw_group)
        if not group.sources:
            raise GroupError(
                "GROUP_CONFIG_INVALID",
                "group must list at least 1 source before it is used",
                category="config_invalid",
                detail="add a source with source-set; an empty group is only an editing draft",
            )
        if group.id in seen_groups:
            raise GroupError("GROUP_CONFIG_INVALID", "duplicate group id", category="config_invalid")
        seen_groups.add(group.id)
        for source in group.sources:
            if source.local_endpoint_id not in endpoint_ids:
                raise GroupError("GROUP_CONFIG_INVALID", "source references an unknown local endpoint", category="config_invalid")
            if source.id in source_owners:
                raise GroupError(
                    "DUPLICATE_SOURCE_ID",
                    "source id is reused across groups; quota keys would be ambiguous",
                    category="config_invalid",
                    detail=(
                        "namespace source ids per group (for example alpha-primary and beta-primary) "
                        "and update the quota file keys to match"
                    ),
                )
            source_owners[source.id] = group.id
        groups.append(group)
    return GroupConfig(groups=tuple(groups), local_endpoints=tuple(endpoints), local_config_path=str(local_path))


def load_quota(path: str | os.PathLike[str] | None) -> dict[str, QuotaStatus]:
    if path is None:
        return {}
    document = _read_json(path, "group quota input", MAX_CONFIG_BYTES)
    if not isinstance(document, dict) or document.get("schemaVersion") != 1:
        raise GroupError("GROUP_QUOTA_INVALID", "quota input must use schemaVersion 1", category="config_invalid")
    raw_sources = document.get("sources")
    if not isinstance(raw_sources, dict):
        raise GroupError("GROUP_QUOTA_INVALID", "quota input must contain sources", category="config_invalid")
    result: dict[str, QuotaStatus] = {}
    for source_id, raw in raw_sources.items():
        if not isinstance(source_id, str) or ":" in source_id or len(source_id) > 64:
            raise GroupError("GROUP_QUOTA_INVALID", "quota source id is invalid", category="config_invalid")
        if not isinstance(raw, dict):
            raise GroupError("GROUP_QUOTA_INVALID", "quota row must be an object", category="config_invalid")
        state = raw.get("state", "unknown")
        if state not in {"available", "exhausted", "unknown"}:
            raise GroupError("GROUP_QUOTA_INVALID", "quota state is invalid", category="config_invalid")
        reset_at = raw.get("resetAtMs")
        if reset_at is not None and (
            isinstance(reset_at, bool) or not isinstance(reset_at, int) or reset_at < 0
        ):
            raise GroupError("GROUP_QUOTA_INVALID", "quota resetAtMs must be an integer", category="config_invalid")
        result[source_id] = QuotaStatus(state=state, reset_at_ms=reset_at)
    return result


def quota_document_path(path: str | os.PathLike[str]) -> Path:
    return Path(path).expanduser()


def _read_quota_document(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"schemaVersion": 1, "sources": {}}
    document = _read_json(path, "group quota input", MAX_CONFIG_BYTES)
    if not isinstance(document, dict) or document.get("schemaVersion") != 1:
        raise GroupError("GROUP_QUOTA_INVALID", "quota input must use schemaVersion 1", category="config_invalid")
    if not isinstance(document.get("sources"), dict):
        raise GroupError("GROUP_QUOTA_INVALID", "quota input must contain sources", category="config_invalid")
    return document


def _write_quota_document(path: Path, document: Mapping[str, Any]) -> None:
    encoded = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(encoded) > MAX_CONFIG_BYTES:
        raise GroupError(
            "GROUP_QUOTA_CAPACITY",
            "quota input exceeds the readable size budget",
            category="config_invalid",
        )
    write_private_json_atomic(path, document)


def rename_quota_source(
    path: str | os.PathLike[str],
    old_source_id: str,
    new_source_id: str,
    *,
    overwrite: bool = False,
) -> dict[str, Any]:
    for value in (old_source_id, new_source_id):
        if not isinstance(value, str) or not GROUP_ID_RE.fullmatch(value):
            raise GroupError("GROUP_QUOTA_INVALID", "quota source id is invalid", category="config_invalid")
    target = quota_document_path(path)
    with snapshot_file_lock(target):
        document = _read_quota_document(target)
        sources = document["sources"]
        if old_source_id not in sources:
            raise GroupError("GROUP_SOURCE_NOT_FOUND", "quota source does not exist", category="config_invalid")
        if old_source_id == new_source_id:
            return document
        if new_source_id in sources and not overwrite:
            raise GroupError("GROUP_QUOTA_EXISTS", "target quota source already exists", category="config_invalid")
        sources[new_source_id] = sources.pop(old_source_id)
        _write_quota_document(target, document)
        return document


def remove_quota_source(path: str | os.PathLike[str], source_id: str) -> dict[str, Any]:
    if not isinstance(source_id, str) or not GROUP_ID_RE.fullmatch(source_id):
        raise GroupError("GROUP_QUOTA_INVALID", "quota source id is invalid", category="config_invalid")
    target = quota_document_path(path)
    with snapshot_file_lock(target):
        document = _read_quota_document(target)
        sources = document["sources"]
        if source_id not in sources:
            raise GroupError("GROUP_SOURCE_NOT_FOUND", "quota source does not exist", category="config_invalid")
        sources.pop(source_id, None)
        _write_quota_document(target, document)
        return document


def migrate_source_ids(
    path: str | os.PathLike[str],
    renames: Sequence[tuple[str, str, str]],
    *,
    quota_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Atomically rename source ids, optionally migrating quota rows with them.

    This is the supported upgrade path for the legacy shared-source-id shape.
    The old config is read as a raw edit document (the unchanged legacy shape
    is intentionally invalid under load_group_config), every requested rename
    is applied in memory, the resulting whole document is validated, and only
    then are the files replaced.  When two old ids collapse into one legacy
    quota key, the old quota status is copied to every new id: an exhausted
    legacy row can therefore never silently become available.
    """
    if not renames:
        raise GroupError("GROUP_CONFIG_INVALID", "at least one source rename is required", category="config_invalid")
    target = Path(path).expanduser()
    quota_target = Path(quota_path).expanduser() if quota_path is not None else None
    if quota_target is not None and (quota_target.resolve() == target.resolve() or
            (quota_target.exists() and target.exists() and quota_target.samefile(target))):
        raise GroupError("GROUP_CONFIG_INVALID", "config and quota must be distinct files", category="config_invalid")
    normalized: list[tuple[str, str, str]] = []
    for group_id, old_id, new_id in renames:
        for value in (group_id, old_id, new_id):
            if not isinstance(value, str) or not GROUP_ID_RE.fullmatch(value):
                raise GroupError("GROUP_CONFIG_INVALID", "migration ids must be lowercase group/source ids", category="config_invalid")
        normalized.append((group_id, old_id, new_id))
    with snapshot_file_lock(target):
        document = _read_group_edit_document(target)
        groups = document["groups"]
        # A legacy id shared by several groups cannot be migrated one group at
        # a time: the surviving old id would keep the shared quota key alive
        # and the renamed group's exhausted status would be lost.  Require the
        # whole duplicate set in one atomic migration.
        occurrences: dict[str, list[tuple[str, str]]] = {}
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("id"), str):
                continue
            for source in group.get("sources", []):
                if isinstance(source, dict) and isinstance(source.get("id"), str):
                    occurrences.setdefault(source["id"], []).append((group["id"], source["id"]))
        supplied = {(group_id, old_id) for group_id, old_id, _ in normalized}
        for old_id, entries in occurrences.items():
            if len(entries) < 2:
                continue
            missing = [group_id for group_id, _ in entries if (group_id, old_id) not in supplied]
            if missing:
                raise GroupError(
                    "SOURCE_MIGRATION_INCOMPLETE",
                    "every group using a duplicated legacy source id must be migrated together",
                    category="config_invalid",
                    detail="missing rename for groups: " + ", ".join(sorted(set(missing))),
                )
        for group_id, old_id, new_id in normalized:
            group = next((item for item in groups if item.get("id") == group_id), None)
            if group is None:
                raise GroupError("GROUP_NOT_FOUND", "source migration group does not exist", category="config_invalid")
            raw_sources = group.get("sources")
            if not isinstance(raw_sources, list):
                raise GroupError("GROUP_CONFIG_INVALID", "source migration group has no source list", category="config_invalid")
            source = next((item for item in raw_sources if isinstance(item, dict) and item.get("id") == old_id), None)
            if source is None:
                raise GroupError("GROUP_SOURCE_NOT_FOUND", "source migration id does not exist in the group", category="config_invalid")
            source["id"] = new_id
        _validate_group_document(document, target)
        if quota_target is None:
            write_private_json_atomic(target, document)
            return {"config": document, "quota": None}
        with snapshot_file_lock(quota_target):
            previous_quota_exists = quota_target.exists()
            if previous_quota_exists:
                old_quota = _read_quota_document(quota_target)
            else:
                old_quota = {"schemaVersion": 1, "sources": {}}
            new_quota = copy.deepcopy(old_quota)
            quota_sources = new_quota["sources"]
            moved: dict[str, list[str]] = {}
            for _, old_id, new_id in normalized:
                if old_id not in quota_sources:
                    continue
                if new_id in quota_sources:
                    raise GroupError(
                        "GROUP_QUOTA_EXISTS",
                        "target quota source already exists; remove or rename it explicitly first",
                        category="config_invalid",
                    )
                quota_sources[new_id] = copy.deepcopy(quota_sources[old_id])
                moved.setdefault(old_id, []).append(new_id)
            for old_id in moved:
                quota_sources.pop(old_id, None)
            _write_quota_document(quota_target, new_quota)
            try:
                write_private_json_atomic(target, document)
            except Exception:
                if previous_quota_exists:
                    _write_quota_document(quota_target, old_quota)
                else:
                    quota_target.unlink(missing_ok=True)
                raise
            return {"config": document, "quota": new_quota, "movedQuotaRows": moved}


def mark_event_settled(
    state_path: str | os.PathLike[str],
    session_id: str,
    event_id: str,
    *,
    fingerprint: str | None = None,
) -> dict[str, Any]:
    """Explicit migration for an event that predates the settled ledger.

    The operator imports a known settled event id.  The default marker is the
    conservative ``legacy-settled`` value, so any replay of that id is answered
    without recording a second decision even though the original request
    fingerprint is unknown.
    """
    if not isinstance(session_id, str) or not SESSION_ID_RE.fullmatch(session_id):
        raise GroupError("SESSION_ID_INVALID", "session id is invalid", category="selection_invalid")
    if not isinstance(event_id, str) or not EVENT_ID_RE.fullmatch(event_id):
        raise GroupError("EVENT_ID_INVALID", "event id is invalid", category="selection_invalid")
    marker = fingerprint if fingerprint is not None else LEGACY_SETTLED_MARKER
    if not isinstance(marker, str) or not marker:
        raise GroupError("GROUP_STATE_INVALID", "settled marker is invalid", category="state_invalid")
    target = Path(state_path).expanduser()
    with snapshot_file_lock(target):
        state = _load_state(target)
        session = state["sessions"].get(session_id)
        if not isinstance(session, dict):
            raise GroupError("GROUP_STATE_INVALID", "session does not exist", category="state_invalid")
        settled = _session_settled(session)
        existing = settled.get(event_id)
        if existing is not None and existing != marker and existing != LEGACY_SETTLED_MARKER:
            raise GroupError("EVENT_CONFLICT", "event id already has a different settlement", category="selection_invalid")
        if event_id not in settled and len(settled) >= MAX_SETTLED_EVENTS:
            raise GroupError(
                "GROUP_STATE_CAPACITY",
                "session settled-event history is full",
                category="state_invalid",
            )
        settled[event_id] = existing or marker
        session["settled"] = settled
        _write_state(target, state, protected_session=session_id)
        return {
            "schemaVersion": GROUP_SCHEMA_VERSION,
            "interfaceVersion": GROUP_INTERFACE_VERSION,
            "ok": True,
            "sessionId": session_id,
            "eventId": event_id,
            "marker": settled[event_id],
        }


def load_credentials(path: str | os.PathLike[str] | None) -> Credentials:
    if path is None:
        return Credentials()
    document = _read_json(path, "group credential presence", MAX_CONFIG_BYTES)
    if not isinstance(document, dict) or document.get("schemaVersion") != 1:
        raise GroupError("GROUP_CREDENTIALS_INVALID", "credential presence must use schemaVersion 1", category="config_invalid")
    present = document.get("present")
    if (
        not isinstance(present, list)
        or len(present) > 64
        or any(not isinstance(item, str) or not ENV_NAME_RE.fullmatch(item) for item in present)
    ):
        raise GroupError("GROUP_CREDENTIALS_INVALID", "credential presence names are invalid", category="config_invalid")
    return Credentials(present=frozenset(present))


def _read_group_edit_document(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise GroupError("GROUP_CONFIG_INVALID", "model group config does not exist", category="config_invalid")
    document = _read_json(path, "model group config", MAX_CONFIG_BYTES)
    if not isinstance(document, dict) or document.get("schemaVersion") != GROUP_SCHEMA_VERSION:
        raise GroupError("GROUP_CONFIG_INVALID", "model group config must use schemaVersion 1", category="config_invalid")
    if set(document) - {"schemaVersion", "localConfig", "groups"}:
        raise GroupError("GROUP_CONFIG_INVALID", "model group config has unsupported fields", category="config_invalid")
    if not isinstance(document.get("localConfig"), str) or not _text(document["localConfig"], 2048):
        raise GroupError("GROUP_CONFIG_INVALID", "localConfig path is missing", category="config_invalid")
    groups = document.get("groups")
    if not isinstance(groups, list) or len(groups) > MAX_GROUPS:
        raise GroupError("GROUP_CONFIG_INVALID", "model group list is invalid", category="config_invalid")
    if any(not isinstance(group, dict) for group in groups):
        raise GroupError("GROUP_CONFIG_INVALID", "model group entry is invalid", category="config_invalid")
    return document


def _validate_group_document(document: Mapping[str, Any], target: Path) -> None:
    """Validate the whole edited document before an atomic replacement."""
    if not isinstance(document, dict) or document.get("schemaVersion") != GROUP_SCHEMA_VERSION:
        raise GroupError("GROUP_CONFIG_INVALID", "model group config must use schemaVersion 1", category="config_invalid")
    if set(document) - {"schemaVersion", "localConfig", "groups"}:
        raise GroupError("GROUP_CONFIG_INVALID", "model group config has unsupported fields", category="config_invalid")
    local_config = document.get("localConfig")
    if not isinstance(local_config, str) or not _text(local_config, 2048):
        raise GroupError("GROUP_CONFIG_INVALID", "localConfig path is missing", category="config_invalid")
    local_path = Path(local_config).expanduser()
    if not local_path.is_absolute():
        local_path = (target.parent / local_path).resolve()
    try:
        endpoints = load_local_config(local_path)
    except LocalModelError as exc:
        raise GroupError(
            "GROUP_CONFIG_INVALID", "local endpoint config is invalid",
            category="config_invalid", detail=exc.category,
        ) from None
    endpoint_ids = {endpoint.id for endpoint in endpoints}
    raw_groups = document.get("groups")
    if not isinstance(raw_groups, list) or len(raw_groups) > MAX_GROUPS:
        raise GroupError("GROUP_CONFIG_INVALID", "model group list is invalid", category="config_invalid")
    source_owners: dict[str, str] = {}
    for raw_group in raw_groups:
        group = _parse_group(raw_group)
        for source in group.sources:
            if source.local_endpoint_id not in endpoint_ids:
                raise GroupError("GROUP_CONFIG_INVALID", "source references an unknown local endpoint", category="config_invalid")
            if source.id in source_owners:
                raise GroupError(
                    "DUPLICATE_SOURCE_ID",
                    "source id is reused across groups; quota keys would be ambiguous",
                    category="config_invalid",
                    detail=(
                        "namespace source ids per group (for example alpha-primary and beta-primary) "
                        "and update the quota file keys to match"
                    ),
                )
            source_owners[source.id] = group.id
    encoded = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(encoded) > MAX_CONFIG_BYTES:
        raise GroupError(
            "GROUP_CONFIG_CAPACITY",
            "model group config exceeds the readable size budget",
            category="config_invalid",
            detail="remove unused groups/sources or shorten names before retrying",
        )


def _commit_group_edit(target: Path, document: Mapping[str, Any]) -> None:
    _validate_group_document(document, target)
    write_private_json_atomic(target, document)


def _write_group_edit_document(path: Path, document: Mapping[str, Any]) -> None:
    with snapshot_file_lock(path):
        _commit_group_edit(path, document)


def create_group_config(
    path: str | os.PathLike[str],
    local_config: str | os.PathLike[str],
    *,
    replace: bool = False,
) -> dict[str, Any]:
    target = Path(path).expanduser()
    if target.exists() and not replace:
        raise GroupError("GROUP_CONFIG_EXISTS", "model group config already exists", category="config_invalid")
    local_path = Path(local_config).expanduser().resolve()
    try:
        load_local_config(local_path)
    except LocalModelError as exc:
        raise GroupError(
            "GROUP_CONFIG_INVALID", "local endpoint config is invalid",
            category="config_invalid", detail=exc.category,
        ) from None
    document = {
        "schemaVersion": GROUP_SCHEMA_VERSION,
        "localConfig": str(local_path),
        "groups": [],
    }
    _write_group_edit_document(target, document)
    return document


def upsert_group(
    path: str | os.PathLike[str],
    group_id: str,
    *,
    name: str | None = None,
    effort: Any = _EDIT_UNSET,
    clear_effort: bool = False,
    auto_switch: Any = _EDIT_UNSET,
) -> dict[str, Any]:
    if not isinstance(group_id, str) or not GROUP_ID_RE.fullmatch(group_id):
        raise GroupError("GROUP_CONFIG_INVALID", "group id is invalid", category="config_invalid")
    target = Path(path).expanduser()
    with snapshot_file_lock(target):
        document = _read_group_edit_document(target)
        groups = document["groups"]
        index = next((i for i, group in enumerate(groups) if group.get("id") == group_id), None)
        if index is None:
            if len(groups) >= MAX_GROUPS:
                raise GroupError("GROUP_LIMIT", f"at most {MAX_GROUPS} model groups are supported", category="config_invalid")
            group: dict[str, Any] = {
                "id": group_id,
                "name": name or group_id,
                "strategy": "order",
                "autoSwitch": False,
                "sources": [],
            }
            groups.append(group)
        else:
            group = groups[index]
        if name is not None:
            if not _text(name, 80):
                raise GroupError("GROUP_CONFIG_INVALID", "group name is invalid", category="config_invalid")
            group["name"] = name
        if clear_effort:
            group.pop("effort", None)
        elif effort is not _EDIT_UNSET:
            if effort is not None and (not isinstance(effort, str) or effort not in EFFORT_SET):
                raise GroupError("GROUP_CONFIG_INVALID", "group effort is invalid", category="config_invalid")
            if effort is None:
                group.pop("effort", None)
            else:
                group["effort"] = effort
        if auto_switch is not _EDIT_UNSET:
            if not isinstance(auto_switch, bool):
                raise GroupError("GROUP_CONFIG_INVALID", "autoSwitch must be boolean", category="config_invalid")
            group["autoSwitch"] = auto_switch
        _commit_group_edit(target, document)
        return group


def upsert_source(
    path: str | os.PathLike[str],
    group_id: str,
    source_id: str,
    *,
    engine: str | None = None,
    provider_id: str | None = None,
    local_endpoint_id: str | None = None,
    model: str | None = None,
    effort: Any = _EDIT_UNSET,
    clear_effort: bool = False,
    efforts: Sequence[str] | None = None,
    credential_env: Any = _EDIT_UNSET,
    clear_credential: bool = False,
    off: bool | None = None,
) -> dict[str, Any]:
    if not isinstance(source_id, str) or not GROUP_ID_RE.fullmatch(source_id):
        raise GroupError("GROUP_CONFIG_INVALID", "group source id is invalid", category="config_invalid")
    target = Path(path).expanduser()
    with snapshot_file_lock(target):
        document = _read_group_edit_document(target)
        group = next((item for item in document["groups"] if item.get("id") == group_id), None)
        if group is None:
            raise GroupError("GROUP_NOT_FOUND", "model group does not exist", category="config_invalid")
        sources = group.get("sources")
        if not isinstance(sources, list):
            raise GroupError("GROUP_CONFIG_INVALID", "group sources are invalid", category="config_invalid")
        index = next((i for i, source in enumerate(sources) if source.get("id") == source_id), None)
        if index is None:
            if local_endpoint_id is None or model is None:
                raise GroupError("GROUP_CONFIG_INVALID", "new source needs localEndpointId and model", category="config_invalid")
            if len(sources) >= MAX_SOURCES:
                raise GroupError("GROUP_SOURCE_LIMIT", f"at most {MAX_SOURCES} sources are supported per group", category="config_invalid")
            source: dict[str, Any] = {"id": source_id}
            sources.append(source)
        else:
            source = dict(sources[index])
        if engine is not None:
            source["engine"] = engine
        source.setdefault("engine", "claude-code")
        if local_endpoint_id is not None:
            source["localEndpointId"] = local_endpoint_id
        if provider_id is not None:
            source["providerId"] = provider_id
        if model is not None:
            source["model"] = model
        if clear_effort:
            source.pop("effort", None)
        elif effort is not _EDIT_UNSET:
            if effort is None:
                source.pop("effort", None)
            else:
                if not isinstance(effort, str) or effort not in EFFORT_SET:
                    raise GroupError("GROUP_CONFIG_INVALID", "source effort is invalid", category="config_invalid")
                source["effort"] = effort
        if efforts is not None:
            if (
                not isinstance(efforts, (list, tuple))
                or any(not isinstance(item, str) or item not in EFFORT_SET for item in efforts)
                or len(set(efforts)) != len(efforts)
            ):
                raise GroupError("GROUP_CONFIG_INVALID", "source efforts are invalid", category="config_invalid")
            source["efforts"] = list(efforts)
        if clear_credential:
            source.pop("credentialEnv", None)
        elif credential_env is not _EDIT_UNSET:
            if credential_env is None:
                source.pop("credentialEnv", None)
            else:
                if not isinstance(credential_env, str) or not ENV_NAME_RE.fullmatch(credential_env):
                    raise GroupError("GROUP_CONFIG_INVALID", "source credentialEnv is invalid", category="config_invalid")
                source["credentialEnv"] = credential_env
        if off is not None:
            source["off"] = off
        parsed = _parse_source(source, group_id=group_id)
        for other_group in document["groups"]:
            if other_group.get("id") == group_id:
                continue
            other_sources = other_group.get("sources")
            if isinstance(other_sources, list) and any(
                isinstance(item, dict) and item.get("id") == source_id for item in other_sources
            ):
                raise GroupError(
                    "DUPLICATE_SOURCE_ID",
                    "source id is reused across groups; quota keys would be ambiguous",
                    category="config_invalid",
                    detail=(
                        "namespace source ids per group (for example alpha-primary and beta-primary) "
                        "and update the quota file keys to match"
                    ),
                )
        sources[index if index is not None else len(sources) - 1] = parsed.describe()
        _commit_group_edit(target, document)
        return sources[index if index is not None else len(sources) - 1]


def remove_source(
    path: str | os.PathLike[str],
    group_id: str,
    source_id: str,
) -> dict[str, Any]:
    target = Path(path).expanduser()
    with snapshot_file_lock(target):
        document = _read_group_edit_document(target)
        group = next((item for item in document["groups"] if item.get("id") == group_id), None)
        if group is None:
            raise GroupError("GROUP_NOT_FOUND", "model group does not exist", category="config_invalid")
        sources = group.get("sources")
        if not isinstance(sources, list):
            raise GroupError("GROUP_CONFIG_INVALID", "group sources are invalid", category="config_invalid")
        remaining = [source for source in sources if not (isinstance(source, dict) and source.get("id") == source_id)]
        if len(remaining) == len(sources):
            raise GroupError("GROUP_SOURCE_NOT_FOUND", "group source does not exist", category="config_invalid")
        if not remaining:
            raise GroupError(
                "GROUP_LAST_SOURCE",
                "cannot remove the last source from a group",
                category="config_invalid",
                detail="add another allowed source first, or remove the group explicitly",
            )
        group["sources"] = remaining
        _commit_group_edit(target, document)
        return group


def set_quota_file(
    path: str | os.PathLike[str],
    source_id: str,
    *,
    state: str,
    reset_at_ms: Any = _EDIT_UNSET,
) -> dict[str, Any]:
    if not isinstance(source_id, str) or not GROUP_ID_RE.fullmatch(source_id):
        raise GroupError("GROUP_QUOTA_INVALID", "quota source id is invalid", category="config_invalid")
    if state not in {"available", "exhausted", "unknown"}:
        raise GroupError("GROUP_QUOTA_INVALID", "quota state is invalid", category="config_invalid")
    target = Path(path).expanduser()
    with snapshot_file_lock(target):
        if target.exists():
            document = _read_json(target, "group quota input", MAX_CONFIG_BYTES)
            if not isinstance(document, dict) or document.get("schemaVersion") != 1:
                raise GroupError("GROUP_QUOTA_INVALID", "quota input must use schemaVersion 1", category="config_invalid")
            sources = document.get("sources")
            if not isinstance(sources, dict):
                raise GroupError("GROUP_QUOTA_INVALID", "quota input must contain sources", category="config_invalid")
        else:
            document = {"schemaVersion": 1, "sources": {}}
            sources = document["sources"]
        entry = dict(sources.get(source_id, {}))
        entry["state"] = state
        if reset_at_ms is _EDIT_UNSET:
            pass
        elif reset_at_ms is None:
            entry.pop("resetAtMs", None)
        else:
            if isinstance(reset_at_ms, bool) or not isinstance(reset_at_ms, int) or reset_at_ms < 0:
                raise GroupError("GROUP_QUOTA_INVALID", "resetAtMs must be an integer", category="config_invalid")
            entry["resetAtMs"] = reset_at_ms
        sources[source_id] = entry
        encoded = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if len(encoded) > MAX_CONFIG_BYTES:
            raise GroupError(
                "GROUP_QUOTA_CAPACITY",
                "quota input exceeds the readable size budget",
                category="config_invalid",
                detail="remove stale quota rows before adding more",
            )
        write_private_json_atomic(target, document)
        return document


def set_credentials_file(path: str | os.PathLike[str], present: Iterable[str]) -> dict[str, Any]:
    names = sorted(set(present))
    if len(names) > 64 or any(not isinstance(name, str) or not ENV_NAME_RE.fullmatch(name) for name in names):
        raise GroupError("GROUP_CREDENTIALS_INVALID", "credential presence names are invalid", category="config_invalid")
    target = Path(path).expanduser()
    document = {"schemaVersion": 1, "present": names}
    with snapshot_file_lock(target):
        write_private_json_atomic(target, document)
    return document


def validate_group_config(path: str | os.PathLike[str]) -> dict[str, Any]:
    config = load_group_config(path)
    return {
        "schemaVersion": GROUP_SCHEMA_VERSION,
        "interfaceVersion": GROUP_INTERFACE_VERSION,
        "ok": True,
        "groups": [group.describe() for group in config.groups],
        "localEndpoints": [endpoint.id for endpoint in config.local_endpoints],
    }


def _empty_state() -> dict[str, Any]:
    return {"schemaVersion": GROUP_STATE_SCHEMA_VERSION, "eventHistoryVersion": 2, "sessions": {}}


def _load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return _empty_state()
    try:
        info = path.stat()
        if not path.is_file() or info.st_size > MAX_STATE_READ_BYTES:
            raise OSError("not a readable bounded file")
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise GroupError("GROUP_STATE_INVALID", "model group state is unreadable", category="state_invalid") from None
    if not isinstance(document, dict) or document.get("schemaVersion") != GROUP_STATE_SCHEMA_VERSION:
        raise GroupError("GROUP_STATE_INVALID", "model group state has an unexpected schema", category="state_invalid")
    version = document.get("eventHistoryVersion", 1)
    prefix = document.get("newEventPrefix")
    if (type(version) is not int or version not in (1, 2) or
            (prefix is not None and (version != 1 or not isinstance(prefix, str)
                                     or not re.fullmatch(r"m2-[0-9a-f]{32}:", prefix)))):
        raise GroupError("GROUP_STATE_INVALID", "event history metadata is invalid", category="state_invalid")
    sessions = document.get("sessions")
    if not isinstance(sessions, dict):
        raise GroupError("GROUP_STATE_INVALID", "model group state has no sessions", category="state_invalid")
    for session_id, session in sessions.items():
        if not isinstance(session_id, str) or not SESSION_ID_RE.fullmatch(session_id) or not isinstance(session, dict):
            raise GroupError("GROUP_STATE_INVALID", "model group state has an invalid session", category="state_invalid")
        if not isinstance(session.get("groupId"), str):
            raise GroupError("GROUP_STATE_INVALID", "model group session has no group", category="state_invalid")
        binding = session.get("binding")
        if binding is not None and (
            not isinstance(binding, dict)
            or not isinstance(binding.get("sourceId"), str)
            or not isinstance(binding.get("model"), str)
        ):
            raise GroupError("GROUP_STATE_INVALID", "model group binding is invalid", category="state_invalid")
        if not isinstance(session.get("decisions", []), list):
            raise GroupError("GROUP_STATE_INVALID", "model group decisions are invalid", category="state_invalid")
        events = session.get("events", {})
        if not isinstance(events, dict) or any(
            not isinstance(event_id, str) or not isinstance(entry, dict)
            or not isinstance(entry.get("fingerprint"), str) or not isinstance(entry.get("result"), dict)
            for event_id, entry in events.items()
        ):
            raise GroupError("GROUP_STATE_INVALID", "model group events are invalid", category="state_invalid")
        settled = session.get("settled", {})
        if not isinstance(settled, dict) or any(
            not isinstance(event_id, str) or not isinstance(fingerprint, str)
            for event_id, fingerprint in settled.items()
        ):
            raise GroupError("GROUP_STATE_INVALID", "model group settled events are invalid", category="state_invalid")
        offers = session.get("offers", {})
        if not isinstance(offers, dict) or any(
            not isinstance(offer_id, str) or not isinstance(entry, dict)
            for offer_id, entry in offers.items()
        ):
            raise GroupError("GROUP_STATE_INVALID", "model group offers are invalid", category="state_invalid")
    return document


LEGACY_SETTLED_MARKER = "legacy-settled"


def migrate_event_history(state_path: str | os.PathLike[str]) -> dict[str, Any]:
    """Reserve a new event namespace for an existing legacy state without guessing its history."""
    path = Path(state_path).expanduser()
    with snapshot_file_lock(path):
        if not path.is_file():
            raise GroupError("GROUP_STATE_INVALID", "a previous state file is required", category="state_invalid")
        state = _load_state(path)
        prefix = state.get("newEventPrefix")
        if state.get("eventHistoryVersion", 1) == 1 and prefix is None:
            prefix = f"m2-{uuid.uuid4().hex}:"
            state["newEventPrefix"] = prefix
            _write_state(path, state)
        return {"schemaVersion": GROUP_STATE_SCHEMA_VERSION, "ok": True, "newEventPrefix": prefix}


def _check_new_event(state: Mapping[str, Any], settled: Mapping[str, str], event_id: str) -> None:
    if state.get("eventHistoryVersion", 1) == 1:
        prefix = state.get("newEventPrefix")
        if not prefix or not event_id.startswith(prefix) or len(event_id) == len(prefix):
            raise GroupError(
                "LEGACY_EVENT_UNKNOWN", "legacy history cannot prove this event is new",
                category="state_invalid",
                detail="use state-mark-settled for a known old settlement; for new work use "
                       "state-migrate-events --state FILE and prepend newEventPrefix to every new event id",
            )
    if len(settled) >= MAX_SETTLED_EVENTS:
        raise GroupError("GROUP_STATE_CAPACITY", "session settled-event history is full",
                         category="state_invalid", detail="use a new session for genuinely new events")


def _session_settled(session: Mapping[str, Any] | None) -> dict[str, str]:
    """Return the event ids this session has already settled.

    Older state has no ``settled`` map.  Cached events carry their exact
    request fingerprint; decision records only prove that an event id was
    settled, not which request it carried, so they get an explicit
    ``legacy-settled`` marker.  Such a replay is answered conservatively
    instead of being recorded again.
    """
    if not isinstance(session, Mapping):
        return {}
    raw = session.get("settled")
    settled = dict(raw) if isinstance(raw, dict) else {}
    events = session.get("events")
    if isinstance(events, dict):
        for event_id, entry in events.items():
            if isinstance(event_id, str) and isinstance(entry, dict) and isinstance(entry.get("fingerprint"), str):
                settled.setdefault(event_id, entry["fingerprint"])
    decisions = session.get("decisions")
    if isinstance(decisions, list):
        for decision in decisions:
            if isinstance(decision, dict) and isinstance(decision.get("eventId"), str):
                settled.setdefault(decision["eventId"], LEGACY_SETTLED_MARKER)
    binding = session.get("binding")
    if isinstance(binding, dict) and isinstance(binding.get("eventId"), str):
        settled.setdefault(binding["eventId"], LEGACY_SETTLED_MARKER)
    return settled


def _state_bytes(state: Mapping[str, Any]) -> bytes:
    return (json.dumps(state, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _compact_state(state: Mapping[str, Any], max_bytes: int, protected_session: str | None) -> dict[str, Any]:
    candidate = copy.deepcopy(dict(state))
    if len(_state_bytes(candidate)) <= max_bytes:
        return candidate
    sessions = candidate["sessions"]
    # Collapse legacy proof before shortening any result cache. Keep every
    # binding, offer and settlement, including those of inactive sessions.
    for session in sessions.values():
        session["settled"] = _session_settled(session)
    for event_limit, decision_limit in ((16, 20), (8, 10), (2, 5), (1, 1), (0, 0)):
        for session_id, session in sessions.items():
            keep = max(event_limit, 1 if session_id == protected_session else 0)
            session["events"] = dict(list(session.get("events", {}).items())[-keep:]) if keep else {}
            session["decisions"] = session.get("decisions", [])[:decision_limit]
        if len(_state_bytes(candidate)) <= max_bytes:
            return candidate
    raise GroupError("GROUP_STATE_CAPACITY", "bindings, offers and settlements exceed the safe write budget",
                     category="state_invalid", detail="keep this state for replay; use a new state for new work")


def _write_state(
    path: Path,
    state: Mapping[str, Any],
    *,
    protected_session: str | None = None,
    max_bytes: int | None = None,
) -> None:
    budget = MAX_STATE_BYTES if max_bytes is None else max_bytes
    compacted = _compact_state(state, budget, protected_session)
    data = _state_bytes(compacted)
    if len(data) > budget:
        raise GroupError(
            "GROUP_STATE_CAPACITY",
            "model group state exceeds the safe write budget",
            category="state_invalid",
        )
    write_private_json_atomic(path, compacted)
    if path.stat().st_size > budget:
        # Defensive: an atomic writer change must never reintroduce an
        # unreadable-by-restart state.
        raise GroupError(
            "GROUP_STATE_CAPACITY",
            "model group state write exceeded the safe budget",
            category="state_invalid",
        )


def _fingerprint(group: ModelGroup, requested_model: str | None, requested_effort: str | None) -> str:
    payload = {
        "group": group.id,
        "model": requested_model,
        "effort": requested_effort,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:32]


def _offer_id(group_id: str, session_id: str, event_id: str, source_id: str) -> str:
    raw = f"{group_id}\0{session_id}\0{event_id}\0{source_id}".encode()
    return hashlib.sha256(raw).hexdigest()[:20]


def _trace_quota(quota: QuotaStatus | None) -> dict[str, Any] | None:
    if quota is None:
        return None
    return {"state": quota.state, "resetAtMs": quota.reset_at_ms}


class ModelGroupService:
    """Scheduler-free group resolution/commit service for a GUI/agent adapter."""

    def __init__(
        self,
        config: GroupConfig,
        *,
        local_service: LocalModelService | None = None,
        present_credentials: Iterable[str] | Credentials = (),
    ) -> None:
        self.config = config
        self.local = local_service or LocalModelService(list(config.local_endpoints))
        if isinstance(present_credentials, Credentials):
            self.credentials = present_credentials
        else:
            self.credentials = Credentials(present=frozenset(present_credentials))

    @classmethod
    def from_paths(
        cls,
        config_path: str | os.PathLike[str],
        *,
        credentials: Credentials | None = None,
        local_service: LocalModelService | None = None,
    ) -> "ModelGroupService":
        return cls(
            load_group_config(config_path),
            local_service=local_service,
            present_credentials=credentials or Credentials(),
        )

    def list_groups(self) -> dict[str, Any]:
        return {
            "schemaVersion": GROUP_SCHEMA_VERSION,
            "interfaceVersion": GROUP_INTERFACE_VERSION,
            "ok": True,
            "groups": [
                {
                    "id": group.id,
                    "name": group.name,
                    "strategy": group.strategy,
                    "autoSwitch": group.auto_switch,
                    "effort": group.effort,
                    "sources": [source.describe() for source in group.sources],
                }
                for group in self.config.groups
            ],
        }

    def show(self, group_id: str) -> dict[str, Any]:
        group = self.config.group(group_id)
        return {
            "schemaVersion": GROUP_SCHEMA_VERSION,
            "interfaceVersion": GROUP_INTERFACE_VERSION,
            "ok": True,
            "group": group.describe(),
        }

    def validate_quota_sources(
        self,
        quota: Mapping[str, QuotaStatus],
    ) -> dict[str, QuotaStatus]:
        """Reject incomplete quota migrations without silently freeing old sources.

        The legacy quota file is keyed by source id.  If source ids were renamed
        but quota rows were not migrated, unknown old keys coexist with
        configured sources that have no quota row; resolving then would treat
        those sources as available.  Require explicit new rows (or
        quota-rename/quota-remove) before allowing such a partial migration.
        Once every configured source has a row, stale unknown keys are ignored.
        """
        if not quota:
            return {}
        configured: dict[str, str] = {
            source.id: group.id for group in self.config.groups for source in group.sources
        }
        unknown = sorted(set(quota) - set(configured))
        missing = sorted(set(configured) - set(quota))
        if unknown and missing:
            raise GroupError(
                "QUOTA_MIGRATION_INCOMPLETE",
                "quota rows and configured source ids do not match; migration is incomplete",
                category="config_invalid",
                detail=(
                    "unmapped quota keys: "
                    + ", ".join(unknown[:8])
                    + "; sources without quota rows: "
                    + ", ".join(missing[:8])
                    + "; use quota-set for each new source, or quota-rename/quota-remove for the old keys"
                ),
            )
        return {source_id: status for source_id, status in quota.items() if source_id in configured}

    def _source_fingerprint(self, group: ModelGroup, source: GroupSource) -> str:
        endpoint = next(
            (item for item in self.config.local_endpoints if item.id == source.local_endpoint_id),
            None,
        )
        payload = {
            "group": group.id,
            "sourceId": source.id,
            "engine": source.engine,
            "providerId": source.provider_id,
            "localEndpointId": source.local_endpoint_id,
            "model": source.model,
            "effort": source.effort,
            "efforts": list(source.efforts),
            "credentialEnv": source.credential_env,
            "off": source.off,
            "endpoint": {
                "baseUrl": getattr(endpoint, "base_url", None),
                "modelsPath": getattr(endpoint, "models_path", None),
                "chatPath": getattr(endpoint, "chat_path", None),
            },
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

    def _binding_status(
        self,
        group: ModelGroup,
        binding: Mapping[str, Any],
    ) -> tuple[GroupSource | None, str | None]:
        """Return the current binding source and a stable invalid reason.

        ``None`` as the reason means the binding still matches the current
        source tuple (including engine/provider/endpoint/model/effort).
        Historical bindings and their event results did not pin endpoint
        addresses or paths. Matching their source/model IDs cannot verify a route.
        """
        source = group.source(str(binding.get("sourceId")))
        if source is None:
            return None, "binding_source_removed"
        expected = binding.get("sourceFingerprint")
        if binding["model"] != source.model:
            return source, "binding_source_changed"
        if not isinstance(expected, str):
            return source, "binding_source_unverified"
        if expected != self._source_fingerprint(group, source):
            return source, "binding_source_changed"
        return source, None

    def _source_facts(
        self,
        group: ModelGroup,
        source: GroupSource,
        *,
        requested_effort: str | None,
        quota: Mapping[str, QuotaStatus],
        now: datetime,
    ) -> tuple[bool, dict[str, Any], str | None, QuotaStatus | None, str | None]:
        """Return usable, trace, skip_reason, quota, model_name."""
        effective_effort = requested_effort or group.effort or source.effort
        quota_status = quota.get(source.id)
        trace: dict[str, Any] = {
            "sourceId": source.id,
            "engine": source.engine,
            "providerId": source.provider_id,
            "model": source.model,
            "state": "standby",
            "why": "standby",
            "quota": _trace_quota(quota_status),
        }
        if source.off:
            trace.update(state="skipped", why="off", reason="source_off")
            return False, trace, "source_off", quota_status, None
        if not self.credentials.has(source.credential_env):
            trace.update(state="skipped", why="unavailable", reason="credential_missing")
            return False, trace, "credential_missing", quota_status, None
        if not source.allows_effort(effective_effort):
            trace.update(state="skipped", why="unavailable", reason="effort_unsupported")
            return False, trace, "effort_unsupported", quota_status, None
        if quota_status is not None and not quota_status.usable_at(int(now.timestamp() * 1000)):
            trace.update(state="skipped", why="limited", reason="quota_exhausted")
            return False, trace, "quota_exhausted", quota_status, None
        try:
            snapshots = self.local.discover(endpoint_id=source.local_endpoint_id, now=now)
        except LocalModelError as exc:
            trace.update(state="skipped", why="unavailable", reason="endpoint_unavailable")
            return False, trace, "endpoint_unavailable", quota_status, None
        snapshot: LocalModelSnapshot | None = snapshots[0] if snapshots else None
        if snapshot is None or snapshot.effective_state(now) == "unavailable":
            trace.update(state="skipped", why="unavailable", reason="endpoint_unavailable")
            return False, trace, "endpoint_unavailable", quota_status, None
        model = next((item for item in snapshot.models if item.id == source.model), None)
        if model is None:
            trace.update(state="skipped", why="unavailable", reason="model_unavailable")
            return False, trace, "model_unavailable", quota_status, None
        trace["modelName"] = model.name
        return True, trace, None, quota_status, model.name

    def _result_base(
        self,
        group: ModelGroup,
        session_id: str,
        event_id: str | None,
        *,
        dry_run: bool,
        now: datetime,
    ) -> dict[str, Any]:
        return {
            "schemaVersion": GROUP_SCHEMA_VERSION,
            "interfaceVersion": GROUP_INTERFACE_VERSION,
            "ok": True,
            "dryRun": dry_run,
            "eventId": event_id,
            "groupId": group.id,
            "groupName": group.name,
            "sessionId": session_id,
            "at": _iso(now),
        }

    def resolve(
        self,
        *,
        state_path: str | os.PathLike[str],
        group_id: str,
        session_id: str,
        event_id: str | None,
        requested_model: str | None = None,
        requested_effort: str | None = None,
        quota: Mapping[str, QuotaStatus] | None = None,
        dry_run: bool = False,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        group = self.config.group(group_id)
        if not isinstance(session_id, str) or not SESSION_ID_RE.fullmatch(session_id):
            raise GroupError("SESSION_ID_INVALID", "session id is invalid", category="selection_invalid")
        if event_id is not None and (not isinstance(event_id, str) or not EVENT_ID_RE.fullmatch(event_id)):
            raise GroupError("EVENT_ID_INVALID", "event id is invalid", category="selection_invalid")
        if not dry_run and event_id is None:
            raise GroupError("EVENT_ID_REQUIRED", "event id is required for a committed turn", category="selection_invalid")
        if requested_model is not None:
            if not isinstance(requested_model, str) or not MODEL_ID_RE.fullmatch(requested_model):
                raise GroupError("MODEL_NOT_ALLOWED", "requested model is invalid", category="selection_invalid")
            if not any(source.model == requested_model for source in group.sources):
                raise GroupError(
                    "MODEL_NOT_ALLOWED",
                    "requested model is not in this group",
                    category="selection_invalid",
                )
        if requested_effort is not None:
            if not isinstance(requested_effort, str) or requested_effort not in EFFORT_SET:
                raise GroupError("EFFORT_NOT_ALLOWED", "requested effort is invalid", category="selection_invalid")
        current = now or _utcnow()
        quota_input = self.validate_quota_sources(dict(quota or {}))
        state_file = Path(state_path).expanduser()
        if dry_run:
            state = _load_state(state_file)
            result = self._resolve_with_state(
                state, group, session_id, event_id, requested_model, requested_effort,
                quota_input, current, dry_run=True,
            )
            result["idempotent"] = False
            result["recorded"] = False
            return result
        with snapshot_file_lock(state_file):
            state = _load_state(state_file)
            fingerprint = _fingerprint(group, requested_model, requested_effort)
            session = state["sessions"].get(session_id)
            if session is not None and isinstance(session, dict) and session.get("groupId") not in {None, group.id}:
                raise GroupError("SESSION_GROUP_MISMATCH", "session is bound to another group", category="selection_invalid")
            events = session.get("events") if isinstance(session, dict) else None
            cached = events.get(event_id) if isinstance(events, dict) else None
            if isinstance(cached, dict):
                if cached.get("fingerprint") != fingerprint:
                    raise GroupError("EVENT_CONFLICT", "event id was reused with a different request", category="selection_invalid")
                replay = json.loads(json.dumps(cached.get("result")))
                replay["idempotent"] = True
                replay["recorded"] = False
                return replay
            settled = _session_settled(session)
            marker = settled.get(event_id)
            if marker is not None:
                if marker != fingerprint and marker != LEGACY_SETTLED_MARKER:
                    raise GroupError("EVENT_CONFLICT", "event id was reused with a different request", category="selection_invalid")
                # The original result aged out of the bounded event cache.  Do
                # not append another settlement/decision for a known event;
                # return an explicit conservative replay instead.
                replay = self._result_base(group, session_id, event_id, dry_run=False, now=current)
                replay.update(
                    outcome="settled",
                    reason="event_already_settled",
                    selection=None,
                    offer=None,
                    trace=[],
                    decisionId=event_id,
                    idempotent=True,
                    recorded=False,
                    historyEvicted=True,
                )
                return replay
            _check_new_event(state, settled, event_id)
            if session is None and len(state["sessions"]) >= MAX_SESSIONS:
                raise GroupError("GROUP_STATE_CAPACITY", "session limit reached; existing sessions were preserved",
                                 category="state_invalid", detail="use a new state file for new sessions")
            result = self._resolve_with_state(
                state, group, session_id, event_id, requested_model, requested_effort,
                quota_input, current, dry_run=False,
            )
            session_state = state["sessions"].setdefault(
                session_id, {"groupId": group.id, "binding": None, "decisions": [], "events": {}, "offers": {}}
            )
            session_state["groupId"] = group.id
            result["idempotent"] = False
            result["recorded"] = True
            if result.get("outcome") == "routed" and isinstance(result.get("selection"), dict):
                selection = result["selection"]
                session_state["binding"] = {
                    "sourceId": selection["sourceId"],
                    "engine": selection.get("engine"),
                    "providerId": selection.get("providerId"),
                    "localEndpointId": selection.get("localEndpointId"),
                    "model": selection["model"],
                    "effort": selection.get("effort"),
                    "sourceFingerprint": selection.get("sourceFingerprint"),
                    "eventId": event_id,
                    "at": result["at"],
                }
            event_entry = {"fingerprint": fingerprint, "result": json.loads(json.dumps(result))}
            session_state.setdefault("events", {})[event_id] = event_entry
            session_state["events"] = dict(list(session_state["events"].items())[-MAX_EVENTS:])
            settled[event_id] = fingerprint
            session_state["settled"] = settled
            decision = self._decision_from_result(group, session_id, event_id, result)
            session_state.setdefault("decisions", []).insert(0, decision)
            session_state["decisions"] = session_state["decisions"][:MAX_DECISIONS]
            if result.get("offer"):
                offers = session_state.setdefault("offers", {})
                offer = result["offer"]
                offers[offer["offerId"]] = {
                    "offerId": offer["offerId"],
                    "groupId": group.id,
                    "sessionId": session_id,
                    "sourceId": offer["sourceId"],
                    "engine": offer.get("engine"),
                    "providerId": offer.get("providerId"),
                    "localEndpointId": offer.get("localEndpointId"),
                    "model": offer["model"],
                    "effort": offer.get("effort"),
                    "sourceFingerprint": offer.get("sourceFingerprint"),
                    "fromSourceId": offer.get("fromSourceId"),
                    "fromSourceFingerprint": offer.get("fromSourceFingerprint"),
                    "reason": offer.get("reason"),
                    "eventId": event_id,
                    "at": result["at"],
                }
                session_state["offers"] = dict(list(offers.items())[-MAX_OFFERS:])
            state["sessions"][session_id] = session_state
            _write_state(state_file, state, protected_session=session_id)
            return result

    def _resolve_with_state(
        self,
        state: Mapping[str, Any],
        group: ModelGroup,
        session_id: str,
        event_id: str | None,
        requested_model: str | None,
        requested_effort: str | None,
        quota: Mapping[str, QuotaStatus],
        now: datetime,
        *,
        dry_run: bool,
    ) -> dict[str, Any]:
        session = state["sessions"].get(session_id) if isinstance(state.get("sessions"), dict) else None
        binding = session.get("binding") if isinstance(session, dict) else None
        binding = binding if isinstance(binding, dict) else None
        candidates = [
            source for source in group.sources
            if requested_model is None or source.model == requested_model
        ]
        usable: list[tuple[GroupSource, dict[str, Any], str | None, QuotaStatus | None]] = []
        traces: list[dict[str, Any]] = []
        for source in candidates:
            ok, trace, skip_reason, quota_status, _ = self._source_facts(
                group,
                source,
                requested_effort=requested_effort,
                quota=quota,
                now=now,
            )
            traces.append(trace)
            if ok:
                usable.append((source, trace, skip_reason, quota_status))
        result = self._result_base(group, session_id, event_id, dry_run=dry_run, now=now)
        binding_source, binding_invalid = (
            self._binding_status(group, binding) if binding is not None else (None, None)
        )
        current_usable = next(
            (
                item for item in usable
                if binding is not None
                and binding_invalid is None
                and binding_source is not None
                and item[0].id == binding_source.id
            ),
            None,
        )
        explicit_model_selection = (
            requested_model is not None
            and (binding is None or binding.get("model") != requested_model)
        )
        selected: tuple[GroupSource, dict[str, Any], str | None, QuotaStatus | None] | None = None
        reason = ""
        if current_usable is not None:
            selected = current_usable
            reason = "current_source_usable"
        elif not usable:
            result.update(
                outcome="unavailable",
                reason="no_usable_source",
                selection=None,
                offer=None,
                trace=traces,
                decisionId=event_id,
            )
            return result
        elif explicit_model_selection:
            # A user explicitly chose a different allowed model: select it,
            # independent of the previous binding's auto-switch preference.
            selected = usable[0]
            reason = "user_selected_model"
        elif binding is not None:
            # A live binding whose source was removed or reconfigured is NOT a
            # fresh session.  Disabled auto-switch only offers; it never writes
            # a different binding.
            target = usable[0]
            if binding_invalid is not None:
                cause = binding_invalid
            elif binding_source is not None:
                cause = next(
                    (trace.get("reason") for trace in traces if trace.get("sourceId") == binding_source.id),
                    "unavailable",
                )
            else:
                cause = "binding_source_removed"
            from_source_id = str(binding.get("sourceId"))
            if group.auto_switch:
                selected = target
                reason = "auto_switch_limited" if cause == "quota_exhausted" else "auto_switch_unavailable"
            else:
                offer_id = _offer_id(group.id, session_id, event_id or "", target[0].id)
                target_fingerprint = self._source_fingerprint(group, target[0])
                from_fingerprint = (
                    self._source_fingerprint(group, binding_source)
                    if binding_source is not None and binding_invalid != "binding_source_removed"
                    else None
                )
                offer = {
                    "offerId": offer_id,
                    "sourceId": target[0].id,
                    "engine": target[0].engine,
                    "providerId": target[0].provider_id,
                    "localEndpointId": target[0].local_endpoint_id,
                    "model": target[0].model,
                    "effort": requested_effort or group.effort or target[0].effort,
                    "sourceFingerprint": target_fingerprint,
                    "fromSourceFingerprint": from_fingerprint,
                    "reason": cause,
                    "fromSourceId": from_source_id,
                }
                result.update(
                    outcome="offer",
                    reason="switch_offer_limited" if cause == "quota_exhausted" else "switch_offer_unavailable",
                    selection=None,
                    offer=offer,
                    fromSourceId=from_source_id,
                    trace=traces,
                    decisionId=event_id,
                )
                return result
        else:
            selected = usable[0]
            reason = "first_usable"
        assert selected is not None
        source, trace, _, quota_status = selected
        only_usable = len(usable) == 1
        for entry in traces:
            if entry.get("sourceId") == source.id:
                entry["state"] = "picked"
                entry["why"] = "only" if only_usable else "order"
            elif entry.get("state") != "skipped":
                entry["state"] = "standby"
                entry["why"] = "standby"
        selection = {
            "sourceId": source.id,
            "engine": source.engine,
            "providerId": source.provider_id,
            "localEndpointId": source.local_endpoint_id,
            "model": source.model,
            "modelName": trace.get("modelName"),
            "effort": requested_effort or group.effort or source.effort,
            "sourceFingerprint": self._source_fingerprint(group, source),
            "quota": _trace_quota(quota_status),
        }
        if binding and binding.get("sourceId") != source.id:
            result["fromSourceId"] = binding.get("sourceId")
        result.update(
            outcome="routed",
            reason=reason,
            selection=selection,
            offer=None,
            trace=traces,
            decisionId=event_id,
        )
        return result

    def _decision_from_result(
        self,
        group: ModelGroup,
        session_id: str,
        event_id: str,
        result: Mapping[str, Any],
    ) -> dict[str, Any]:
        decision: dict[str, Any] = {
            "eventId": event_id,
            "at": result.get("at"),
            "sessionId": session_id,
            "groupId": group.id,
            "groupName": group.name,
            "outcome": result.get("outcome"),
            "reason": result.get("reason"),
        }
        selection = result.get("selection")
        if isinstance(selection, dict):
            for key in ("sourceId", "engine", "providerId", "model", "effort"):
                if selection.get(key) is not None:
                    decision[key] = selection[key]
            decision["quota"] = selection.get("quota")
        offer = result.get("offer")
        if isinstance(offer, dict):
            decision["offerSourceId"] = offer.get("sourceId")
            decision["offerModel"] = offer.get("model")
            decision["offerEffort"] = offer.get("effort")
        if result.get("fromSourceId"):
            decision["fromSourceId"] = result["fromSourceId"]
        return decision

    def apply_offer(
        self,
        *,
        state_path: str | os.PathLike[str],
        group_id: str,
        session_id: str,
        offer_id: str,
        event_id: str,
        quota: Mapping[str, QuotaStatus] | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        group = self.config.group(group_id)
        if not isinstance(session_id, str) or not SESSION_ID_RE.fullmatch(session_id):
            raise GroupError("SESSION_ID_INVALID", "session id is invalid", category="selection_invalid")
        if not isinstance(event_id, str) or not EVENT_ID_RE.fullmatch(event_id):
            raise GroupError("EVENT_ID_INVALID", "event id is invalid", category="selection_invalid")
        if not isinstance(offer_id, str) or not OFFER_ID_RE.fullmatch(offer_id):
            raise GroupError("OFFER_STALE", "switch offer is no longer available", category="selection_invalid")
        current = now or _utcnow()
        state_file = Path(state_path).expanduser()
        with snapshot_file_lock(state_file):
            state = _load_state(state_file)
            session = state["sessions"].get(session_id)
            if not isinstance(session, dict) or session.get("groupId") not in {None, group.id}:
                raise GroupError("OFFER_STALE", "switch offer is no longer available", category="selection_invalid")
            apply_fingerprint = _fingerprint(group, None, None) + ":offer:" + offer_id
            cached = session.get("events", {}).get(event_id) if isinstance(session.get("events"), dict) else None
            if isinstance(cached, dict):
                if cached.get("fingerprint") != apply_fingerprint:
                    raise GroupError("EVENT_CONFLICT", "event id was reused with a different request", category="selection_invalid")
                replay = json.loads(json.dumps(cached.get("result")))
                replay["idempotent"] = True
                replay["recorded"] = False
                return replay
            settled = _session_settled(session)
            marker = settled.get(event_id)
            if marker is not None:
                if marker != apply_fingerprint and marker != LEGACY_SETTLED_MARKER:
                    raise GroupError("EVENT_CONFLICT", "event id was reused with a different request", category="selection_invalid")
                replay = self._result_base(group, session_id, event_id, dry_run=False, now=current)
                replay.update(
                    outcome="settled",
                    reason="event_already_settled",
                    selection=None,
                    offer=None,
                    trace=[],
                    decisionId=event_id,
                    idempotent=True,
                    recorded=False,
                    historyEvicted=True,
                )
                return replay
            offer = session.get("offers", {}).get(offer_id) if isinstance(session.get("offers"), dict) else None
            if not isinstance(offer, dict):
                raise GroupError("OFFER_STALE", "switch offer is no longer available", category="selection_invalid")
            binding = session.get("binding") if isinstance(session.get("binding"), dict) else None
            if not binding or binding.get("sourceId") != offer.get("fromSourceId"):
                raise GroupError("OFFER_STALE", "session source changed after the offer", category="selection_invalid")
            source = group.source(str(offer.get("sourceId")))
            if source is None:
                raise GroupError("OFFER_STALE", "switch offer target is no longer allowed", category="selection_invalid")
            offered_fingerprint = offer.get("sourceFingerprint")
            if not isinstance(offered_fingerprint, str):
                raise GroupError(
                    "OFFER_STALE",
                    "switch offer predates tuple validation; request a fresh offer",
                    category="selection_invalid",
                )
            if (
                source.model != offer.get("model")
                or source.engine != offer.get("engine")
                or source.provider_id != offer.get("providerId")
                or source.local_endpoint_id != offer.get("localEndpointId")
                or self._source_fingerprint(group, source) != offered_fingerprint
            ):
                raise GroupError(
                    "OFFER_STALE",
                    "switch offer target configuration changed; request a fresh offer",
                    category="selection_invalid",
                )
            # The source we are switching away from may have been removed, which
            # is exactly why the offer exists.  If it still exists, its route must
            # not have been repointed since the offer was shown.
            from_source = group.source(str(offer.get("fromSourceId")))
            from_fingerprint = offer.get("fromSourceFingerprint")
            if from_source is not None and isinstance(from_fingerprint, str):
                if self._source_fingerprint(group, from_source) != from_fingerprint:
                    raise GroupError(
                        "OFFER_STALE",
                        "source changed after the offer; request a fresh offer",
                        category="selection_invalid",
                    )
            quota_input = self.validate_quota_sources(dict(quota or {}))
            ok, trace, skip_reason, quota_status, _ = self._source_facts(
                group, source, requested_effort=offer.get("effort"), quota=quota_input, now=current
            )
            if not ok:
                raise GroupError(
                    "OFFER_STALE",
                    "switch offer target is not usable",
                    category="selection_invalid",
                    detail=skip_reason,
                )
            trace["state"] = "picked"
            trace["why"] = "order"
            _check_new_event(state, settled, event_id)
            result = self._result_base(group, session_id, event_id, dry_run=False, now=current)
            result.update(
                outcome="routed",
                reason="user_applied_offer",
                selection={
                    "sourceId": source.id,
                    "engine": source.engine,
                    "providerId": source.provider_id,
                    "localEndpointId": source.local_endpoint_id,
                    "model": source.model,
                    "modelName": trace.get("modelName"),
                    "effort": offer.get("effort"),
                    "sourceFingerprint": self._source_fingerprint(group, source),
                    "quota": _trace_quota(quota_status),
                },
                offer=None,
                fromSourceId=offer.get("fromSourceId"),
                trace=[trace],
                decisionId=event_id,
                idempotent=False,
                recorded=True,
            )
            session.setdefault("events", {})[event_id] = {
                "fingerprint": apply_fingerprint,
                "result": json.loads(json.dumps(result)),
            }
            session["events"] = dict(list(session["events"].items())[-MAX_EVENTS:])
            settled[event_id] = apply_fingerprint
            session["settled"] = settled
            session.setdefault("decisions", []).insert(
                0, self._decision_from_result(group, session_id, event_id, result)
            )
            session["decisions"] = session["decisions"][:MAX_DECISIONS]
            session.setdefault("offers", {}).pop(offer_id, None)
            session["binding"] = {
                "sourceId": source.id,
                "engine": source.engine,
                "providerId": source.provider_id,
                "localEndpointId": source.local_endpoint_id,
                "model": source.model,
                "effort": result["selection"]["effort"],
                "sourceFingerprint": result["selection"]["sourceFingerprint"],
                "eventId": event_id,
                "at": result["at"],
            }
            state["sessions"][session_id] = session
            _write_state(state_file, state, protected_session=session_id)
            return result

    def decisions(self, state_path: str | os.PathLike[str], session_id: str) -> dict[str, Any]:
        state = _load_state(Path(state_path).expanduser())
        session = state["sessions"].get(session_id)
        decisions = session.get("decisions") if isinstance(session, dict) else []
        return {
            "schemaVersion": GROUP_SCHEMA_VERSION,
            "interfaceVersion": GROUP_INTERFACE_VERSION,
            "ok": True,
            "sessionId": session_id,
            "decisions": list(decisions or []),
        }
