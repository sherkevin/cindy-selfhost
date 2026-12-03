#!/usr/bin/env python3
"""CLI for explicit shared-provider grants and member budgets (M05/N09).

The owner config stores only a credential environment *name*.  Members receive
a credential-free route; the module never reads or prints the referenced
credential value, endpoint, prompt or message.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

if __package__ in (None, ""):  # direct script execution
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from selfhost.models.provider_sharing import (
        SHARE_INTERFACE_VERSION,
        SHARE_SCHEMA_VERSION,
        ShareError,
        issue_principal,
        member_set,
        record,
        revoke,
        select,
        share_set,
        status,
        usage,
    )
else:  # package import
    from .provider_sharing import (
        SHARE_INTERFACE_VERSION,
        SHARE_SCHEMA_VERSION,
        ShareError,
        member_set,
        record,
        revoke,
        select,
        share_set,
        status,
        usage,
    )


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        _emit_error({
            "schemaVersion": SHARE_SCHEMA_VERSION,
            "interfaceVersion": SHARE_INTERFACE_VERSION,
            "ok": False,
            "error": {
                "code": "INVALID_ARGUMENT",
                "message": message,
                "category": "config_invalid",
                "detail": None,
                "retryable": False,
            },
        })
        raise SystemExit(2)


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _emit_error(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2), file=sys.stderr)


def _now(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ShareError("INVALID_ARGUMENT", "--now must be an ISO timestamp", category="config_invalid") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _models(values: Sequence[str] | None) -> list[str]:
    result: list[str] = []
    for value in values or []:
        for item in value.replace(" ", ",").split(","):
            if item:
                result.append(item)
    return list(dict.fromkeys(result))


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(description="Explicit shared-provider grants and member budgets.")
    parser.add_argument("--version", action="version", version=f"cindy-provider-sharing {SHARE_INTERFACE_VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)

    chat_login = sub.add_parser("principal-login", help="derive a principal from the authenticated Chat service")
    chat_login.add_argument("--config", type=Path, required=True)
    chat_login.add_argument("--auth-key", type=Path, required=True)
    chat_login.add_argument("--chat-url", required=True)
    chat_login.add_argument("--chat-token-file", type=Path, required=True)
    chat_login.add_argument("--share", required=True)
    chat_login.add_argument("--model", required=True)
    chat_login.add_argument("--expires-at", default=None)
    chat_login.add_argument("--now", default=None)

    member_run = sub.add_parser("member-run", help="normal member entry: Chat login -> ticket -> owner-local run")
    member_run.add_argument("--config", type=Path, required=True)
    member_run.add_argument("--state", type=Path, required=True)
    member_run.add_argument("--share", required=True)
    member_run.add_argument("--model", required=True)
    member_run.add_argument("--chat-url", required=True)
    member_run.add_argument("--chat-token-file", type=Path, required=True)
    member_run.add_argument("--auth-key", type=Path, required=True)
    member_run.add_argument("--profile-dir", type=Path, required=True)
    member_run.add_argument("--profile", required=True)
    member_run.add_argument("--state-dir", type=Path, required=True)
    member_run.add_argument("--prompt-file", type=Path, required=True)
    member_run.add_argument("--workspace", type=Path, default=None)
    member_run.add_argument("--receipt-id", default=None)
    member_run.add_argument("--timeout", type=float, default=None)
    member_run.add_argument("--max-budget-usd", type=float, default=None)
    member_run.add_argument("--now", default=None)

    principal = sub.add_parser("principal-issue", help="synthetic authenticated-account principal issuer")
    principal.add_argument("--config", type=Path, required=True)
    principal.add_argument("--auth-key", type=Path, required=True)
    principal.add_argument("--account", required=True)
    principal.add_argument("--share", required=True)
    principal.add_argument("--model", required=True)
    principal.add_argument("--expires-at", default=None)
    principal.add_argument("--now", default=None)

    share = sub.add_parser("share-set", help="create or update an owner share")
    share.add_argument("--config", type=Path, required=True)
    share.add_argument("--share", required=True)
    share.add_argument("--owner", required=True)
    share.add_argument("--provider", required=True)
    share.add_argument("--label", required=True)
    share.add_argument("--engine", default="claude-code", choices=("claude-code", "codex", "pi"))
    share.add_argument("--credential-env", required=True)
    share.add_argument("--owner-profile", default=None)
    share.add_argument("--owner-provider", default=None)
    share.add_argument("--model", action="append", default=[])
    share.add_argument("--models", default=None, help="comma-separated model ids")
    share.add_argument("--expires-at", default=None)

    member = sub.add_parser("member-set", help="grant or update one member budget")
    member.add_argument("--config", type=Path, required=True)
    member.add_argument("--share", required=True)
    member.add_argument("--member", required=True)
    member.add_argument("--unit", default="tokens", choices=("tokens", "USD", "CNY"))
    member.add_argument("--limit", required=True)
    member.add_argument("--window-days", type=int, default=7)
    member.add_argument("--status", default="active", choices=("active", "paused", "revoked"))
    member.add_argument("--expires-at", default=None)

    rev = sub.add_parser("revoke", help="revoke a share or one member")
    rev.add_argument("--config", type=Path, required=True)
    rev.add_argument("--share", required=True)
    rev.add_argument("--member", default=None)
    rev.add_argument("--now", default=None)

    stat = sub.add_parser("status", help="show credential-free share/member status")
    stat.add_argument("--config", type=Path, required=True)
    stat.add_argument("--state", type=Path, required=True)
    stat.add_argument("--share", required=True)
    stat.add_argument("--member", default=None)
    stat.add_argument("--account", default=None)
    stat.add_argument("--principal", default=None)
    stat.add_argument("--auth-key", type=Path, default=None)
    stat.add_argument("--now", default=None)

    sel = sub.add_parser("select", help="select a model through the share without exposing the provider key")
    sel.add_argument("--config", type=Path, required=True)
    sel.add_argument("--state", type=Path, required=True)
    sel.add_argument("--share", required=True)
    sel.add_argument("--member", default=None)
    sel.add_argument("--account", default=None)
    sel.add_argument("--model", required=True)
    sel.add_argument("--principal", default=None)
    sel.add_argument("--auth-key", type=Path, default=None)
    sel.add_argument("--task-id", default=None)
    sel.add_argument("--now", default=None)

    rec = sub.add_parser("record", help="record an idempotent receipt and charge a member budget atomically")
    rec.add_argument("--config", type=Path, required=True)
    rec.add_argument("--state", type=Path, required=True)
    rec.add_argument("--share", required=True)
    rec.add_argument("--member", default=None)
    rec.add_argument("--principal", default=None)
    rec.add_argument("--execution-ticket", default=None)
    rec.add_argument("--auth-key", type=Path, default=None)
    rec.add_argument("--receipt", type=Path, default=None)
    rec.add_argument("--receipt-id", default=None)
    rec.add_argument("--model", default=None)
    rec.add_argument("--status", default=None, choices=("billed", "failed"))
    rec.add_argument("--input-tokens", type=int, default=None)
    rec.add_argument("--output-tokens", type=int, default=None)
    rec.add_argument("--cache-read-tokens", type=int, default=None)
    rec.add_argument("--cache-create-tokens", type=int, default=None)
    rec.add_argument("--cost-amount", type=float, default=None)
    rec.add_argument("--cost-currency", default=None, choices=("USD", "CNY"))
    rec.add_argument("--now", default=None)

    run = sub.add_parser("run", help="owner-local runner: verify execution ticket and execute one shared task")
    run.add_argument("--config", type=Path, required=True)
    run.add_argument("--state", type=Path, required=True)
    run.add_argument("--share", required=True)
    run.add_argument("--execution-ticket", required=True)
    run.add_argument("--auth-key", type=Path, required=True)
    run.add_argument("--profile-dir", type=Path, required=True)
    run.add_argument("--profile", required=True)
    run.add_argument("--state-dir", type=Path, required=True)
    run.add_argument("--prompt-file", type=Path, required=True)
    run.add_argument("--workspace", type=Path, default=None)
    run.add_argument("--receipt-id", default=None)
    run.add_argument("--timeout", type=float, default=None)
    run.add_argument("--max-budget-usd", type=float, default=None)
    run.add_argument("--now", default=None)

    use = sub.add_parser("usage", help="list recorded share receipts")
    use.add_argument("--config", type=Path, required=True)
    use.add_argument("--state", type=Path, required=True)
    use.add_argument("--share", required=True)
    use.add_argument("--member", default=None)
    use.add_argument("--account", default=None)
    use.add_argument("--principal", default=None)
    use.add_argument("--auth-key", type=Path, default=None)
    return parser


def _raw_receipt(args: argparse.Namespace) -> tuple[dict[str, Any] | None, bool]:
    if args.receipt is not None:
        return None, True
    usage_payload: dict[str, Any] = {}
    for name in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_create_tokens"):
        value = getattr(args, name, None)
        if value is not None:
            usage_payload[name] = value
    raw: dict[str, Any] = {
        "receiptId": args.receipt_id,
        "model": args.model,
        "usage": usage_payload,
        "at": None,
    }
    if args.cost_amount is not None:
        if args.cost_currency is None:
            raise ShareError("COST_REQUIRED", "--cost-currency is required with --cost-amount", category="config_invalid")
        raw["turnCost"] = {"amount": args.cost_amount, "currency": args.cost_currency, "kind": "actual-cost"}
    return raw, False


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command in {"principal-login", "member-run"}:
            from selfhost.models.provider_sharing_chat import principal_from_chat, read_chat_token
            from selfhost.models.provider_sharing_runner import RunnerError, run_shared_task
            token = read_chat_token(args.chat_token_file)
            issued = principal_from_chat(
                args.chat_url, token, args.config, args.auth_key,
                share_id=args.share, model=args.model, expires_at=getattr(args, "expires_at", None),
                now=_now(args.now),
            )
            if args.command == "principal-login":
                _emit(issued)
                return 0
            selected = select(
                args.config, args.state, share_id=args.share, model=args.model,
                principal_token=issued["principal"], auth_key_path=args.auth_key,
                now=_now(args.now),
            )
            try:
                result = run_shared_task(
                    config_path=args.config, state_path=args.state, auth_key_path=args.auth_key,
                    execution_ticket=selected["executionTicket"], profile_dir=args.profile_dir,
                    profile_id=args.profile, state_dir=args.state_dir, prompt_file=args.prompt_file,
                    workspace=args.workspace, receipt_id=args.receipt_id, timeout=args.timeout,
                    max_budget_usd=args.max_budget_usd, now=_now(args.now),
                )
            except RunnerError as exc:
                _emit_error({"schemaVersion": SHARE_SCHEMA_VERSION, "interfaceVersion": SHARE_INTERFACE_VERSION,
                             "ok": False, "error": exc.as_dict()})
                return 2
            result["principalSource"] = "chat-authenticated"
            result["taskId"] = selected["authorization"].get("taskId")
            _emit(result)
            return 0
        if args.command == "principal-issue":
            _emit(issue_principal(
                args.config, args.auth_key, account_id=args.account, share_id=args.share,
                model=args.model, expires_at=args.expires_at, now=_now(args.now),
            ))
            return 0
        if args.command == "share-set":
            models = _models(args.model + ([args.models] if args.models else []))
            if not models:
                raise ShareError("INVALID_ARGUMENT", "at least one --model is required", category="config_invalid")
            _emit(share_set(
                args.config, share_id=args.share, owner_account_id=args.owner,
                provider_id=args.provider, label=args.label, engine=args.engine,
                credential_env=args.credential_env, models=models, expires_at=args.expires_at,
                owner_profile_id=args.owner_profile, owner_provider_id=args.owner_provider,
            ))
            return 0
        if args.command == "member-set":
            limit: Any = args.limit
            if args.unit == "tokens":
                try:
                    limit = int(args.limit)
                except ValueError:
                    raise ShareError("INVALID_ARGUMENT", "--limit must be an integer for tokens", category="config_invalid") from None
            else:
                try:
                    limit = float(args.limit)
                except ValueError:
                    raise ShareError("INVALID_ARGUMENT", "--limit must be numeric for a cost budget", category="config_invalid") from None
            _emit(member_set(
                args.config, share_id=args.share, member_id=args.member, unit=args.unit,
                limit=limit, window_days=args.window_days, status=args.status, expires_at=args.expires_at,
            ))
            return 0
        if args.command == "revoke":
            _emit(revoke(args.config, share_id=args.share, member_id=args.member, now=_now(args.now)))
            return 0
        if args.command == "status":
            _emit(status(
                args.config, args.state, share_id=args.share, member_id=args.member,
                account_id=args.account, principal_token=args.principal,
                auth_key_path=args.auth_key, now=_now(args.now),
            ))
            return 0
        if args.command == "select":
            _emit(select(
                args.config, args.state, share_id=args.share, model=args.model,
                member_id=args.member, account_id=args.account,
                principal_token=args.principal, auth_key_path=args.auth_key,
                task_id=args.task_id, now=_now(args.now),
            ))
            return 0
        if args.command == "record":
            raw, from_file = _raw_receipt(args)
            _emit(record(
                args.config, args.state, share_id=args.share, member_id=args.member,
                receipt=raw, receipt_file=args.receipt if from_file else None,
                model=args.model, receipt_id=args.receipt_id,
                status_value=args.status, principal_token=args.principal,
                execution_ticket=args.execution_ticket, auth_key_path=args.auth_key,
                now=_now(args.now),
            ))
            return 0
        if args.command == "run":
            from selfhost.models.provider_sharing_runner import RunnerError, run_shared_task
            try:
                _emit(run_shared_task(
                    config_path=args.config, state_path=args.state, auth_key_path=args.auth_key,
                    execution_ticket=args.execution_ticket, profile_dir=args.profile_dir,
                    profile_id=args.profile, state_dir=args.state_dir,
                    prompt_file=args.prompt_file, workspace=args.workspace,
                    receipt_id=args.receipt_id, timeout=args.timeout,
                    max_budget_usd=args.max_budget_usd, now=_now(args.now),
                ))
            except RunnerError as exc:
                _emit_error({
                    "schemaVersion": SHARE_SCHEMA_VERSION,
                    "interfaceVersion": SHARE_INTERFACE_VERSION,
                    "ok": False,
                    "error": exc.as_dict(),
                })
                return 2
            return 0
        if args.command == "usage":
            _emit(usage(
                args.config, args.state, share_id=args.share, member_id=args.member,
                account_id=args.account, principal_token=args.principal,
                auth_key_path=args.auth_key,
            ))
            return 0
        raise ShareError("INVALID_ARGUMENT", "unknown command", category="config_invalid")
    except ShareError as exc:
        _emit_error({
            "schemaVersion": SHARE_SCHEMA_VERSION,
            "interfaceVersion": SHARE_INTERFACE_VERSION,
            "ok": False,
            "error": exc.as_dict(),
        })
        return 2 if exc.category in {"config_invalid", "selection_invalid"} else 1
    except OSError:
        _emit_error({
            "schemaVersion": SHARE_SCHEMA_VERSION,
            "interfaceVersion": SHARE_INTERFACE_VERSION,
            "ok": False,
            "error": {
                "code": "IO_ERROR",
                "message": "filesystem operation failed",
                "category": "io_error",
                "detail": None,
                "retryable": False,
            },
        })
        return 1


if __name__ == "__main__":
    sys.exit(main())
