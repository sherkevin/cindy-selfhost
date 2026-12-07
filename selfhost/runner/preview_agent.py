"""Persistent preview runner for an existing self-hosted project partner.

The operator creates the project, room and partner with the existing
supervisor routes, issues one runner credential to the partner, and runs this
command. It claims tasks dispatched through the same task API, executes them
with the operator-approved native Claude Code, reports the reply, and keeps
native sessions per room so a later task resumes the same conversation after a
process restart.

No chat backend, model route or executable is accepted from group text. The
config is operator-owned and private. ``settings_file`` is an optional private
reference to the deployment's approved gateway; ``selfhost/models`` owns that
file and this command only reads its path. A plain runner grant is
project-scoped, so room isolation comes from the per-room session lane rather
than from claim filtering. See ``--example-config`` and the docs for the
contract.
"""

import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))

from media_understanding import MediaUnderstandingError  # noqa: E402
from media_understanding import load_config as load_media_understanding  # noqa: E402
from model_adapters import approved_route, custom_url, environment_names, trusted_config_file  # noqa: E402
from platform_runtime import (  # noqa: E402
    check_native,
    private_dir,
    state_lock,
    verify_access,
)
from text_runner import ApiError, Worker  # noqa: E402

REQUIRED = (
    "base_url",
    "actor_id",
    "role",
    "harness",
    "binary",
    "model",
    "members",
)

EXAMPLE_CONFIG = {
    "base_url": "http://127.0.0.1:3018",
    "actor_id": "00000000-0000-0000-0000-000000000000",
    "role": "Implementation engineer",
    "device": "linux-a",
    "harness": "claude",
    "binary": "/absolute/path/to/native/claude",
    "model": "tencent-cloud/deepseek-v4.1-flash-1017[1m]",
    "model_env": True,
    "instructions": (
        "Follow CURRENT_TASK exactly. Return exactly one JSON object with "
        "text and mentions. Use an empty mentions array unless CURRENT_TASK "
        "names a handoff role."
    ),
    "members": {},
    "project_files": False,
}

DEVICE_LABEL = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")


def _hash(value, length=64):
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:length]


def sanitize_event(event, role, device=None):
    """Replace task and native-session identifiers before a receipt is written."""
    cleaned = {"role": role}
    if device is not None:
        cleaned["device"] = device
    for key, value in event.items():
        if key == "nativeSessionId":
            cleaned["sessionHash"] = _hash(value) if value else None
        elif key == "jobId":
            cleaned["jobHash"] = _hash(value, 16)
        elif key == "roomId":
            cleaned["roomHash"] = _hash(value, 16)
        else:
            cleaned[key] = value
    return cleaned


def validate_config(config, *, defer_model_environment=False):
    """Validate operator config without claiming work or contacting a provider."""
    if not isinstance(config, dict):
        raise ValueError("Config must be a JSON object")
    if any(str(key).startswith("_") for key in config):
        raise ValueError("Reserved config key")
    missing = [key for key in REQUIRED if key not in config]
    if missing:
        raise ValueError("Missing config fields: " + ", ".join(missing))
    custom_url(config["base_url"])
    uuid.UUID(config["actor_id"])
    if config["harness"] not in ("claude", "codex"):
        raise ValueError("Unsupported harness")
    if "device" in config and not (
        isinstance(config["device"], str) and DEVICE_LABEL.fullmatch(config["device"])
    ):
        raise ValueError("Invalid device label")
    members = config["members"]
    if (
        not isinstance(members, dict)
        or not all(isinstance(k, str) and isinstance(v, str) for k, v in members.items())
        or len(set(members.values())) != len(members)
    ):
        raise ValueError("Expected distinct operator-approved roles and actor IDs")
    if type(config.get("project_files", False)) is not bool:
        raise ValueError("project_files must be a boolean")
    if type(config.get("workspace_tools", False)) is not bool:
        raise ValueError("workspace_tools must be a boolean")
    if config.get("project_files") is True and config.get("workspace_tools") is True:
        raise ValueError("Select only one file-tool mode")
    # Exactly one model source. Environment references read only the operator's
    # process environment; settings files keep their existing compatibility.
    model_modes = [key for key in ("settings_file", "model_env") if key in config]
    if len(model_modes) > 1:
        raise ValueError("Select exactly one model configuration")
    def validate_route():
        if defer_model_environment and "model_env" in config:
            environment_names(config["model_env"])
        else:
            approved_route(config)

    if config["harness"] == "claude":
        if not model_modes:
            raise ValueError("Claude Code requires settings_file or model_env")
        validate_route()
    else:
        if "codex_base_url" in config and model_modes:
            raise ValueError("Select exactly one Codex model route")
        if "codex_base_url" in config:
            custom_url(config["codex_base_url"], only_loopback=True)
        elif model_modes:
            validate_route()
        else:
            raise ValueError("Codex requires settings_file, model_env or codex_base_url")
    # Optional image understanding: validate the operator-controlled structure
    # at check-config time and actual environment references at full check time.
    try:
        load_media_understanding(config, resolve_environment=not defer_model_environment)
    except MediaUnderstandingError as error:
        raise ValueError(error.code) from None
    binary = Path(config["binary"])
    if not binary.is_absolute():
        raise ValueError("Expected an absolute native harness path")
    check_native(binary)
    return config


