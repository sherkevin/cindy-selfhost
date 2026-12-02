#!/usr/bin/env python3
"""Offline tests for the S08 receipt-level usage/cost ledger.

All receipts and prices are synthetic.  No model, provider, network or real
account is used.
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
from selfhost.models import usage_ledger as ul  # noqa: E402

CLI = ROOT / "selfhost" / "models" / "usage_ledger_cli.py"
SECRET = "sk-SYNTHETIC-LEDGER-NOT-A-REAL-KEY"


def _tempdir() -> str:
    parent = os.environ.get("CINDY_MODEL_PREVIEW_TMP")
    if parent:
        Path(parent).mkdir(parents=True, exist_ok=True)
        return tempfile.mkdtemp(prefix="usage-ledger-", dir=parent)
    return tempfile.mkdtemp(prefix="usage-ledger-")


class LedgerBase(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory(prefix="ledger-test-", dir=_tempdir())
        self.root = Path(self._dir.name)
        self.ledger = self.root / "ledger.sqlite"
        self.price = self.root / "prices.json"
        self.price.write_text(json.dumps({"schemaVersion": 1, "prices": {
            "prov:model-a": {
                "inputPerMtok": 0.5, "outputPerMtok": 1.5,
                "cacheReadPerMtok": 0.05, "cacheWritePerMtok": 0.5,
                "currency": "USD", "unit": "per_mtok",
            },
            "prov:model-cny": {
                "inputPerMtok": 2.0, "outputPerMtok": 4.0,
                "cacheReadPerMtok": 0.2, "cacheWritePerMtok": 2.0,
                "currency": "CNY", "unit": "per_mtok",
            },
            "prov:model-nocur": {
                "inputPerMtok": 1.0, "outputPerMtok": 2.0,
                "cacheReadPerMtok": 0.1, "cacheWritePerMtok": 1.0,
                "unit": "per_mtok",
            },
        }}, ensure_ascii=False))

    def tearDown(self) -> None:
        self._dir.cleanup()

    def _cli(self, *args: str) -> subprocess.CompletedProcess:
        environment = dict(os.environ)
        environment.pop("CINDY_MODEL_CONFIG_DIR", None)
        return subprocess.run(
            [sys.executable, str(CLI), *args], cwd=str(ROOT), env=environment,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
        )

    def _ok(self, result: subprocess.CompletedProcess) -> dict:
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def _error(self, result: subprocess.CompletedProcess) -> dict:
        self.assertEqual(result.returncode, 2, result.stderr)
        return json.loads(result.stderr)["error"]

    def receipt(self, receipt_id: str, *, account: str = "account-a", project: str = "project-a",
                task: str = "task-a", round_id: str = "round-1", engine: str = "claude-code",
                model: str = "model-a", provider: str = "prov", billing: str = "provider",
                usage: dict | None = None, cost: dict | None = None, **extra) -> dict:
        usage = usage if usage is not None else {
            "inputTokens": 1000, "outputTokens": 200,
            "cacheReadTokens": 300, "cacheCreateTokens": 50,
        }
        model_usage = dict(usage)
        if cost is not None and cost.get("currency") == "USD":
            model_usage["costUSD"] = cost["amount"]
        value = {
            "receiptId": receipt_id, "accountId": account, "projectId": project,
            "taskId": task, "roundId": round_id, "engine": engine,
            "providerId": provider, "billingSource": billing, "model": model,
            "at": "2026-12-02T10:00:00Z",
            "modelUsage": {model: model_usage},
        }
        if cost is not None:
            value["turnCost"] = cost
        value.update(extra)
        return value

    def write_receipts(self, receipts, name: str = "receipts.json") -> Path:
        path = self.root / name
        path.write_text(json.dumps(receipts, ensure_ascii=False))
        return path

    def import_file(self, receipts, *, price: bool = True, extra: tuple[str, ...] = ()) -> dict:
        path = self.write_receipts(receipts)
        args = ["import", "--ledger", str(self.ledger), "--receipt", str(path)]
        if price:
            args += ["--price", str(self.price)]
        args.extend(extra)
        return self._ok(self._cli(*args))

    def list(self, *extra: str) -> dict:
        return self._ok(self._cli("list", "--ledger", str(self.ledger), *extra))

    def summary(self, *extra: str) -> dict:
        return self._ok(self._cli("summary", "--ledger", str(self.ledger), *extra))


class ImportQueryTests(LedgerBase):
    def test_native_receipt_import_filters_and_redaction(self) -> None:
        receipt = self.receipt(
            "r-1", usage={"inputTokens": 1000, "outputTokens": 200,
                          "cacheReadTokens": 300, "cacheCreateTokens": 50},
            messages=[{"role": "user", "content": "private task text"}],
            credential=SECRET, baseUrl="https://private.example.invalid",
            path="/data3/private/project",
        )
        result = self.import_file([receipt])
        self.assertEqual(result["imported"], 1)
        self.assertEqual(result["duplicates"], 0)
        listed = self.list()
        self.assertEqual(listed["count"], 1)
        row = listed["receipts"][0]
        self.assertEqual(row["accountId"], "account-a")
        self.assertEqual(row["projectId"], "project-a")
        self.assertEqual(row["taskId"], "task-a")
        self.assertEqual(row["engine"], "claude-code")
        self.assertEqual(row["model"], "model-a")
        self.assertEqual(row["usage"]["totalTokens"], 1550)
        self.assertEqual(row["usage"]["status"], "exact")
        self.assertIsNone(row["reportedCost"])
        self.assertEqual(row["costStatus"], "estimated")
        self.assertEqual(row["estimatedCosts"][0]["currency"], "USD")
        self.assertGreater(row["estimatedCosts"][0]["amount"], 0)
        self.assertEqual(row["redactedFieldCount"], 4)
        self.assertIn("sensitive-fields-ignored", row["warnings"])
        text = self.ledger.read_bytes().decode("utf-8", "ignore")
        for forbidden in (SECRET, "private.example.invalid", "private task text", "/data3/private"):
            self.assertNotIn(forbidden, text)
        rendered = json.dumps(listed, ensure_ascii=False)
        self.assertNotIn(SECRET, rendered)
        self.assertNotIn("private.example.invalid", rendered)

        self.assertEqual(self.list("--account", "account-a")["count"], 1)
        self.assertEqual(self.list("--account", "someone-else")["count"], 0)
        self.assertEqual(self.list("--project", "project-a")["count"], 1)
        self.assertEqual(self.list("--task", "task-a")["count"], 1)
        self.assertEqual(self.list("--model", "model-a")["count"], 1)
        self.assertEqual(self.list("--engine", "codex")["count"], 0)
        self.assertEqual(self.list("--currency", "USD")["count"], 1)
        self.assertEqual(self.list("--currency", "CNY")["count"], 0)
        self.assertEqual(self.list("--partner", "missing")["count"], 0)

    def test_service_result_shape_and_fallback_metadata(self) -> None:
        raw = {
            "detail": "redacted",
            "selection": {"engine": "pi", "providerId": "prov", "model": "model-a"},
            "result": {
                "operation": "start", "sessionId": "synthetic-session",
                "modelUsage": {"model-a": {
                    "inputTokens": 10, "outputTokens": 2,
                    "cacheReadInputTokens": 1, "cacheCreationInputTokens": 0,
                }},
                "total_cost_usd": 0.01,
                "text": "private result text",
            },
        }
        path = self.write_receipts([raw])
        result = self._ok(self._cli(
            "import", "--ledger", str(self.ledger), "--receipt", str(path),
            "--price", str(self.price), "--account", "account-b", "--project", "project-b",
            "--task", "task-b", "--round", "round-b", "--receipt-id", "service-r",
        ))
        self.assertEqual(result["imported"], 1)
        row = self.list()["receipts"][0]
        self.assertEqual(row["receiptId"], "service-r")
        self.assertEqual(row["engine"], "pi")
        self.assertEqual(row["providerId"], "prov")
        self.assertEqual(row["model"], "model-a")
        self.assertEqual(row["usage"]["totalTokens"], 13)
        self.assertEqual(row["reportedCost"]["amount"], 0.01)
        self.assertEqual(row["reportedCost"]["currency"], "USD")

    def test_top_level_usage_survives_canonical_only_model_usage(self) -> None:
        raw = {
            "receiptId": "native-canonical", "accountId": "account-a",
            "projectId": "project-a", "taskId": "task-a", "roundId": "round-native",
            "engine": "claude-code", "model": "model-a", "providerId": "prov",
            "at": "2026-12-02T12:00:00Z",
            "modelUsage": {"model-a": {"canonicalModel": "model-a"}},
            "usage": {"input_tokens": 5, "output_tokens": 2,
                      "cache_read_input_tokens": 1, "cache_creation_input_tokens": 0},
            "total_cost_usd": 0.01,
        }
        self.import_file([raw])
        row = self.list()["receipts"][0]
        self.assertEqual(row["usage"]["totalTokens"], 8)
        self.assertEqual(row["usage"]["status"], "exact")
        self.assertEqual(row["reportedCost"]["currency"], "USD")

    def test_upstream_agent_meta_shape(self) -> None:
        raw = {
            "receiptId": "agent-meta-1",
            "accountId": "account-a",
            "projectId": "project-a",
            "taskId": "task-a",
            "roundId": "round-meta",
            "engine": "claude-code",
            "model": "model-a",
            "providerId": "prov",
            "at": "2026-12-02T12:00:00Z",
            "agentMeta": {
                "turnCost": {"amount": 0.02, "currency": "USD", "kind": "actual-cost"},
                "turnUsageDetails": {
                    "inputTokens": 10, "outputTokens": 2,
                    "cacheReadTokens": 1, "cacheCreateTokens": 0,
                    "perModelTokens": [{
                        "model": "model-a", "inputTokens": 10, "outputTokens": 2,
                        "cacheReadTokens": 1, "cacheCreateTokens": 0,
                    }],
                },
            },
        }
        self.import_file([raw])
        row = self.list()["receipts"][0]
        self.assertEqual(row["usage"]["totalTokens"], 13)
        self.assertEqual(row["reportedCost"]["currency"], "USD")
        self.assertEqual(row["reportedCost"]["amount"], 0.02)

    def test_native_usage_payload_is_sanitized(self) -> None:
        from selfhost.models.native_claude import _usage_payload
        payload = _usage_payload({
            "usage": {"input_tokens": 3, "output_tokens": 4,
                      "cache_read_input_tokens": 5, "cache_creation_input_tokens": 6,
                      "credential": SECRET},
            "modelUsage": {
                "model-a": {"inputTokens": 3, "outputTokens": 4, "costUSD": 0.01,
                            "baseUrl": "https://private.invalid"},
                "model-empty": {"canonicalModel": "model-empty"},
            },
            "messages": [{"content": "private"}],
        })
        self.assertEqual(payload["input_tokens"], 3)
        self.assertEqual(payload["modelUsage"]["model-a"]["costUSD"], 0.01)
        self.assertNotIn("credential", payload)
        self.assertNotIn("baseUrl", payload["modelUsage"]["model-a"])
        self.assertNotIn("model-empty", payload["modelUsage"])

    def test_jsonl_input(self) -> None:
        path = self.root / "receipts.jsonl"
        path.write_text("\n".join(json.dumps(self.receipt(f"jsonl-{index}", round_id=f"round-{index}"))
                                  for index in range(3)) + "\n")
        result = self._ok(self._cli(
            "import", "--ledger", str(self.ledger), "--receipt", str(path), "--price", str(self.price),
        ))
        self.assertEqual(result["imported"], 3)
        self.assertEqual(self.list()["count"], 3)


class DuplicateAndConflictTests(LedgerBase):
    def test_duplicate_receipt_is_idempotent(self) -> None:
        receipt = self.receipt("dup-1")
        first = self.import_file([receipt])
        self.assertEqual(first["imported"], 1)
        before = self.ledger.read_bytes()
        second = self.import_file([receipt])
        self.assertEqual(second["imported"], 0)
        self.assertEqual(second["duplicates"], 1)
        self.assertEqual(self.ledger.read_bytes(), before)
        self.assertEqual(self.list()["count"], 1)
        self.assertEqual(len(self.list()["receipts"][0]["models"]), 1)

    def test_same_receipt_id_different_content_is_rejected_without_change(self) -> None:
        self.import_file([self.receipt("same-id")])
        before = self.ledger.read_bytes()
        changed = self.receipt("same-id", usage={
            "inputTokens": 999, "outputTokens": 1, "cacheReadTokens": 0, "cacheCreateTokens": 0,
        })
        result = self._cli(
            "import", "--ledger", str(self.ledger), "--receipt", str(self.write_receipts([changed])),
            "--price", str(self.price),
        )
        self.assertEqual(self._error(result)["code"], "RECEIPT_CONFLICT")
        self.assertEqual(self.ledger.read_bytes(), before)
        self.assertEqual(self.list()["count"], 1)

    def test_same_round_different_receipt_is_deduplicated_or_rejected(self) -> None:
        self.import_file([self.receipt("round-a")])
        before = self.ledger.read_bytes()
        same = self.receipt("round-a-replay", round_id="round-1")
        replay = self._ok(self._cli(
            "import", "--ledger", str(self.ledger), "--receipt", str(self.write_receipts([same])),
            "--price", str(self.price),
        ))
        self.assertEqual(replay["duplicates"], 1)
        self.assertEqual(self.ledger.read_bytes(), before)
        changed = self.receipt("round-a-replay", round_id="round-1", usage={
            "inputTokens": 999, "outputTokens": 1, "cacheReadTokens": 0, "cacheCreateTokens": 0,
        })
        result = self._cli(
            "import", "--ledger", str(self.ledger), "--receipt", str(self.write_receipts([changed])),
            "--price", str(self.price),
        )
        self.assertEqual(self._error(result)["code"], "RECEIPT_CONFLICT")
        self.assertEqual(self.ledger.read_bytes(), before)

    def test_concurrent_duplicate_import_records_one_receipt(self) -> None:
        path = self.write_receipts([self.receipt("concurrent-1")])
        environment = dict(os.environ)
        environment.pop("CINDY_MODEL_CONFIG_DIR", None)
        jobs = [subprocess.Popen(
            [sys.executable, str(CLI), "import", "--ledger", str(self.ledger),
             "--receipt", str(path), "--price", str(self.price)],
            cwd=str(ROOT), env=environment, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) for _ in range(4)]
        outputs = [job.communicate(timeout=60) for job in jobs]
        self.assertEqual([job.returncode for job in jobs], [0, 0, 0, 0], outputs)
        parsed = [json.loads(out[0]) for out in outputs]
        self.assertEqual(sum(item["imported"] for item in parsed), 1)
        self.assertEqual(sum(item["duplicates"] for item in parsed), 3)
        self.assertEqual(self.list()["count"], 1)

    def test_two_users_two_engines_two_tasks_and_two_rounds(self) -> None:
        receipts = []
        for account, engine in (("account-a", "claude-code"), ("account-b", "codex")):
            for task in ("task-1", "task-2"):
                for round_id in ("round-1", "round-2"):
                    receipts.append(self.receipt(
                        f"{account}-{engine}-{task}-{round_id}", account=account,
                        project=f"project-{account}", task=task, round_id=round_id,
                        engine=engine, model="model-a",
                    ))
        result = self.import_file(receipts)
        self.assertEqual(result["imported"], 8)
        self.assertEqual(self.list("--account", "account-a")["count"], 4)
        self.assertEqual(self.list("--account", "account-b", "--engine", "codex")["count"], 4)
        self.assertEqual(self.list("--task", "task-2")["count"], 4)
        summary = self.summary()
        self.assertEqual(summary["totals"]["receiptCount"], 8)
        self.assertEqual(len(summary["byAccount"]), 2)
        self.assertEqual(len(summary["byEngine"]), 2)
        self.assertEqual({row["value"] for row in summary["byTask"]}, {"task-1", "task-2"})
        self.assertEqual({row["value"] for row in summary["byModel"]}, {"model-a"})


class ExampleInputTests(LedgerBase):
    def test_example_receipt_and_price_are_valid(self) -> None:
        receipt = ROOT / "selfhost" / "models" / "usage-receipt.example.json"
        price = ROOT / "selfhost" / "models" / "prices.example.json"
        result = self._ok(self._cli(
            "import", "--ledger", str(self.ledger), "--receipt", str(receipt),
            "--price", str(price),
        ))
        self.assertEqual(result["imported"], 1)
        row = self.list()["receipts"][0]
        self.assertEqual(row["model"], "deepseek-flash")
        self.assertEqual(row["pricing"]["currency"], "USD")
        self.assertEqual(row["reportedCost"]["currency"], "USD")
        self.assertEqual(row["costStatus"], "reported")
        self.assertIn("estimatedCosts", row)


class PriceAndMissingDataTests(LedgerBase):
    def test_price_change_keeps_historical_snapshot_and_separate_currencies(self) -> None:
        self.import_file([self.receipt("usd-1", round_id="usd-round")])
        first = self.list()["receipts"][0]
        usd_price = first["pricing"]
        self.assertEqual(usd_price["currency"], "USD")
        changed = {"schemaVersion": 1, "prices": {
            "prov:model-a": {
                "inputPerMtok": 9.0, "outputPerMtok": 18.0,
                "cacheReadPerMtok": 0.9, "cacheWritePerMtok": 9.0,
                "currency": "CNY", "unit": "per_mtok",
            },
        }}
        self.price.write_text(json.dumps(changed))
        self.import_file([self.receipt("cny-1", round_id="cny-round")])
        rows = {row["receiptId"]: row for row in self.list()["receipts"]}
        self.assertEqual(rows["usd-1"]["pricing"], usd_price)
        self.assertEqual(rows["cny-1"]["pricing"]["currency"], "CNY")
        self.assertEqual(rows["usd-1"]["estimatedCosts"][0]["currency"], "USD")
        self.assertEqual(rows["cny-1"]["estimatedCosts"][0]["currency"], "CNY")
        prices = self._ok(self._cli("prices", "--ledger", str(self.ledger)))["prices"]
        self.assertEqual(len(prices), 2)
        summary = self.summary()
        currencies = {(item["currency"], item["kind"]) for item in summary["totals"]["costs"]}
        self.assertEqual(currencies, {("USD", "value-estimate"), ("CNY", "value-estimate")})
        # A duplicate of the first receipt after the price change must keep the
        # original price and not create a second charge.
        duplicate = self.import_file([self.receipt("usd-1", round_id="usd-round")])
        self.assertEqual(duplicate["duplicates"], 1)
        reread = {row["receiptId"]: row for row in self.list()["receipts"]}
        self.assertEqual(reread["usd-1"]["pricing"], usd_price)
        self.assertEqual(len(self._ok(self._cli("prices", "--ledger", str(self.ledger)))["prices"]), 2)

    def test_receipt_embedded_price_is_used_without_price_file(self) -> None:
        receipt = self.receipt(
            "embedded-price", model="model-embedded", provider="prov-a", round_id="r-embedded",
            usage={"inputTokens": 100, "outputTokens": 10,
                   "cacheReadTokens": 0, "cacheCreateTokens": 0},
        )
        receipt["price"] = {
            "inputPerMtok": 1.0, "outputPerMtok": 2.0,
            "cacheReadPerMtok": 0.1, "cacheWritePerMtok": 1.0,
            "currency": "USD", "unit": "per_mtok",
        }
        self.import_file([receipt], price=False)
        row = self.list()["receipts"][0]
        self.assertEqual(row["costStatus"], "estimated")
        self.assertEqual(row["pricing"]["currency"], "USD")
        self.assertEqual(row["estimatedCosts"][0]["currency"], "USD")
        self.assertAlmostEqual(row["estimatedCosts"][0]["amount"], 0.00012, places=12)

    def test_missing_price_tokens_gift_unknown_and_unknown_currency(self) -> None:
        receipts = [
            self.receipt("priced", model="model-a", round_id="r1"),
            self.receipt("unpriced", model="unpriced-model", round_id="r2"),
            self.receipt("no-token", model="model-a", round_id="r3",
                         usage={"inputTokens": None, "outputTokens": None,
                                "cacheReadTokens": None, "cacheCreateTokens": None}),
            self.receipt("gift", model="unpriced-model", round_id="r4", billing="gift"),
            self.receipt("subscription", model="model-a", round_id="r5", billing="subscription"),
            self.receipt("unknown-currency", model="model-nocur", round_id="r6"),
            self.receipt("unknown-billing", model="unpriced-model", round_id="r7", billing="mystery"),
        ]
        self.import_file(receipts)
        rows = {row["receiptId"]: row for row in self.list()["receipts"]}
        self.assertEqual(rows["priced"]["costStatus"], "estimated")
        self.assertEqual(rows["unpriced"]["costStatus"], "missing-price")
        self.assertIsNone(rows["unpriced"]["cost"])
        self.assertEqual(rows["unpriced"]["billingSource"], "provider")
        self.assertIsNone(rows["no-token"]["usage"]["inputTokens"])
        self.assertIsNone(rows["no-token"]["usage"]["totalTokens"])
        self.assertEqual(rows["no-token"]["costStatus"], "missing-tokens")
        self.assertEqual(rows["gift"]["billingSource"], "platform-gift")
        self.assertEqual(rows["gift"]["costStatus"], "platform-gift-no-price")
        self.assertIsNone(rows["gift"]["cost"])
        self.assertEqual(rows["subscription"]["costStatus"], "subscription-value")
        self.assertEqual(rows["unknown-currency"]["costStatus"], "missing-currency")
        self.assertIsNone(rows["unknown-currency"]["cost"])
        self.assertEqual(rows["unknown-billing"]["billingSource"], "unknown")
        summary = self.summary()
        self.assertEqual(summary["totals"]["costState"]["missing-price"], 2)
        self.assertEqual(summary["totals"]["costState"]["missing-tokens"], 1)
        self.assertEqual(summary["totals"]["costState"]["platform-gift-no-price"], 1)
        self.assertEqual(summary["totals"]["costState"]["missing-currency"], 1)
        # Missing token components are not zeros in the aggregate.
        missing_only = self.summary("--task", "task-a")
        self.assertGreaterEqual(missing_only["totals"]["tokenStatus"]["missing"], 1)
        self.assertIsNotNone(missing_only["totals"]["tokens"]["inputTokens"])


class PersistenceAndErrorsTests(LedgerBase):
    def test_restart_show_and_filter_persistence(self) -> None:
        self.import_file([self.receipt("persist-1"), self.receipt("persist-2", account="account-b")])
        first = self._ok(self._cli("list", "--ledger", str(self.ledger)))
        second = self._ok(self._cli("list", "--ledger", str(self.ledger), "--account", "account-b"))
        self.assertEqual(first["count"], 2)
        self.assertEqual(second["count"], 1)
        shown = self._ok(self._cli("show", "--ledger", str(self.ledger), "--receipt-id", "persist-1"))
        self.assertEqual(shown["receiptId"], "persist-1")
        self.assertEqual(len(shown["models"]), 1)
        self.assertEqual(oct(os.stat(self.ledger).st_mode & 0o777), "0o600")

    def test_malformed_and_invalid_receipts_do_not_change_ledger(self) -> None:
        self.import_file([self.receipt("good")])
        before = self.ledger.read_bytes()
        bad = self.root / "bad.json"
        bad.write_text("{not-json")
        result = self._cli("import", "--ledger", str(self.ledger), "--receipt", str(bad),
                           "--price", str(self.price))
        self.assertEqual(self._error(result)["code"], "RECEIPT_INVALID")
        self.assertEqual(self.ledger.read_bytes(), before)

        missing = self.receipt("missing")
        del missing["accountId"]
        result = self._cli("import", "--ledger", str(self.ledger),
                           "--receipt", str(self.write_receipts([missing])),
                           "--price", str(self.price))
        self.assertEqual(self._error(result)["code"], "RECEIPT_METADATA_MISSING")
        self.assertEqual(self.ledger.read_bytes(), before)

        bad_engine = self.receipt("bad-engine", engine="not-an-engine")
        result = self._cli("import", "--ledger", str(self.ledger),
                           "--receipt", str(self.write_receipts([bad_engine])),
                           "--price", str(self.price))
        self.assertEqual(self._error(result)["code"], "RECEIPT_ENGINE_INVALID")
        self.assertEqual(self.ledger.read_bytes(), before)

    def test_invalid_price_file_rejects_without_ledger_change(self) -> None:
        self.import_file([self.receipt("price-base")])
        before = self.ledger.read_bytes()
        bad_price = self.root / "bad-prices.json"
        bad_price.write_text(json.dumps({"schemaVersion": 2, "prices": {}}))
        path = self.write_receipts([self.receipt("price-bad", round_id="round-bad-price")])
        result = self._cli("import", "--ledger", str(self.ledger), "--receipt", str(path),
                           "--price", str(bad_price))
        self.assertEqual(self._error(result)["code"], "PRICE_FILE_INVALID")
        self.assertEqual(self.ledger.read_bytes(), before)

    def test_missing_ledger_readers_are_empty_not_created(self) -> None:
        missing = self.root / "missing.sqlite"
        listed = self._ok(self._cli("list", "--ledger", str(missing)))
        self.assertFalse(listed["ledgerExists"])
        self.assertEqual(listed["count"], 0)
        summary = self._ok(self._cli("summary", "--ledger", str(missing)))
        self.assertEqual(summary["receiptCount"], 0)
        self.assertFalse(missing.exists())

    def test_dry_run_does_not_create_ledger(self) -> None:
        path = self.write_receipts([self.receipt("dry")])
        result = self._ok(self._cli(
            "import", "--ledger", str(self.ledger), "--receipt", str(path),
            "--price", str(self.price), "--dry-run",
        ))
        self.assertTrue(result["dryRun"])
        self.assertFalse(self.ledger.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
