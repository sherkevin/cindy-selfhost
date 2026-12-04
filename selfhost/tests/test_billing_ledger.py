#!/usr/bin/env python3
"""Offline tests for the simulated credit and gift-card ledger (M07).

Every card, code, account and amount is synthetic.  There is no payment,
network, model or credential path in the module under test.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from selfhost.models import billing_ledger as bl  # noqa: E402

CLI = ROOT / "selfhost" / "models" / "billing_ledger_cli.py"
CARD_A = "C000000000000001"
CARD_PERMANENT = "C000000000000002"


def _tempdir() -> str:
    parent = os.environ.get("CINDY_MODEL_PREVIEW_TMP")
    if parent:
        Path(parent).mkdir(parents=True, exist_ok=True)
        return tempfile.mkdtemp(prefix="billing-ledger-", dir=parent)
    return tempfile.mkdtemp(prefix="billing-ledger-")


def _cards(**overrides) -> list[dict]:
    card = {
        "code": CARD_A,
        "currency": "CNY",
        "amount": "25.00",
        "faceCode": "warm",
        "senderName": "Synthetic Sender",
        "message": "Synthetic test card",
        "destination": "PROMOTIONAL",
        "claimDeadline": "2027-12-31T00:00:00Z",
        "validityDays": 365,
    }
    card.update(overrides)
    return [card]


class BillingBase(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory(prefix="billing-test-", dir=_tempdir())
        self.root = Path(self._dir.name)
        self.ledger = self.root / "billing.sqlite"

    def tearDown(self) -> None:
        self._dir.cleanup()

    def _cli(self, *args: str) -> subprocess.CompletedProcess:
        environment = dict(os.environ)
        environment.pop("CINDY_MODEL_CONFIG_DIR", None)
        return subprocess.run(
            [sys.executable, str(CLI), *args], cwd=str(ROOT), env=environment,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
        )


class RedemptionTests(BillingBase):
    def test_redeem_is_idempotent_for_the_same_account(self) -> None:
        seeded = bl.seed_cards(self.ledger, _cards())
        self.assertEqual(seeded["seeded"], 1)

        first = bl.redeem_card(self.ledger, "c000-0000-0000-0001", "account-a")
        self.assertFalse(first["duplicate"])
        self.assertEqual(first["credit"]["state"], "APPLIED")
        self.assertEqual(first["credit"]["amount"], "25")
        self.assertEqual(first["balance"]["promotionalCredits"], "25")
        self.assertEqual(first["balance"]["available"], "25")

        second = bl.redeem_card(self.ledger, CARD_A, "account-a")
        self.assertTrue(second["duplicate"])
        self.assertEqual(second["balance"]["available"], "25")
        self.assertEqual(second["entry"]["entryId"], first["entry"]["entryId"])

        listed = bl.list_entries(self.ledger, "account-a")
        self.assertEqual(listed["count"], 1)
        self.assertEqual(listed["entries"][0]["sourceId"], "gift:" + CARD_A)

    def test_other_account_cannot_reuse_an_claimed_code(self) -> None:
        bl.seed_cards(self.ledger, _cards())
        bl.redeem_card(self.ledger, CARD_A, "account-a")
        with self.assertRaises(bl.BillingError) as caught:
            bl.redeem_card(self.ledger, CARD_A, "account-b")
        self.assertEqual(caught.exception.code, "GIFT_CARD_ALREADY_CLAIMED")
        self.assertEqual(bl.balance(self.ledger, "account-b")["available"], "0")
        self.assertEqual(bl.list_entries(self.ledger, "account-b")["count"], 0)

    def test_purchased_card_credits_the_purchased_pool_and_has_no_terms(self) -> None:
        bl.seed_cards(self.ledger, _cards(
            code=CARD_PERMANENT, amount="100.00", destination="PURCHASED",
            claimDeadline=None, validityDays=None,
        ))
        result = bl.redeem_card(self.ledger, CARD_PERMANENT, "account-a")
        self.assertEqual(result["balance"]["purchasedCredits"], "100")
        self.assertEqual(result["balance"]["promotionalCredits"], "0")
        self.assertIsNone(result["credit"]["expiresAt"])

    def test_unknown_and_expired_codes_fail_without_a_credit(self) -> None:
        with self.assertRaises(bl.BillingError) as caught:
            bl.redeem_card(self.ledger, "C000000000000099", "account-a")
        self.assertEqual(caught.exception.code, "GIFT_CARD_NOT_FOUND")
        self.assertEqual(caught.exception.status, 404)

        bl.seed_cards(self.ledger, _cards(claimDeadline="2026-01-01T00:00:00Z"))
        with self.assertRaises(bl.BillingError) as caught:
            bl.redeem_card(self.ledger, CARD_A, "account-a")
        self.assertEqual(caught.exception.code, "GIFT_CARD_EXPIRED")
        self.assertEqual(bl.balance(self.ledger, "account-a")["available"], "0")

    def test_reseeding_same_card_is_a_duplicate_and_changed_content_conflicts(self) -> None:
        bl.seed_cards(self.ledger, _cards())
        again = bl.seed_cards(self.ledger, _cards())
        self.assertEqual((again["seeded"], again["duplicates"]), (0, 1))
        with self.assertRaises(bl.BillingError) as caught:
            bl.seed_cards(self.ledger, _cards(amount="26.00"))
        self.assertEqual(caught.exception.code, "CARD_CONFLICT")


class UsageTests(BillingBase):
    def test_usage_debit_is_idempotent_and_visible_in_balance(self) -> None:
        bl.seed_cards(self.ledger, _cards())
        bl.redeem_card(self.ledger, CARD_A, "account-a")
        first = bl.charge_usage(self.ledger, "account-a", "1.5", pool="promotional", source_id="receipt-1")
        self.assertFalse(first["duplicate"])
        self.assertEqual(first["balance"]["promotionalCredits"], "23.5")
        repeat = bl.charge_usage(self.ledger, "account-a", "1.5", pool="promotional", source_id="receipt-1")
        self.assertTrue(repeat["duplicate"])
        self.assertEqual(repeat["balance"]["promotionalCredits"], "23.5")
        self.assertEqual(bl.list_entries(self.ledger, "account-a")["count"], 2)

    def test_conflicting_or_insufficient_usage_is_rejected(self) -> None:
        bl.seed_cards(self.ledger, _cards())
        bl.redeem_card(self.ledger, CARD_A, "account-a")
        bl.charge_usage(self.ledger, "account-a", "1", pool="promotional", source_id="receipt-1")
        with self.assertRaises(bl.BillingError) as caught:
            bl.charge_usage(self.ledger, "account-a", "2", pool="promotional", source_id="receipt-1")
        self.assertEqual(caught.exception.code, "CHARGE_CONFLICT")
        with self.assertRaises(bl.BillingError) as caught:
            bl.charge_usage(self.ledger, "account-a", "999", pool="promotional", source_id="receipt-2")
        self.assertEqual(caught.exception.code, "INSUFFICIENT_CREDITS")

    def test_credit_usage_reports_pools_and_grants(self) -> None:
        bl.seed_cards(self.ledger, _cards())
        bl.redeem_card(self.ledger, CARD_A, "account-a")
        bl.charge_usage(self.ledger, "account-a", "5", pool="promotional", source_id="receipt-1")
        usage = bl.credit_usage(self.ledger, "account-a")
        self.assertEqual(usage["available"], "20")
        self.assertEqual(usage["promotional"]["remaining"], "20")
        self.assertEqual(usage["promotional"]["used"], "5")
        self.assertEqual(usage["promotionalGrants"][0]["remainingAmount"], "20")
        self.assertEqual(usage["promotionalGrants"][0]["source"]["type"], "gift_card")


class NoPaymentPathTests(unittest.TestCase):
    def test_module_has_no_network_or_payment_import(self) -> None:
        source = (ROOT / "selfhost/models/billing_ledger.py").read_text(encoding="utf-8")
        for forbidden in ("import urllib", "import requests", "import httpx", "import socket",
                          "stripe", "alipay", "wechatpay"):
            self.assertNotIn(forbidden, source)

    def test_cli_roundtrip_and_stable_error_shape(self) -> None:
        with tempfile.TemporaryDirectory(prefix="billing-cli-", dir=_tempdir()) as directory:
            root = Path(directory)
            ledger = root / "billing.sqlite"
            cards = root / "cards.json"
            cards.write_text(json.dumps({"cards": _cards()}), encoding="utf-8")
            seeded = subprocess.run(
                [sys.executable, str(CLI), "seed", "--ledger", str(ledger), "--cards", str(cards)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(seeded.returncode, 0, seeded.stderr)
            self.assertEqual(json.loads(seeded.stdout)["seeded"], 1)
            redeemed = subprocess.run(
                [sys.executable, str(CLI), "redeem", "--ledger", str(ledger),
                 "--code", CARD_A, "--account", "account-a"],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(redeemed.returncode, 0, redeemed.stderr)
            self.assertEqual(json.loads(redeemed.stdout)["balance"]["available"], "25")
            missing = subprocess.run(
                [sys.executable, str(CLI), "preview", "--ledger", str(ledger),
                 "--code", "C000000000000099"],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(missing.returncode, 2)
            error = json.loads(missing.stderr)["error"]
            self.assertEqual(error["code"], "GIFT_CARD_NOT_FOUND")
            self.assertEqual(error["status"], 404)


if __name__ == "__main__":
    unittest.main()