class PreviewWorker(Worker):
    """Reuse the approved text worker; only the receipt surface is sanitized."""

    def __init__(self, config, state, token, receipt=None):
        super().__init__(config, state, token)
        self.receipt = Path(receipt) if receipt else None
        if self.receipt is not None:
            private_dir(self.receipt.parent)
            self.receipt.touch(mode=0o600, exist_ok=True)

    def report(self, **event):
        cleaned = sanitize_event(
            event, self.config["role"], self.config.get("device")
        )
        print(json.dumps(cleaned, ensure_ascii=False), flush=True)
        if self.receipt is not None:
            with self.receipt.open("a", encoding="utf-8") as output:
                output.write(json.dumps(cleaned, ensure_ascii=False) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, help="Private operator config JSON")
    parser.add_argument("--token-file", type=Path, help="Runner credential file")
    parser.add_argument("--state", type=Path, help="Private persistent state directory")
    parser.add_argument("--once", action="store_true", help="Process at most one task")
    parser.add_argument("--receipt", type=Path, help="Append sanitized JSONL events here")
    check_mode = parser.add_mutually_exclusive_group()
    check_mode.add_argument(
        "--check",
        action="store_true",
        help="Validate config, resolved model reference, native binary and credential, then exit",
    )
    check_mode.add_argument(
        "--check-config",
        action="store_true",
        help="Validate only provisioning structure; never claim work or resolve inherited model credentials",
    )
    parser.add_argument(
        "--example-config",
        action="store_true",
        help="Print a config template for release/task-ui to fill in",
    )
    args = parser.parse_args()
    if args.example_config:
        print(json.dumps(EXAMPLE_CONFIG, ensure_ascii=False, indent=2))
        return
    for name in ("config", "token_file", "state"):
        if getattr(args, name) is None:
            parser.error("--" + name.replace("_", "-") + " is required")
    os.umask(0o077)
    config_file = trusted_config_file(args.config.absolute())
    token_file = trusted_config_file(args.token_file.absolute())
    verify_access(token_file, True)
    config = validate_config(
        json.loads(config_file.read_text(encoding="utf-8")),
        defer_model_environment=args.check_config,
    )
    token = token_file.read_text(encoding="utf-8").strip()
    if not token.startswith("rnr_"):
        raise ValueError("Expected a runner credential")
    state = args.state.resolve()
    private_dir(state)
    if args.check or args.check_config:
        print(
            json.dumps(
                {
                    "status": "configured" if args.check_config else "ready",
                    "modelEnvironmentResolved": not args.check_config,
                    "role": config["role"],
                    "device": config.get("device"),
                    "harness": config["harness"],
                    "model": config["model"],
                    "modelConfig": (
                        "environment" if "model_env" in config else "settings-file"
                    ),
                    "projectFiles": bool(config.get("project_files", False)),
                    "workspaceTools": bool(config.get("workspace_tools", False)),
                },
                ensure_ascii=False,
            )
        )
        return
    with state_lock(state / "worker.lock"):
        worker = PreviewWorker(config, state, token, args.receipt)
        try:
            while True:
                try:
                    active = worker.once()
                except ApiError as error:
                    if args.once or error.status in (401, 403):
                        raise
                    print(str(error), file=sys.stderr, flush=True)
                    active = False
                except (OSError, http.client.HTTPException):
                    if args.once:
                        raise
                    active = False
                if args.once:
                    if not active:
                        worker.report(status="idle")
                    break
                if not active:
                    time.sleep(2)
        finally:
            worker.db.close()


if __name__ == "__main__":
    main()
