#!/usr/bin/env python3
"""Stable JSON CLI for the models-only preview interface.

Commands (all output one JSON object; errors go to stderr with a non-zero exit):

    model_cli.py list
    model_cli.py show --profile deepseek-preview
    model_cli.py resolve --profile deepseek-preview [--model MODEL]
    model_cli.py start --profile ID --state-dir DIR --prompt-file FILE [options]
    model_cli.py resume --profile ID --session-id UUID --state-dir DIR --prompt-file FILE
    model_cli.py launch --profile ID --state-dir DIR --prompt-file FILE [options]
    model_cli.py restart --profile ID --state-dir DIR [--prompt-file FILE|-] [options]
    model_cli.py catalog [--catalog FILE] [--provider-models FILE] [--overrides FILE] \
        [--health FILE] [--disabled FILE] [--prices FILE] [--provider ID]
    model_cli.py local discover --config FILE [--endpoint ID] [--snapshot-in FILE] \
        [--snapshot-out FILE]
    model_cli.py local select --config FILE --endpoint ID --model ID [--snapshot-in FILE]
    model_cli.py local probe --config FILE --endpoint ID --model ID [--snapshot-in FILE]

The prompt is read from a file or stdin (``--prompt-file -``), never from argv.
Credentials are resolved server-side from the private profile/config directory;
the caller sends only a profile id, an optional allowed model id, a prompt, a
state directory, a workspace and an explicit tool grant.

Exit codes: 0 success, 2 configuration/usage error, 3 engine/provider failure,
1 unexpected filesystem/internal failure.  ``list`` reports per-profile errors
inside its successful JSON payload instead of hiding healthy profiles.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Sequence

if __package__ in (None, ""):  # direct script execution
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from selfhost.models.auxiliary_models import AuxiliaryError, execute_auxiliary_chain, resolve_auxiliary_chain
    from selfhost.models.local_models import (
        LOCAL_INTERFACE_VERSION,
        LOCAL_SCHEMA_VERSION,
        LocalModelError,
        LocalModelService,
        load_local_config,
        load_snapshot_document,
        snapshot_file_lock,
        snapshot_payload_for,
        write_private_json_atomic,
    )
    from selfhost.models.model_config import ConfigError
    from selfhost.models.model_metadata import (
        MetadataError,
        build_selector_catalog,
        load_disabled,
        load_health,
        load_prices,
        load_user_overrides,
    )
    from selfhost.models.native_claude import (
        MAX_PROMPT_CHARS,
        EngineError,
        validate_prompt,
    )
    from selfhost.models.service import (
        INTERFACE_VERSION,
        SCHEMA_VERSION,
        ModelService,
        config_error_payload,
        engine_error_payload,
    )
else:  # package import
    from .auxiliary_models import AuxiliaryError, execute_auxiliary_chain, resolve_auxiliary_chain
    from .local_models import (
        LOCAL_INTERFACE_VERSION,
        LOCAL_SCHEMA_VERSION,
        LocalModelError,
        LocalModelService,
        load_local_config,
        load_snapshot_document,
        snapshot_file_lock,
        snapshot_payload_for,
        write_private_json_atomic,
    )
    from .model_config import ConfigError
    from .model_metadata import (
        MetadataError,
        build_selector_catalog,
        load_disabled,
        load_health,
        load_prices,
        load_user_overrides,
    )
    from .native_claude import MAX_PROMPT_CHARS, EngineError, validate_prompt
    from .service import (
        INTERFACE_VERSION,
        SCHEMA_VERSION,
        ModelService,
        config_error_payload,
        engine_error_payload,
    )


CONTINUE_PROMPT = (
    "Continue the previous task from where it stopped. "
    "Reply with DONE if there is nothing left to do."
)


def _read_prompt(path: str) -> str:
    if path == "-":
        text = sys.stdin.read(MAX_PROMPT_CHARS + 1)
    else:
        source = Path(path).expanduser()
        try:
            if source.stat().st_size > MAX_PROMPT_CHARS * 4:
                raise ConfigError("prompt file is too large", code="PROMPT_INVALID")
            text = source.read_text(encoding="utf-8")
        except ConfigError:
            raise
        except OSError as exc:
            raise ConfigError(
                f"cannot read prompt file: {exc.strerror or exc}", code="PROMPT_INVALID"
            ) from None
        except UnicodeError:
            raise ConfigError("prompt file is not UTF-8 text", code="PROMPT_INVALID") from None
    try:
        return validate_prompt(text)
    except EngineError as exc:
        raise ConfigError(exc.args[0] if exc.args else "invalid prompt", code=exc.code) from None


def _service(args: argparse.Namespace) -> ModelService:
    return ModelService(
        args.config_dir,
        binary=args.binary,
        timeout=args.timeout,
        budget=args.max_budget_usd,
    )


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _emit_error(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2), file=sys.stderr)


def _local_error_payload(error: LocalModelError) -> dict[str, Any]:
    return {
        "schemaVersion": LOCAL_SCHEMA_VERSION,
        "interfaceVersion": LOCAL_INTERFACE_VERSION,
        "ok": False,
        "error": error.as_dict(),
    }


class _JsonArgumentParser(argparse.ArgumentParser):
    """Keep even usage errors on the stable JSON contract."""

    def error(self, message: str) -> None:  # type: ignore[override]
        _emit_error(
            {
                "schemaVersion": SCHEMA_VERSION,
                "interfaceVersion": INTERFACE_VERSION,
                "ok": False,
                "error": {
                    "code": "INVALID_ARGUMENT",
                    "message": message,
                    "status": None,
                    "retryable": False,
                    "detail": None,
                    "sessionId": None,
                },
            }
        )
        raise SystemExit(2)


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config-dir", type=Path, default=None)
    parser.add_argument("--binary", default=None)
    parser.add_argument("--timeout", type=float, default=None)
    parser.add_argument("--max-budget-usd", type=float, default=None)


def _add_launch(parser: argparse.ArgumentParser, *, prompt_required: bool = True) -> None:
    parser.add_argument("--profile", required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument(
        "--prompt-file",
        required=prompt_required,
        default=None,
        help="UTF-8 prompt file or - for stdin",
    )
    parser.add_argument("--workspace", type=Path, default=None)
    parser.add_argument("--model", default=None, help="must be allowed by the profile")
    parser.add_argument(
        "--tools",
        default="",
        help="comma/space separated native tool grant (for example 'Read,Write'); empty means no tools",
    )
    parser.add_argument("--max-retries", type=int, default=None)


def _parser() -> argparse.ArgumentParser:
    parser = _JsonArgumentParser(
        description="Credential-safe models interface for the preview agent/task UI.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"cindy-model-cli {INTERFACE_VERSION}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    _add_common(common)
    launch = argparse.ArgumentParser(add_help=False)
    _add_common(launch)
    _add_launch(launch)

    subparsers.add_parser("list", parents=[common], help="list configured profiles")
    show = subparsers.add_parser("show", parents=[common], help="show one credential-free profile")
    show.add_argument("--profile", required=True)
    resolve = subparsers.add_parser(
        "resolve", parents=[common], help="validate a profile/model selection"
    )
    resolve.add_argument("--profile", required=True)
    resolve.add_argument("--model", default=None)

    subparsers.add_parser("start", parents=[launch], help="start a native Claude Code session")
    resume = subparsers.add_parser(
        "resume", parents=[launch], help="resume a native Claude Code session"
    )
    resume.add_argument("--session-id", required=True)
    subparsers.add_parser(
        "launch", parents=[launch], help="start an operator session and persist a restart record"
    )
    restart_launch = argparse.ArgumentParser(add_help=False)
    _add_common(restart_launch)
    _add_launch(restart_launch, prompt_required=False)
    subparsers.add_parser(
        "restart",
        parents=[restart_launch],
        help="resume the recorded operator session after a restart",
    )
    catalog = subparsers.add_parser(
        "catalog",
        help="project model metadata, price provenance and health for the selector",
    )
    catalog.add_argument("--catalog", type=Path, default=None, help="provider presets JSON")
    catalog.add_argument("--provider-models", type=Path, default=None, help="fixed model metadata JSON")
    catalog.add_argument("--overrides", type=Path, default=None)
    catalog.add_argument("--health", type=Path, default=None)
    catalog.add_argument("--disabled", type=Path, default=None)
    catalog.add_argument("--prices", type=Path, default=None)
    catalog.add_argument("--provider", default=None)
    catalog.add_argument("--engine", default="claude-code")

    auxiliary = subparsers.add_parser(
        "auxiliary",
        parents=[common],
        help="resolve or execute an explicit auxiliary-model fallback chain",
    )
    auxiliary.add_argument("--chain", type=Path, required=True)
    auxiliary.add_argument("--requested-effort", default=None)
    auxiliary.add_argument("--catalog", type=Path, default=None)
    auxiliary.add_argument("--provider-models", type=Path, default=None)
    auxiliary.add_argument("--overrides", type=Path, default=None)
    auxiliary.add_argument("--health", type=Path, default=None)
    auxiliary.add_argument("--disabled", type=Path, default=None)
    auxiliary.add_argument("--prices", type=Path, default=None)
    auxiliary.add_argument("--engine", default="claude-code")
    auxiliary.add_argument("--execute", action="store_true", help="perform a real one-shot through an explicit profile")
    auxiliary.add_argument("--profile", default=None)
    auxiliary.add_argument("--state-dir", type=Path, default=None)
    auxiliary.add_argument("--prompt-file", default=None)
    auxiliary.add_argument("--workspace", type=Path, default=None)
    auxiliary.add_argument("--tools", default="")
    auxiliary.add_argument("--max-retries", type=int, default=None)

    local = subparsers.add_parser(
        "local",
        help="explicit loopback local model discovery/selection/probe (read-only)",
    )
    local_sub = local.add_subparsers(dest="local_command", required=True)
    local_discover = local_sub.add_parser("discover", help="fetch configured loopback model lists")
    local_discover.add_argument("--config", type=Path, required=True)
    local_discover.add_argument("--endpoint", default=None)
    local_discover.add_argument("--snapshot-in", type=Path, default=None)
    local_discover.add_argument("--snapshot-out", type=Path, default=None)
    for name, help_text in (
        ("select", "select an exact model from a current or stale snapshot"),
        ("probe", "send one minimal local chat completion probe"),
    ):
        command = local_sub.add_parser(name, help=help_text)
        command.add_argument("--config", type=Path, required=True)
        command.add_argument("--endpoint", required=True)
        command.add_argument("--model", required=True)
        command.add_argument("--snapshot-in", type=Path, default=None)
        command.add_argument("--refresh", action="store_true", help="discover before selecting/probing")
        command.add_argument("--snapshot-out", type=Path, default=None)
    return parser


_LOCAL_CONFIG_ERROR_CODES = frozenset(
    {
        "LOCAL_CONFIG_INVALID",
        "LOCAL_SNAPSHOT_INVALID",
        "LOCAL_SNAPSHOT_ROUTE_MISMATCH",
        "LOCAL_ENDPOINT_NOT_FOUND",
        "LOCAL_MODEL_SELECTION_INVALID",
        "LOCAL_DISCOVERY_REQUIRED",
        "LOCAL_MODEL_NOT_FOUND",
    }
)


def _existing_snapshot(path: Path, endpoints) -> dict:
    if path.exists():
        return load_snapshot_document(path, endpoints)
    return {}


def _run_local(args: argparse.Namespace) -> int:
    endpoints = load_local_config(args.config)
    if args.snapshot_out:
        # Serialize refreshes that share a file, including their reads of its last known inventory.
        with snapshot_file_lock(args.snapshot_out):
            return _local_result(args, endpoints, _existing_snapshot(args.snapshot_out, endpoints))
    return _local_result(args, endpoints, {})


def _local_result(args: argparse.Namespace, endpoints, existing: dict) -> int:
    previous = load_snapshot_document(args.snapshot_in, endpoints) if args.snapshot_in else existing
    service = LocalModelService(endpoints, snapshots=previous)
    updated = {}
    discover = args.local_command == "discover"
    if discover or args.refresh or args.snapshot_in is None or args.endpoint not in service.snapshots:
        updated = {item.endpoint.id: item for item in service.discover(endpoint_id=args.endpoint)}

    inventory = snapshot_payload_for(endpoints, previous, existing, updated)
    if discover:
        result = inventory
    elif args.local_command == "select":
        result = service.select(args.endpoint, args.model)
    else:
        result = service.probe(args.endpoint, args.model)

    if args.snapshot_out:
        write_private_json_atomic(args.snapshot_out, inventory)
    _emit(result)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "local":
            return _run_local(args)
        if args.command == "catalog":
            _emit(
                build_selector_catalog(
                    providers_path=args.catalog,
                    provider_models_path=args.provider_models,
                    overrides=load_user_overrides(args.overrides) if args.overrides else None,
                    health=load_health(args.health) if args.health else None,
                    disabled=load_disabled(args.disabled) if args.disabled else None,
                    prices=load_prices(args.prices) if args.prices else None,
                    engine=args.engine,
                    provider_filter=args.provider,
                )
            )
            return 0
        if args.command == "auxiliary":
            try:
                try:
                    document = json.loads(args.chain.read_text(encoding="utf-8"))
                except (OSError, UnicodeError, json.JSONDecodeError):
                    raise AuxiliaryError("AUXILIARY_CHAIN_INVALID", "auxiliary chain file is unreadable") from None
                chain = document.get("models") if isinstance(document, dict) else document
                if not isinstance(chain, list):
                    raise AuxiliaryError("AUXILIARY_CHAIN_INVALID", "auxiliary chain must be a model array")
                catalog = build_selector_catalog(
                    providers_path=args.catalog,
                    provider_models_path=args.provider_models,
                    overrides=load_user_overrides(args.overrides) if args.overrides else None,
                    health=load_health(args.health) if args.health else None,
                    disabled=load_disabled(args.disabled) if args.disabled else None,
                    prices=load_prices(args.prices) if args.prices else None,
                    engine=args.engine,
                )
                if args.execute:
                    if not args.profile:
                        raise ConfigError("--profile is required with --execute", code="INVALID_ARGUMENT")
                    if args.state_dir is None:
                        raise ConfigError("--state-dir is required with --execute", code="INVALID_ARGUMENT")
                    prompt = _read_prompt(args.prompt_file) if args.prompt_file else None
                    if prompt is None:
                        raise ConfigError("--prompt-file is required with --execute", code="INVALID_ARGUMENT")
                    service = _service(args)
                    profile = service.show(args.profile)["profile"]
                    attempt_counter = [0]

                    def execute(route: dict[str, Any]) -> dict[str, Any]:
                        if route.get("providerId") != profile.get("providerId"):
                            raise AuxiliaryError(
                                "AUXILIARY_PROVIDER_MISMATCH",
                                "auxiliary candidate does not belong to the selected profile provider",
                            )
                        attempt_counter[0] += 1
                        attempt_dir = Path(args.state_dir).expanduser() / f"attempt-{attempt_counter[0]}"
                        return service.start(
                            args.profile,
                            prompt,
                            state_dir=attempt_dir,
                            workspace=args.workspace,
                            tools=args.tools,
                            model=route["model"],
                            effort=route["effort"],
                            timeout=args.timeout,
                            budget=args.max_budget_usd,
                            max_retries=args.max_retries,
                        )

                    route = execute_auxiliary_chain(
                        chain,
                        catalog["models"],
                        execute,
                        requested_effort=args.requested_effort,
                    )
                else:
                    route = resolve_auxiliary_chain(
                        chain, catalog["models"], requested_effort=args.requested_effort
                    )
            except AuxiliaryError as exc:
                _emit_error(
                    {
                        "schemaVersion": SCHEMA_VERSION,
                        "interfaceVersion": INTERFACE_VERSION,
                        "ok": False,
                        "error": exc.as_dict(),
                    }
                )
                return 3 if exc.category == "auxiliary_unavailable" and exc.code.endswith("EXECUTION_FAILED") else 2
            _emit({**route, "schemaVersion": SCHEMA_VERSION, "interfaceVersion": INTERFACE_VERSION})
            return 0
        service = _service(args)
        if args.command == "list":
            _emit(service.list())
            return 0
        if args.command == "show":
            _emit(service.show(args.profile))
            return 0
        if args.command == "resolve":
            _emit(service.resolve(args.profile, args.model))
            return 0
        prompt_file = getattr(args, "prompt_file", None)
        prompt = _read_prompt(prompt_file) if prompt_file else CONTINUE_PROMPT
        if args.command == "launch":
            _emit(
                service.launch(
                    args.profile,
                    prompt,
                    state_dir=args.state_dir,
                    workspace=args.workspace,
                    tools=args.tools,
                    model=args.model,
                    timeout=args.timeout,
                    budget=args.max_budget_usd,
                    max_retries=args.max_retries,
                )
            )
            return 0
        if args.command == "restart":
            _emit(
                service.restart(
                    args.profile,
                    prompt,
                    state_dir=args.state_dir,
                    workspace=args.workspace,
                    tools=args.tools,
                    model=args.model,
                    timeout=args.timeout,
                    budget=args.max_budget_usd,
                    max_retries=args.max_retries,
                )
            )
            return 0
        if args.command == "start":
            _emit(
                service.start(
                    args.profile,
                    prompt,
                    state_dir=args.state_dir,
                    workspace=args.workspace,
                    tools=args.tools,
                    model=args.model,
                    timeout=args.timeout,
                    budget=args.max_budget_usd,
                    max_retries=args.max_retries,
                )
            )
            return 0
        if args.command == "resume":
            _emit(
                service.resume(
                    args.profile,
                    args.session_id,
                    prompt,
                    state_dir=args.state_dir,
                    workspace=args.workspace,
                    tools=args.tools,
                    model=args.model,
                    timeout=args.timeout,
                    budget=args.max_budget_usd,
                    max_retries=args.max_retries,
                )
            )
            return 0
        raise ConfigError(f"unknown command: {args.command}", code="INVALID_ARGUMENT")
    except LocalModelError as exc:
        _emit_error(_local_error_payload(exc))
        return 2 if exc.code in _LOCAL_CONFIG_ERROR_CODES else 3
    except MetadataError as exc:
        _emit_error(
            {
                "schemaVersion": SCHEMA_VERSION,
                "interfaceVersion": INTERFACE_VERSION,
                "ok": False,
                "error": exc.as_dict(),
            }
        )
        return 2
    except AuxiliaryError as exc:
        _emit_error(
            {
                "schemaVersion": SCHEMA_VERSION,
                "interfaceVersion": INTERFACE_VERSION,
                "ok": False,
                "error": exc.as_dict(),
            }
        )
        return 2
    except ConfigError as exc:
        _emit_error(config_error_payload(exc))
        return 2
    except EngineError as exc:
        _emit_error(engine_error_payload(exc))
        return 3
    except OSError as exc:
        _emit_error(
            {
                "schemaVersion": SCHEMA_VERSION,
                "interfaceVersion": INTERFACE_VERSION,
                "ok": False,
                "error": {
                    "code": "IO_ERROR",
                    "message": exc.strerror or str(exc),
                    "status": None,
                    "retryable": False,
                    "detail": None,
                    "sessionId": None,
                },
                "finishedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
        )
        return 1
    except KeyboardInterrupt:
        _emit_error(
            {
                "schemaVersion": SCHEMA_VERSION,
                "interfaceVersion": INTERFACE_VERSION,
                "ok": False,
                "error": {
                    "code": "INTERRUPTED",
                    "message": "interrupted",
                    "status": None,
                    "retryable": True,
                    "detail": None,
                    "sessionId": None,
                },
            }
        )
        return 130


if __name__ == "__main__":
    sys.exit(main())
