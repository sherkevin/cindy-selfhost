#!/usr/bin/env python3
"""CLI for the receipt-level model usage and cost ledger (S08).

    usage_ledger_cli.py import --ledger FILE --receipt FILE [--price FILE] [metadata]
    usage_ledger_cli.py list --ledger FILE [filters] [--limit N]
    usage_ledger_cli.py summary --ledger FILE [filters]
    usage_ledger_cli.py show --ledger FILE --receipt-id ID
    usage_ledger_cli.py prices --ledger FILE

Receipts are synthetic or provider-reported facts.  The command never contacts
a provider, reads a credential or stores a prompt/message/path.  Prices come
only from the explicit --price file in the existing model_metadata format.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Sequence

if __package__ in (None, ""):  # direct script execution
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from selfhost.models.usage_ledger import (
        LEDGER_INTERFACE_VERSION,
        LEDGER_SCHEMA_VERSION,
        LedgerError,
        import_receipts,
        list_receipts,
        load_receipts,
        price_history,
        show_receipt,
        summary,
    )
else:  # package import
    from .usage_ledger import (
        LEDGER_INTERFACE_VERSION,
        LEDGER_SCHEMA_VERSION,
        LedgerError,
        import_receipts,
        list_receipts,
        load_receipts,
        price_history,
        show_receipt,
        summary,
    )


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        _emit_error({
            "schemaVersion": LEDGER_SCHEMA_VERSION,
            "interfaceVersion": LEDGER_INTERFACE_VERSION,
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


def _add_filters(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--account", "--account-id", dest="account", default=None)
    parser.add_argument("--partner", "--partner-id", dest="partner", default=None)
    parser.add_argument("--project", "--project-id", dest="project", default=None)
    parser.add_argument("--task", "--task-id", dest="task", default=None)
    parser.add_argument("--model", default=None)
    parser.add_argument("--engine", default=None, choices=("claude-code", "codex", "pi", "auxiliary", "unknown"))
    parser.add_argument("--currency", default=None, choices=("USD", "CNY"))
    parser.add_argument("--day", default=None)


def _selected_filters(args: argparse.Namespace) -> dict[str, Any]:
    return {
        key: getattr(args, key, None)
        for key in ("account", "partner", "project", "task", "model", "engine", "currency", "day")
    }


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(description="Receipt-level model usage and cost ledger.")
    parser.add_argument("--version", action="version", version=f"cindy-usage-ledger {LEDGER_INTERFACE_VERSION}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    importer = subparsers.add_parser("import", help="import one real-format receipt or a JSON/JSONL batch")
    importer.add_argument("--ledger", type=Path, required=True)
    importer.add_argument("--receipt", type=Path, required=True)
    importer.add_argument("--price", type=Path, default=None, help="explicit model_metadata price override file")
    importer.add_argument("--account", "--account-id", dest="account", default=None)
    importer.add_argument("--partner", "--partner-id", dest="partner", default=None)
    importer.add_argument("--project", "--project-id", dest="project", default=None)
    importer.add_argument("--task", "--task-id", dest="task", default=None)
    importer.add_argument("--round", "--round-id", dest="round", default=None)
    importer.add_argument("--engine", default=None)
    importer.add_argument("--provider", "--provider-id", dest="provider", default=None)
    importer.add_argument("--billing-source", default=None)
    importer.add_argument("--model", default=None)
    importer.add_argument("--receipt-id", default=None)
    importer.add_argument("--dry-run", action="store_true")

    listing = subparsers.add_parser("list", help="list receipt-level usage and cost rows")
    listing.add_argument("--ledger", type=Path, required=True)
    _add_filters(listing)
    listing.add_argument("--limit", type=int, default=100)

    summary_parser = subparsers.add_parser("summary", help="summarize by account, partner, project, task, model and engine")
    summary_parser.add_argument("--ledger", type=Path, required=True)
    _add_filters(summary_parser)

    show = subparsers.add_parser("show", help="show one receipt and its per-model rows")
    show.add_argument("--ledger", type=Path, required=True)
    show.add_argument("--receipt-id", required=True)

    prices = subparsers.add_parser("prices", help="show price snapshots used by imported receipts")
    prices.add_argument("--ledger", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "import":
            fallback = {
                "account": args.account,
                "partner": args.partner,
                "project": args.project,
                "task": args.task,
                "round": args.round,
                "engine": args.engine,
                "provider": args.provider,
                "billing_source": args.billing_source,
                "model": args.model,
                "receipt_id": args.receipt_id,
            }
            fallback = {key: value for key, value in fallback.items() if value is not None}
            receipts = load_receipts(args.receipt)
            result = import_receipts(
                args.ledger, receipts, price_path=args.price, fallback=fallback, dry_run=args.dry_run,
            )
            _emit(result)
            return 0
        if args.command == "list":
            _emit(list_receipts(args.ledger, filters=_selected_filters(args), limit=args.limit))
            return 0
        if args.command == "summary":
            _emit(summary(args.ledger, filters=_selected_filters(args)))
            return 0
        if args.command == "show":
            _emit(show_receipt(args.ledger, args.receipt_id))
            return 0
        if args.command == "prices":
            _emit(price_history(args.ledger))
            return 0
        raise LedgerError("INVALID_ARGUMENT", "unknown command", category="config_invalid")
    except LedgerError as exc:
        _emit_error({
            "schemaVersion": LEDGER_SCHEMA_VERSION,
            "interfaceVersion": LEDGER_INTERFACE_VERSION,
            "ok": False,
            "error": exc.as_dict(),
        })
        return 2 if exc.category in {"config_invalid", "ledger_invalid"} else 1
    except sqlite3.Error:
        _emit_error({
            "schemaVersion": LEDGER_SCHEMA_VERSION,
            "interfaceVersion": LEDGER_INTERFACE_VERSION,
            "ok": False,
            "error": {
                "code": "LEDGER_INVALID",
                "message": "ledger database operation failed",
                "category": "config_invalid",
                "detail": None,
                "retryable": False,
            },
        })
        return 2
    except OSError:
        _emit_error({
            "schemaVersion": LEDGER_SCHEMA_VERSION,
            "interfaceVersion": LEDGER_INTERFACE_VERSION,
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
    except (ValueError, TypeError) as exc:
        _emit_error({
            "schemaVersion": LEDGER_SCHEMA_VERSION,
            "interfaceVersion": LEDGER_INTERFACE_VERSION,
            "ok": False,
            "error": {
                "code": "INVALID_ARGUMENT",
                "message": str(exc)[:300],
                "category": "config_invalid",
                "detail": None,
                "retryable": False,
            },
        })
        return 2


if __name__ == "__main__":
    sys.exit(main())
