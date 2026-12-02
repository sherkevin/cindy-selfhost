#!/usr/bin/env python3
"""Read-only-ish CLI for explicit model groups (M02 minimal).

Commands::

    model_groups_cli.py init --config FILE --local-config FILE [--replace]
    model_groups_cli.py validate --config FILE
    model_groups_cli.py group-set --config FILE --id ID [--name NAME] \
        [--effort EFFORT|--clear-effort] [--auto-switch|--no-auto-switch]
    model_groups_cli.py source-set --config FILE --group ID --id SID \
        [--engine ENGINE] [--provider ID] [--local-endpoint ID] [--model MODEL] \
        [--effort EFFORT|--clear-effort] [--efforts low,high] \
        [--credential-env NAME|--clear-credential] [--off|--on]
    model_groups_cli.py source-remove --config FILE --group ID --id SID
    model_groups_cli.py migrate-source-ids --config FILE \
        --rename GROUP:OLD=NEW [--rename ...] [--quota FILE]
    model_groups_cli.py quota-rename --quota FILE --from SID --to SID [--overwrite]
    model_groups_cli.py quota-remove --quota FILE --source SID
    model_groups_cli.py quota-set --quota FILE --source SID \
        --state available|exhausted|unknown [--reset-at MS|--clear-reset]
    model_groups_cli.py credentials-set --credentials FILE --present A,B
    model_groups_cli.py list --config FILE
    model_groups_cli.py show --config FILE --group ID
    model_groups_cli.py resolve --config FILE --state FILE --group ID \
        --session ID [--event-id ID] [--model MODEL] [--effort EFFORT] \
        [--quota FILE] [--credentials FILE] [--dry-run]
    model_groups_cli.py apply-offer --config FILE --state FILE --group ID \
        --session ID --offer-id ID --event-id ID [--quota FILE] [--credentials FILE]
    model_groups_cli.py decisions --config FILE --state FILE --session ID
    model_groups_cli.py state-migrate-events --state FILE
    model_groups_cli.py state-mark-settled --state FILE --session ID \
        --event-id ID [--fingerprint F]

Committed routes, confirmed offers and explicit event-history migration update the
private state file. Source availability is checked with the M04 loopback ``GET /v1/models``
discovery service.  Credentials are supplied only as an allowlisted presence
file of environment-variable names; values are never read or stored.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

if __package__ in (None, ""):  # direct script execution
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from selfhost.models.model_groups import (
        GROUP_INTERFACE_VERSION,
        GROUP_SCHEMA_VERSION,
        _EDIT_UNSET,
        GroupError,
        ModelGroupService,
        create_group_config,
        load_credentials,
        load_quota,
        mark_event_settled,
        migrate_event_history,
        migrate_source_ids,
        remove_quota_source,
        remove_source,
        rename_quota_source,
        set_credentials_file,
        set_quota_file,
        upsert_group,
        upsert_source,
        validate_group_config,
    )
else:  # package import
    from .model_groups import (
        GROUP_INTERFACE_VERSION,
        GROUP_SCHEMA_VERSION,
        _EDIT_UNSET,
        GroupError,
        ModelGroupService,
        create_group_config,
        load_credentials,
        load_quota,
        mark_event_settled,
        migrate_event_history,
        migrate_source_ids,
        remove_quota_source,
        remove_source,
        rename_quota_source,
        set_credentials_file,
        set_quota_file,
        upsert_group,
        upsert_source,
        validate_group_config,
    )


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        _emit_error(
            {
                "schemaVersion": GROUP_SCHEMA_VERSION,
                "interfaceVersion": GROUP_INTERFACE_VERSION,
                "ok": False,
                "error": {
                    "code": "INVALID_ARGUMENT",
                    "message": message,
                    "category": "config_invalid",
                    "detail": None,
                    "retryable": False,
                },
            }
        )
        raise SystemExit(2)


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _emit_error(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2), file=sys.stderr)


def _service(args: argparse.Namespace) -> ModelGroupService:
    credential_path = getattr(args, "credentials", None)
    credentials = load_credentials(credential_path) if credential_path else None
    return ModelGroupService.from_paths(args.config, credentials=credentials)


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(
        description="Explicit model groups with explainable source selection.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"cindy-model-groups {GROUP_INTERFACE_VERSION}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    init = subparsers.add_parser("init", help="create a model-group config from an explicit local endpoint config")
    init.add_argument("--config", type=Path, required=True)
    init.add_argument("--local-config", type=Path, required=True)
    init.add_argument("--replace", action="store_true")

    validate = subparsers.add_parser("validate", help="validate and summarize the full group config")
    validate.add_argument("--config", type=Path, required=True)

    group_set = subparsers.add_parser("group-set", help="create or update an explicit group")
    group_set.add_argument("--config", type=Path, required=True)
    group_set.add_argument("--id", required=True)
    group_set.add_argument("--name", default=None)
    group_set.add_argument("--effort", default=None)
    group_set.add_argument("--clear-effort", action="store_true")
    switch = group_set.add_mutually_exclusive_group()
    switch.add_argument("--auto-switch", dest="auto_switch", action="store_true")
    switch.add_argument("--no-auto-switch", dest="auto_switch", action="store_false")
    group_set.set_defaults(auto_switch=None)

    source_set = subparsers.add_parser("source-set", help="create or update an explicitly allowed source")
    source_set.add_argument("--config", type=Path, required=True)
    source_set.add_argument("--group", required=True)
    source_set.add_argument("--id", required=True)
    source_set.add_argument("--engine", default=None)
    source_set.add_argument("--provider", default=None)
    source_set.add_argument("--local-endpoint", default=None)
    source_set.add_argument("--model", default=None)
    source_set.add_argument("--effort", default=None)
    source_set.add_argument("--clear-effort", action="store_true")
    source_set.add_argument("--efforts", default=None, help="comma-separated effort allowlist")
    source_set.add_argument("--credential-env", default=None)
    source_set.add_argument("--clear-credential", action="store_true")
    switch = source_set.add_mutually_exclusive_group()
    switch.add_argument("--off", dest="off", action="store_true")
    switch.add_argument("--on", dest="off", action="store_false")
    source_set.set_defaults(off=None)

    source_remove = subparsers.add_parser("source-remove", help="remove one explicitly allowed source")
    source_remove.add_argument("--config", type=Path, required=True)
    source_remove.add_argument("--group", required=True)
    source_remove.add_argument("--id", required=True)

    migrate = subparsers.add_parser(
        "migrate-source-ids",
        help="atomically rename legacy source ids (and optionally their quota rows)",
    )
    migrate.add_argument("--config", type=Path, required=True)
    migrate.add_argument(
        "--rename", action="append", required=True, metavar="GROUP:OLD=NEW",
        help="one migration mapping; repeat for every affected source",
    )
    migrate.add_argument("--quota", type=Path, default=None)

    quota_rename = subparsers.add_parser("quota-rename", help="rename one quota row during an explicit source-id migration")
    quota_rename.add_argument("--quota", type=Path, required=True)
    quota_rename.add_argument("--from", dest="old_source", required=True)
    quota_rename.add_argument("--to", dest="new_source", required=True)
    quota_rename.add_argument("--overwrite", action="store_true")

    quota_remove = subparsers.add_parser("quota-remove", help="remove one stale quota row after source migration")
    quota_remove.add_argument("--quota", type=Path, required=True)
    quota_remove.add_argument("--source", required=True)

    quota_set = subparsers.add_parser("quota-set", help="set one synthetic/upstream quota row")
    quota_set.add_argument("--quota", type=Path, required=True)
    quota_set.add_argument("--source", required=True)
    quota_set.add_argument("--state", required=True, choices=("available", "exhausted", "unknown"))
    quota_set.add_argument("--reset-at", type=int, default=None)
    quota_set.add_argument("--clear-reset", action="store_true")

    credentials_set = subparsers.add_parser("credentials-set", help="write credential-presence names only")
    credentials_set.add_argument("--credentials", type=Path, required=True)
    credentials_set.add_argument("--present", default="")

    listing = subparsers.add_parser("list")
    listing.add_argument("--config", type=Path, required=True)
    show = subparsers.add_parser("show")
    show.add_argument("--config", type=Path, required=True)
    show.add_argument("--group", required=True)

    resolve = subparsers.add_parser("resolve")
    resolve.add_argument("--config", type=Path, required=True)
    resolve.add_argument("--state", type=Path, required=True)
    resolve.add_argument("--group", required=True)
    resolve.add_argument("--session", required=True)
    resolve.add_argument("--event-id", default=None)
    resolve.add_argument("--model", default=None)
    resolve.add_argument("--effort", default=None)
    resolve.add_argument("--quota", type=Path, default=None)
    resolve.add_argument("--credentials", type=Path, default=None)
    resolve.add_argument("--dry-run", action="store_true")

    apply_offer = subparsers.add_parser("apply-offer")
    apply_offer.add_argument("--config", type=Path, required=True)
    apply_offer.add_argument("--state", type=Path, required=True)
    apply_offer.add_argument("--group", required=True)
    apply_offer.add_argument("--session", required=True)
    apply_offer.add_argument("--offer-id", required=True)
    apply_offer.add_argument("--event-id", required=True)
    apply_offer.add_argument("--quota", type=Path, default=None)
    apply_offer.add_argument("--credentials", type=Path, default=None)

    decisions = subparsers.add_parser("decisions")
    decisions.add_argument("--config", type=Path, required=True)
    decisions.add_argument("--state", type=Path, required=True)
    decisions.add_argument("--session", required=True)

    migrate_events = subparsers.add_parser("state-migrate-events", help="reserve a namespace for new events on legacy state")
    migrate_events.add_argument("--state", type=Path, required=True)
    mark_settled = subparsers.add_parser(
        "state-mark-settled",
        help="explicitly import an already-settled legacy event id",
    )
    mark_settled.add_argument("--state", type=Path, required=True)
    mark_settled.add_argument("--session", required=True)
    mark_settled.add_argument("--event-id", required=True)
    mark_settled.add_argument("--fingerprint", default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "init":
            document = create_group_config(args.config, args.local_config, replace=args.replace)
            _emit({"schemaVersion": GROUP_SCHEMA_VERSION, "interfaceVersion": GROUP_INTERFACE_VERSION, "ok": True, "config": str(args.config), "document": document})
            return 0
        if args.command == "validate":
            _emit(validate_group_config(args.config))
            return 0
        if args.command == "group-set":
            group = upsert_group(
                args.config,
                args.id,
                name=args.name,
                effort=args.effort if args.effort is not None else _EDIT_UNSET,
                clear_effort=args.clear_effort,
                auto_switch=args.auto_switch if args.auto_switch is not None else _EDIT_UNSET,
            )
            _emit({"schemaVersion": GROUP_SCHEMA_VERSION, "interfaceVersion": GROUP_INTERFACE_VERSION, "ok": True, "group": group})
            return 0
        if args.command == "source-set":
            efforts = None
            if args.efforts is not None:
                efforts = [item for item in args.efforts.replace(" ", ",").split(",") if item]
            source = upsert_source(
                args.config,
                args.group,
                args.id,
                engine=args.engine,
                provider_id=args.provider,
                local_endpoint_id=args.local_endpoint,
                model=args.model,
                effort=args.effort if args.effort is not None else _EDIT_UNSET,
                clear_effort=args.clear_effort,
                efforts=efforts,
                credential_env=args.credential_env if args.credential_env is not None else _EDIT_UNSET,
                clear_credential=args.clear_credential,
                off=args.off,
            )
            _emit({"schemaVersion": GROUP_SCHEMA_VERSION, "interfaceVersion": GROUP_INTERFACE_VERSION, "ok": True, "source": source})
            return 0
        if args.command == "source-remove":
            group = remove_source(args.config, args.group, args.id)
            _emit({"schemaVersion": GROUP_SCHEMA_VERSION, "interfaceVersion": GROUP_INTERFACE_VERSION, "ok": True, "group": group})
            return 0
        if args.command == "migrate-source-ids":
            renames = []
            for item in args.rename:
                try:
                    group_id, rest = item.split(":", 1)
                    old_id, new_id = rest.split("=", 1)
                except ValueError:
                    raise GroupError(
                        "INVALID_ARGUMENT",
                        "each --rename must use GROUP:OLD=NEW",
                        category="config_invalid",
                    ) from None
                renames.append((group_id, old_id, new_id))
            migrated = migrate_source_ids(args.config, renames, quota_path=args.quota)
            _emit(
                {
                    "schemaVersion": GROUP_SCHEMA_VERSION,
                    "interfaceVersion": GROUP_INTERFACE_VERSION,
                    "ok": True,
                    "renames": [{"group": g, "from": o, "to": n} for g, o, n in renames],
                    "movedQuotaRows": migrated.get("movedQuotaRows", {}),
                    "quotaMigrated": args.quota is not None,
                }
            )
            return 0
        if args.command == "quota-rename":
            document = rename_quota_source(
                args.quota, args.old_source, args.new_source, overwrite=args.overwrite
            )
            _emit({"schemaVersion": GROUP_SCHEMA_VERSION, "interfaceVersion": GROUP_INTERFACE_VERSION, "ok": True, "quota": document})
            return 0
        if args.command == "quota-remove":
            document = remove_quota_source(args.quota, args.source)
            _emit({"schemaVersion": GROUP_SCHEMA_VERSION, "interfaceVersion": GROUP_INTERFACE_VERSION, "ok": True, "quota": document})
            return 0
        if args.command == "quota-set":
            if args.clear_reset:
                reset_at = None
            elif args.reset_at is not None:
                reset_at = args.reset_at
            else:
                reset_at = _EDIT_UNSET
            document = set_quota_file(args.quota, args.source, state=args.state, reset_at_ms=reset_at)
            _emit({"schemaVersion": GROUP_SCHEMA_VERSION, "interfaceVersion": GROUP_INTERFACE_VERSION, "ok": True, "quota": document})
            return 0
        if args.command == "credentials-set":
            names = [item for item in args.present.replace(" ", ",").split(",") if item]
            document = set_credentials_file(args.credentials, names)
            _emit({"schemaVersion": GROUP_SCHEMA_VERSION, "interfaceVersion": GROUP_INTERFACE_VERSION, "ok": True, "credentials": document})
            return 0
        if args.command == "state-migrate-events":
            _emit(migrate_event_history(args.state))
            return 0
        if args.command == "state-mark-settled":
            _emit(mark_event_settled(
                args.state, args.session, args.event_id, fingerprint=args.fingerprint,
            ))
            return 0
        service = _service(args)
        if args.command == "list":
            _emit(service.list_groups())
            return 0
        if args.command == "show":
            _emit(service.show(args.group))
            return 0
        if args.command == "decisions":
            _emit(service.decisions(args.state, args.session))
            return 0
        quota = load_quota(args.quota) if args.quota else {}
        if args.command == "resolve":
            _emit(
                service.resolve(
                    state_path=args.state,
                    group_id=args.group,
                    session_id=args.session,
                    event_id=args.event_id,
                    requested_model=args.model,
                    requested_effort=args.effort,
                    quota=quota,
                    dry_run=args.dry_run,
                )
            )
            return 0
        if args.command == "apply-offer":
            _emit(
                service.apply_offer(
                    state_path=args.state,
                    group_id=args.group,
                    session_id=args.session,
                    offer_id=args.offer_id,
                    event_id=args.event_id,
                    quota=quota,
                )
            )
            return 0
        raise GroupError("INVALID_ARGUMENT", "unknown command", category="config_invalid")
    except GroupError as exc:
        _emit_error(
            {
                "schemaVersion": GROUP_SCHEMA_VERSION,
                "interfaceVersion": GROUP_INTERFACE_VERSION,
                "ok": False,
                "error": exc.as_dict(),
            }
        )
        return 2 if exc.category in {"config_invalid", "selection_invalid", "state_invalid"} else 3
    except OSError as exc:
        _emit_error(
            {
                "schemaVersion": GROUP_SCHEMA_VERSION,
                "interfaceVersion": GROUP_INTERFACE_VERSION,
                "ok": False,
                "error": {
                    "code": "IO_ERROR",
                    "message": exc.strerror or str(exc),
                    "category": "io_error",
                    "detail": None,
                    "retryable": False,
                },
            }
        )
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
