#!/usr/bin/env python3
"""CLI for the local simulated credit and gift-card ledger (M07).

    billing_ledger_cli.py seed --ledger FILE --cards FILE
    billing_ledger_cli.py preview --ledger FILE --code CODE [--account ID]
    billing_ledger_cli.py redeem --ledger FILE --code CODE --account ID
    billing_ledger_cli.py balance --ledger FILE --account ID
    billing_ledger_cli.py usage --ledger FILE --account ID
    billing_ledger_cli.py entries --ledger FILE --account ID [--limit N]
    billing_ledger_cli.py charge --ledger FILE --account ID --amount AMOUNT \
        --source-id ID [--pool purchased]

All cards, amounts, accounts and codes are synthetic.  The command never
contacts a payment provider, a network service or a model, and it never reads
a credential or environment variable.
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
    from selfhost.models.billing_ledger import (
        BILLING_INTERFACE_VERSION,
        BILLING_SCHEMA_VERSION,
        BillingError,
        balance,
        charge_usage,
        credit_usage,
        list_entries,
        preview_card,
        redeem_card,
        seed_cards,
    )
else:  # package import
    from .billing_ledger import (
        BILLING_INTERFACE_VERSION,
        BILLING_SCHEMA_VERSION,
        BillingError,
        balance,
        charge_usage,
        credit_usage,
        list_entries,
        preview_card,
        redeem_card,
        seed_cards,
    )


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        _emit_error({
            "schemaVersion": BILLING_SCHEMA_VERSION,
            "interfaceVersion": BILLING_INTERFACE_VERSION,
            "ok": False,
            "error": {
                "code": "INVALID_ARGUMENT", "message": message,
                "category": "config_invalid", "status": 400, "detail": None, "retryable": False,
            },
        })
        raise SystemExit(2)


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _emit_error(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2), file=sys.stderr)


def _load_cards(path: Path) -> list[dict[str, Any]]:
    document = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(document, list):
        cards = document
    elif isinstance(document, dict) and isinstance(document.get("cards"), list):
        cards = document["cards"]
    else:
        raise ValueError("cards file must be an array or an object with a cards array")
    if not all(isinstance(card, dict) for card in cards):
        raise ValueError("every gift card must be an object")
    return cards


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(description="Local simulated credit and gift-card ledger.")
    parser.add_argument("--version", action="version", version=f"cindy-billing-ledger {BILLING_INTERFACE_VERSION}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    seed = subparsers.add_parser("seed", help="seed synthetic gift cards")
    seed.add_argument("--ledger", type=Path, required=True)
    seed.add_argument("--cards", type=Path, required=True)

    preview = subparsers.add_parser("preview", help="show a synthetic gift card without redeeming it")
    preview.add_argument("--ledger", type=Path, required=True)
    preview.add_argument("--code", required=True)
    preview.add_argument("--account", default=None)

    redeem = subparsers.add_parser("redeem", help="redeem a synthetic gift card for one account")
    redeem.add_argument("--ledger", type=Path, required=True)
    redeem.add_argument("--code", required=True)
    redeem.add_argument("--account", required=True)

    balance_parser = subparsers.add_parser("balance", help="show the account credit balance")
    balance_parser.add_argument("--ledger", type=Path, required=True)
    balance_parser.add_argument("--account", required=True)

    usage_parser = subparsers.add_parser("usage", help="show per-pool credit usage")
    usage_parser.add_argument("--ledger", type=Path, required=True)
    usage_parser.add_argument("--account", required=True)

    entries = subparsers.add_parser("entries", help="list credit and usage entries")
    entries.add_argument("--ledger", type=Path, required=True)
    entries.add_argument("--account", required=True)
    entries.add_argument("--limit", type=int, default=100)

    charge = subparsers.add_parser("charge", help="record one synthetic usage debit")
    charge.add_argument("--ledger", type=Path, required=True)
    charge.add_argument("--account", required=True)
    charge.add_argument("--amount", required=True)
    charge.add_argument("--source-id", required=True)
    charge.add_argument("--pool", default="purchased", choices=("plan", "purchased", "promotional"))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "seed":
            _emit(seed_cards(args.ledger, _load_cards(args.cards)))
            return 0
        if args.command == "preview":
            _emit(preview_card(args.ledger, args.code, account=args.account))
            return 0
        if args.command == "redeem":
            _emit(redeem_card(args.ledger, args.code, args.account))
            return 0
        if args.command == "balance":
            _emit(balance(args.ledger, args.account))
            return 0
        if args.command == "usage":
            _emit(credit_usage(args.ledger, args.account))
            return 0
        if args.command == "entries":
            _emit(list_entries(args.ledger, args.account, limit=args.limit))
            return 0
        if args.command == "charge":
            _emit(charge_usage(args.ledger, args.account, args.amount,
                               pool=args.pool, source_id=args.source_id))
            return 0
        raise ValueError("unknown command")
    except BillingError as exc:
        _emit_error({
            "schemaVersion": BILLING_SCHEMA_VERSION,
            "interfaceVersion": BILLING_INTERFACE_VERSION,
            "ok": False,
            "error": exc.as_dict(),
        })
        return 2 if exc.category in {"billing_invalid", "config_invalid", "billing_ledger_invalid"} else 1
    except sqlite3.Error:
        _emit_error({
            "schemaVersion": BILLING_SCHEMA_VERSION,
            "interfaceVersion": BILLING_INTERFACE_VERSION,
            "ok": False,
            "error": {
                "code": "BILLING_LEDGER_INVALID", "message": "billing ledger operation failed",
                "category": "billing_ledger_invalid", "status": 500, "detail": None, "retryable": False,
            },
        })
        return 1
    except OSError:
        _emit_error({
            "schemaVersion": BILLING_SCHEMA_VERSION,
            "interfaceVersion": BILLING_INTERFACE_VERSION,
            "ok": False,
            "error": {
                "code": "IO_ERROR", "message": "filesystem operation failed",
                "category": "io_error", "status": 500, "detail": None, "retryable": False,
            },
        })
        return 1
    except (ValueError, TypeError) as exc:
        _emit_error({
            "schemaVersion": BILLING_SCHEMA_VERSION,
            "interfaceVersion": BILLING_INTERFACE_VERSION,
            "ok": False,
            "error": {
                "code": "INVALID_ARGUMENT", "message": str(exc)[:300],
                "category": "config_invalid", "status": 400, "detail": None, "retryable": False,
            },
        })
        return 2


if __name__ == "__main__":
    sys.exit(main())
