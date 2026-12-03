#!/usr/bin/env python3
"""Offline M05/N09 provider-share authorization and member-budget tests.

All accounts, providers, budgets and receipts are synthetic.  The module never
reads a credential value or makes a model/network request.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from selfhost.models import provider_sharing as ps  # noqa: E402
from selfhost.models import provider_sharing_runner as psr  # noqa: E402
from selfhost.models import provider_sharing_remote as remote  # noqa: E402

CLI = ROOT / "selfhost" / "models" / "provider_sharing_cli.py"
NOW = "2026-12-03T12:00:00Z"
ENV_NAME = "SYNTHETIC_PROVIDER_KEY"
SECRET = "sk-SYNTHETIC-PROVIDER-SECRET-NOT-A-REAL-KEY"


def _tempdir() -> str:
    parent = os.environ.get("CINDY_MODEL_PREVIEW_TMP")
    if parent:
        Path(parent).mkdir(parents=True, exist_ok=True)
        return tempfile.mkdtemp(prefix="provider-sharing-", dir=parent)
    return tempfile.mkdtemp(prefix="provider-sharing-")


class ShareBase(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory(prefix="share-test-", dir=_tempdir())
        self.root = Path(self._dir.name)
        self.config = self.root / "shares.json"
        self.state = self.root / "share-state.sqlite"
        self.auth_key = self.root / "auth.key"
        self.auth_key.write_bytes(os.urandom(32))
        os.chmod(self.auth_key, 0o600)
        self.principals: dict[str, str] = {}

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

    def make_share(self, *, members: tuple[tuple[str, int, str], ...] = (("member-a", 100, "tokens"),),
                   share: str = "share-a", owner: str = "owner-a", models: tuple[str, ...] = ("model-a", "model-b")) -> None:
        self._ok(self._cli(
            "share-set", "--config", str(self.config), "--share", share, "--owner", owner,
            "--provider", "prov-a", "--label", "Synthetic provider", "--engine", "claude-code",
            "--credential-env", ENV_NAME, "--owner-profile", "shared-owner",
            "--owner-provider", "provider-a", "--models", ",".join(models),
        ))
        for member, limit, unit in members:
            self._ok(self._cli(
                "member-set", "--config", str(self.config), "--share", share, "--member", member,
                "--unit", unit, "--limit", str(limit), "--window-days", "7",
            ))
            self.issue_principal(member)

    def issue_principal(self, member: str) -> str:
        token = self._ok(self._cli(
            "principal-issue", "--config", str(self.config), "--auth-key", str(self.auth_key),
            "--account", member, "--share", "share-a", "--model", "model-a",
            "--expires-at", "2027-01-01T00:00:00Z", "--now", NOW,
        ))["principal"]
        self.principals[member] = token
        return token

    def select(self, member: str | None = "member-a", model: str = "model-a", *extra: str) -> dict:
        args = ["select", "--config", str(self.config), "--state", str(self.state),
                "--share", "share-a", "--model", model, "--now", NOW]
        if member is not None:
            args += ["--principal", self.principals[member], "--auth-key", str(self.auth_key)]
        args.extend(extra)
        return self._ok(self._cli(*args))

    def select_error(self, member: str | None = "member-a", model: str = "model-a", *extra: str) -> dict:
        args = ["select", "--config", str(self.config), "--state", str(self.state),
                "--share", "share-a", "--model", model, "--now", NOW]
        if member is not None:
            args += ["--principal", self.principals[member], "--auth-key", str(self.auth_key)]
        args.extend(extra)
        return self._error(self._cli(*args))

    def record(self, receipt_id: str, *, member: str = "member-a", model: str = "model-a",
               input_tokens: int | None = 60, output_tokens: int | None = 10,
               cache_read: int | None = None, cache_create: int | None = None,
               cost: tuple[float, str] | None = None, status: str | None = None,
               expect: int = 0) -> dict:
        args = ["record", "--config", str(self.config), "--state", str(self.state),
                "--share", "share-a", "--principal", self.principals[member],
                "--auth-key", str(self.auth_key), "--receipt-id", receipt_id,
                "--model", model, "--now", NOW]
        if input_tokens is not None:
            args += ["--input-tokens", str(input_tokens)]
        if output_tokens is not None:
            args += ["--output-tokens", str(output_tokens)]
        if cache_read is not None:
            args += ["--cache-read-tokens", str(cache_read)]
        if cache_create is not None:
            args += ["--cache-create-tokens", str(cache_create)]
        if cost is not None:
            args += ["--cost-amount", str(cost[0]), "--cost-currency", cost[1]]
        if status is not None:
            args += ["--status", status]
        result = self._cli(*args)
        if expect == 0:
            return self._ok(result)
        return self._error(result)

    def status(self, member: str = "member-a") -> dict:
        return self._ok(self._cli(
            "status", "--config", str(self.config), "--state", str(self.state),
            "--share", "share-a", "--principal", self.principals[member],
            "--auth-key", str(self.auth_key), "--now", NOW,
        ))

    def usage(self) -> dict:
        return self._ok(self._cli(
            "usage", "--config", str(self.config), "--state", str(self.state), "--share", "share-a",
        ))


class AuthorizationTests(ShareBase):
    def test_member_route_hides_provider_key_and_owner_is_explicit(self) -> None:
        self.make_share()
        selected = self.select()
        self.assertEqual(selected["model"], "model-a")
        self.assertEqual(selected["credential"]["source"], "shared-provider")
        self.assertNotIn("credentialEnv", selected)
        self.assertNotIn(ENV_NAME, json.dumps(selected))
        self.assertEqual(selected["authorization"]["used"], 0)
        self.assertEqual(selected["authorization"]["limit"], 100)
        owner = self.select(None, "model-a", "--account", "owner-a")
        self.assertEqual(owner["authorization"]["role"], "owner")
        self.assertEqual(owner["authorization"]["exempt"], "owner")
        self.assertEqual(owner["credential"]["source"], "shared-provider")
        self.assertNotIn(ENV_NAME, json.dumps(owner))
        self.assertEqual(self.select_error(model="not-shared")["code"], "MODEL_NOT_SHARED")
        forged = self._cli(
            "select", "--config", str(self.config), "--state", str(self.state),
            "--share", "share-a", "--model", "model-a", "--principal", "v1.forged.token",
            "--auth-key", str(self.auth_key), "--now", NOW,
        )
        self.assertEqual(self._error(forged)["code"], "AUTHENTICATION_FAILED")
        self.assertEqual(self.select_error(None, "model-a", "--account", "intruder")["code"],
                         "AUTHENTICATION_REQUIRED")

    def test_share_and_member_config_are_private_and_credential_free(self) -> None:
        self.make_share()
        self.assertEqual(oct(os.stat(self.config).st_mode & 0o777), "0o600")
        text = self.config.read_text()
        self.assertIn(ENV_NAME, text)  # environment name only, never a value
        self.assertNotIn(SECRET, text)
        self.assertNotIn("SYNTHETIC_PROVIDER_SECRET", text)
        self.assertIn("member-a", text)
        selected_text = json.dumps(self.select())
        status_text = json.dumps(self.status())
        self.assertNotIn(ENV_NAME, selected_text)
        self.assertNotIn(ENV_NAME, status_text)
        self.assertNotIn(SECRET, selected_text + status_text)

    def test_authenticated_principal_resolves_member(self) -> None:
        self.make_share()
        selected = self.select("member-a")
        self.assertEqual(selected["authorization"]["role"], "member")
        self.assertEqual(selected["authorization"]["memberId"], "member-a")
        self.assertIsNotNone(selected["executionTicket"])
        self.assertNotIn(ENV_NAME, selected["executionTicket"])

    def test_owner_and_member_model_lists_are_explicit(self) -> None:
        self.make_share(models=("model-a",))
        self.select(model="model-a")
        self.assertEqual(self.select_error(model="model-b")["code"], "MODEL_NOT_SHARED")


class BudgetTests(ShareBase):
    def test_budget_deducts_atomic_and_blocks_next_request(self) -> None:
        self.make_share()
        first = self.record("r1", input_tokens=60, output_tokens=10)
        self.assertTrue(first["billed"])
        self.assertEqual(first["budget"]["used"], 70)
        self.assertEqual(first["budget"]["remaining"], 30)
        # A completed request over the threshold is still recorded; only the
        # next admission is refused.
        second = self.record("r2", input_tokens=30, output_tokens=10)
        self.assertTrue(second["billed"])
        self.assertTrue(second["overBudget"])
        self.assertEqual(second["budget"]["used"], 110)
        self.assertEqual(second["budget"]["remaining"], 0)
        selected = self.select_error()
        self.assertEqual(selected["code"], "MEMBER_BUDGET_EXCEEDED")
        self.assertEqual(len(self.usage()["receipts"]), 2)
        # Cache counters are excluded from the member input+output metric.
        third = self.record("r3", member="member-a", input_tokens=0, output_tokens=0,
                            cache_read=9999, cache_create=9999)
        self.assertEqual(third["budget"]["used"], 110)
        self.assertEqual(len(self.usage()["receipts"]), 3)

    def test_failed_and_duplicate_receipts_do_not_double_charge(self) -> None:
        self.make_share()
        self.record("r1", input_tokens=50, output_tokens=10)
        duplicate = self.record("r1", input_tokens=50, output_tokens=10)
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(duplicate["budget"]["used"], 60)
        failed = self.record("failed-1", input_tokens=500, output_tokens=500, status="failed")
        self.assertFalse(failed["billed"])
        self.assertEqual(self.status()["budget"]["used"], 60)
        self.assertEqual(self.status()["budget"]["remaining"], 40)
        self.assertEqual(len(self.usage()["receipts"]), 2)
        conflict = self.record("r1", input_tokens=1, output_tokens=1, expect=2)
        self.assertEqual(conflict["code"], "RECEIPT_CONFLICT")
        self.assertEqual(self.status()["budget"]["used"], 60)

    def test_receipt_status_failed_is_not_billed_even_without_flag(self) -> None:
        self.make_share(models=("model-a",))
        receipt = {
            "receiptId": "failed-raw", "accountId": "member-a", "model": "model-a",
            "status": "failed",
            "usage": {"inputTokens": 500, "outputTokens": 500},
        }
        path = self.root / "failed.json"
        path.write_text(json.dumps(receipt))
        result = self._ok(self._cli(
            "record", "--config", str(self.config), "--state", str(self.state), "--share", "share-a",
            "--principal", self.principals["member-a"], "--auth-key", str(self.auth_key),
            "--receipt", str(path), "--now", NOW,
        ))
        self.assertFalse(result["billed"])
        self.assertEqual(self.status()["budget"]["used"], 0)
        self.assertEqual(self.usage()["receipts"][0]["status"], "failed")

    def test_execution_ticket_allows_late_receipt_after_revoke(self) -> None:
        self.make_share()
        selected = self.select("member-a")
        ticket = selected["executionTicket"]
        self.assertIsInstance(ticket, str)
        self._ok(self._cli(
            "revoke", "--config", str(self.config), "--share", "share-a", "--member", "member-a",
            "--now", NOW,
        ))
        receipt = {
            "receiptId": "ticket-late", "accountId": "member-a", "model": "model-a",
            "usage": {"inputTokens": 12, "outputTokens": 3},
        }
        path = self.root / "ticket-late.json"
        path.write_text(json.dumps(receipt))
        result = self._ok(self._cli(
            "record", "--config", str(self.config), "--state", str(self.state), "--share", "share-a",
            "--execution-ticket", ticket, "--auth-key", str(self.auth_key),
            "--receipt", str(path), "--now", NOW,
        ))
        self.assertTrue(result["billed"])
        self.assertTrue(result["late"])
        self.assertEqual(result["budget"]["used"], 15)
        self.assertEqual(self.select_error()["code"], "MEMBER_REVOKED")

    def test_self_reported_member_without_principal_is_rejected(self) -> None:
        self.make_share()
        result = self._cli(
            "record", "--config", str(self.config), "--state", str(self.state), "--share", "share-a",
            "--member", "member-a", "--receipt-id", "spoof", "--model", "model-a",
            "--input-tokens", "1", "--output-tokens", "1", "--now", NOW,
        )
        self.assertEqual(self._error(result)["code"], "AUTHENTICATION_REQUIRED")

    def test_same_round_new_receipt_id_is_deduplicated(self) -> None:
        self.make_share()
        first = {
            "receiptId": "round-r1", "accountId": "member-a", "projectId": "provider-share",
            "taskId": "share-a", "roundId": "round-1", "engine": "claude-code",
            "providerId": "prov-a", "model": "model-a",
            "usage": {"inputTokens": 20, "outputTokens": 5},
        }
        second = {**first, "receiptId": "round-r2"}
        path1 = self.root / "round1.json"
        path2 = self.root / "round2.json"
        path1.write_text(json.dumps(first))
        path2.write_text(json.dumps(second))
        for path in (path1, path2):
            result = self._ok(self._cli(
                "record", "--config", str(self.config), "--state", str(self.state),
                "--share", "share-a", "--principal", self.principals["member-a"],
                "--auth-key", str(self.auth_key), "--receipt", str(path), "--now", NOW,
            ))
            if path == path2:
                self.assertTrue(result["duplicate"])
        self.assertEqual(self.status()["budget"]["used"], 25)

    def test_late_receipt_after_member_revoke_records_usage_and_blocks_next(self) -> None:
        self.make_share()
        self.record("before", input_tokens=10, output_tokens=5)
        self._ok(self._cli(
            "revoke", "--config", str(self.config), "--share", "share-a", "--member", "member-a",
            "--now", NOW,
        ))
        late = self.record("after", input_tokens=10, output_tokens=5)
        self.assertTrue(late["billed"])
        self.assertTrue(late["late"])
        self.assertEqual(late["budget"]["used"], 30)
        self.assertEqual(self.select_error()["code"], "MEMBER_REVOKED")
        self.assertEqual(len(self.usage()["receipts"]), 2)

    def test_upstream_ratio_budget_is_supported(self) -> None:
        document = {
            "schemaVersion": 1,
            "providers": {"prov-a": {"label": "Synthetic provider", "engine": "claude-code",
                                     "credentialEnv": ENV_NAME, "ownerProfileId": "shared-owner",
                                     "ownerProviderId": "provider-a"}},
            "shares": [{
                "shareId": "share-a", "ownerAccountId": "owner-a", "providerId": "prov-a",
                "models": ["model-a", "model-b"],
                "members": [{
                    "memberId": "member-a",
                    "budget": {
                        "basis": "member-input-output-7d", "enabled": True,
                        "recommendedModel": "model-b",
                        "rules": [{"id": "rule-a", "models": ["model-a"], "maxPercent": 50}],
                    },
                }],
            }],
        }
        self.config.write_text(json.dumps(document))
        self.issue_principal("member-a")
        self.record("ratio-a", input_tokens=60, output_tokens=0)
        self.record("ratio-b", model="model-b", input_tokens=40, output_tokens=0)
        denied = self.select_error(model="model-a")
        self.assertEqual(denied["code"], "MEMBER_BUDGET_EXCEEDED")
        allowed = self.select(model="model-b")
        self.assertEqual(allowed["authorization"]["kind"], "ratio")
        status = self.status()
        self.assertEqual(status["budget"]["kind"], "ratio")
        self.assertEqual(status["budget"]["totalTokens"], 100)
        self.assertEqual(status["budget"]["rules"][0]["limitPercent"], 50)
        self.assertTrue(status["budget"]["rules"][0]["blocked"])

    def test_missing_tokens_are_not_zero_and_fail_closed(self) -> None:
        self.make_share()
        error = self.record("no-token", input_tokens=None, output_tokens=None, expect=2)
        self.assertEqual(error["code"], "TOKENS_REQUIRED")
        self.assertEqual(self.status()["budget"]["used"], 0)
        self.assertEqual(self.usage()["receipts"], [])

    def test_cost_budget_requires_matching_actual_currency(self) -> None:
        self.make_share(members=(("member-a", 0.01, "USD"),))
        first = self.record("usd-1", cost=(0.004, "USD"))
        self.assertEqual(first["budget"]["used"], 0.004)
        over = self.record("usd-2", cost=(0.007, "USD"))
        self.assertTrue(over["overBudget"])
        self.assertEqual(over["budget"]["used"], 0.011)
        # A completed receipt with unknown/mismatched cost is still recorded;
        # the budget becomes unavailable and the next admission fails closed.
        missing = self.record("usd-3", cost=None)
        self.assertTrue(missing["billed"])
        self.assertFalse(missing["budget"]["available"])
        self.assertEqual(self.select_error()["code"], "BUDGET_UNAVAILABLE")
        mismatch = self.record("usd-4", cost=(0.001, "CNY"))
        self.assertTrue(mismatch["billed"])
        self.assertFalse(mismatch["budget"]["available"])
        self.assertEqual(len(self.usage()["receipts"]), 4)


class IsolationAndLifecycleTests(ShareBase):
    def test_two_members_are_isolated_and_cross_account_is_rejected(self) -> None:
        self.make_share(members=(("member-a", 100, "tokens"), ("member-b", 100, "tokens")))
        self.record("a1", member="member-a", input_tokens=70, output_tokens=10)
        self.record("b1", member="member-b", input_tokens=20, output_tokens=10)
        self.assertEqual(self.status("member-a")["budget"]["used"], 80)
        self.assertEqual(self.status("member-b")["budget"]["used"], 30)
        self.assertEqual(self.select("member-b")["authorization"]["used"], 30)
        receipt = {"receiptId": "b-cross", "accountId": "member-a", "model": "model-a",
                   "usage": {"inputTokens": 1, "outputTokens": 1}}
        path = self.root / "cross.json"
        path.write_text(json.dumps(receipt))
        result = self._cli(
            "record", "--config", str(self.config), "--state", str(self.state), "--share", "share-a",
            "--principal", self.principals["member-b"], "--auth-key", str(self.auth_key),
            "--receipt", str(path), "--now", NOW,
        )
        self.assertEqual(self._error(result)["code"], "CROSS_ACCOUNT_DENIED")
        self.assertEqual(self.status("member-b")["budget"]["used"], 30)

    def test_revoke_and_expiry_persist_across_processes(self) -> None:
        self.make_share()
        self.record("r1", input_tokens=10, output_tokens=10)
        revoked = self._ok(self._cli(
            "revoke", "--config", str(self.config), "--share", "share-a", "--member", "member-a",
            "--now", NOW,
        ))
        self.assertEqual(revoked["members"][0]["status"], "revoked")
        error = self.select_error()
        self.assertEqual(error["code"], "MEMBER_REVOKED")
        self.assertEqual(self.status()["reason"], "MEMBER_REVOKED")
        # Explicitly re-grant, then use an already-expired member grant.
        self._ok(self._cli(
            "member-set", "--config", str(self.config), "--share", "share-a", "--member", "member-a",
            "--unit", "tokens", "--limit", "100", "--status", "active",
            "--expires-at", "2026-12-02T00:00:00Z",
        ))
        self.assertEqual(self.select_error()["code"], "MEMBER_EXPIRED")
        self._ok(self._cli("revoke", "--config", str(self.config), "--share", "share-a", "--now", NOW))
        self.assertEqual(self.select_error()["code"], "SHARE_REVOKED")
        # New process status still reflects persisted revocation at share scope.
        share_status = self._ok(self._cli(
            "status", "--config", str(self.config), "--state", str(self.state),
            "--share", "share-a", "--now", NOW,
        ))
        self.assertEqual(share_status["reason"], "SHARE_REVOKED")

    def test_share_expiry_and_budget_window(self) -> None:
        self.make_share()
        self.record("r1", input_tokens=30, output_tokens=10)
        self._ok(self._cli(
            "share-set", "--config", str(self.config), "--share", "share-a", "--owner", "owner-a",
            "--provider", "prov-a", "--label", "Synthetic provider", "--engine", "claude-code",
            "--credential-env", ENV_NAME, "--models", "model-a,model-b",
            "--expires-at", "2026-12-02T00:00:00Z",
        ))
        self.assertEqual(self.select_error()["code"], "SHARE_EXPIRED")
        status = self.status()
        self.assertEqual(status["reason"], "SHARE_EXPIRED")
        self.assertEqual(status["budget"]["used"], 40)


class ConcurrencyTests(ShareBase):
    def test_concurrent_receipts_cannot_overdraw_budget(self) -> None:
        self.make_share()
        environment = dict(os.environ)
        environment.pop("CINDY_MODEL_CONFIG_DIR", None)
        jobs = [subprocess.Popen(
            [sys.executable, str(CLI), "record", "--config", str(self.config), "--state", str(self.state),
             "--share", "share-a", "--principal", self.principals["member-a"],
             "--auth-key", str(self.auth_key), "--receipt-id", f"c-{index}",
             "--model", "model-a", "--input-tokens", "30", "--output-tokens", "10", "--now", NOW],
            cwd=str(ROOT), env=environment, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) for index in range(4)]
        outputs = [job.communicate(timeout=60) for job in jobs]
        self.assertTrue(all(job.returncode == 0 for job in jobs), outputs)
        parsed = [json.loads(out[0]) for out in outputs]
        self.assertEqual(sum(1 for item in parsed if item.get("billed")), 4, parsed)
        self.assertEqual(sum(1 for item in parsed if item.get("overBudget")), 2, parsed)
        self.assertEqual(self.status()["budget"]["used"], 160)
        self.assertEqual(len(self.usage()["receipts"]), 4)
        self.assertEqual(self.select_error()["code"], "MEMBER_BUDGET_EXCEEDED")

    def test_concurrent_duplicate_receipt_charges_once(self) -> None:
        self.make_share()
        environment = dict(os.environ)
        environment.pop("CINDY_MODEL_CONFIG_DIR", None)
        jobs = [subprocess.Popen(
            [sys.executable, str(CLI), "record", "--config", str(self.config), "--state", str(self.state),
             "--share", "share-a", "--principal", self.principals["member-a"],
             "--auth-key", str(self.auth_key), "--receipt-id", "same",
             "--model", "model-a", "--input-tokens", "10", "--output-tokens", "5", "--now", NOW],
            cwd=str(ROOT), env=environment, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) for _ in range(4)]
        outputs = [job.communicate(timeout=60) for job in jobs]
        self.assertTrue(all(job.returncode == 0 for job in jobs), outputs)
        parsed = [json.loads(out[0]) for out in outputs]
        self.assertEqual(sum(1 for item in parsed if not item["duplicate"]), 1)
        self.assertEqual(sum(1 for item in parsed if item["duplicate"]), 3)
        self.assertEqual(self.status()["budget"]["used"], 15)


class RunnerAdapterTests(ShareBase):
    class FakeModelService:
        constructed = 0
        started = 0
        def __init__(self, profile_dir, *, timeout=None, budget=None):
            type(self).constructed += 1
        def resolve(self, profile_id, model=None):
            return {"selection": {"model": model, "providerId": "provider-a"}}
        def start(self, profile_id, prompt, *, state_dir, workspace=None, model=None, timeout=None, budget=None, **kwargs):
            type(self).started += 1
            return {"result": {
                "sessionId": "fake-shared-session", "text": "SHARED_OK", "numTurns": 1,
                "usage": {"inputTokens": 20, "outputTokens": 5,
                          "cacheReadTokens": 0, "cacheCreateTokens": 0},
            }}

    def _run(self, ticket: str, *, fake=None, profile_provider: str = "provider-a"):
        profile = self.root / "profiles"
        profile.mkdir(mode=0o700, exist_ok=True)
        profile_file = profile / "shared-owner.json"
        existing = json.loads(profile_file.read_text()) if profile_file.exists() else {}
        if existing.get("providerId") != profile_provider:
            profile_file.write_text(json.dumps({
                "schemaVersion": 1, "id": "shared-owner", "name": "Synthetic owner profile",
                "engine": "claude-code", "providerId": profile_provider,
                "providerName": "Synthetic", "model": "model-a", "modelMatch": "exact",
                "allowedModels": ["model-a"],
                "env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1:1",
                        "ANTHROPIC_AUTH_TOKEN": "${SYNTHETIC_TEST_TOKEN}"},
            }))
        prompt = self.root / "prompt.txt"
        prompt.write_text("Reply with exactly SHARED_OK")
        service = fake or self.FakeModelService
        with mock.patch.object(psr, "ModelService", service):
            return psr.run_shared_task(
                config_path=self.config, state_path=self.state, auth_key_path=self.auth_key,
                execution_ticket=ticket, profile_dir=profile, profile_id="shared-owner",
                state_dir=self.root / "runner-state", prompt_file=prompt,
                receipt_id="runner-test-1", now=__import__("datetime").datetime(
                    2026, 12, 3, 12, 0, tzinfo=__import__("datetime").timezone.utc),
            )

    def test_fake_owner_local_runner_records_usage_and_hides_key(self) -> None:
        self.make_share()
        ticket = self.select("member-a")["executionTicket"]
        result = self._run(ticket)
        self.assertEqual(result["text"], "SHARED_OK")
        self.assertEqual(result["usage"]["inputTokens"], 20)
        self.assertFalse(result["credential"]["providerKeyExposed"])
        self.assertEqual(result["receipt"]["budget"]["used"], 25)
        self.assertEqual(self.status()["budget"]["used"], 25)
        self.assertNotIn(ENV_NAME, json.dumps(result))

    def test_same_ticket_and_receipt_executes_only_once(self) -> None:
        self.make_share()
        ticket = self.select("member-a")["executionTicket"]
        self.FakeModelService.constructed = 0
        self.FakeModelService.started = 0
        first = self._run(ticket)
        self.assertEqual(first["receipt"]["receiptId"], "runner-test-1")
        with self.assertRaises(ps.ShareError) as caught:
            self._run(ticket)
        self.assertEqual(caught.exception.code, "TICKET_ALREADY_USED")
        self.assertEqual(self.FakeModelService.constructed, 1)
        self.assertEqual(self.FakeModelService.started, 1)
        self.assertEqual(self.status()["budget"]["used"], 25)

    def test_same_receipt_with_new_ticket_is_rejected_before_model(self) -> None:
        self.make_share()
        first_ticket = self.select("member-a")["executionTicket"]
        self._run(first_ticket)
        second_ticket = self.select("member-a")["executionTicket"]
        class Never:
            def __init__(self, *a, **k):
                raise AssertionError("model service must not be constructed for a bound receipt")
        with self.assertRaises(ps.ShareError) as caught:
            self._run(second_ticket, fake=Never)
        self.assertEqual(caught.exception.code, "RECEIPT_ALREADY_BOUND")
        self.assertEqual(self.status()["budget"]["used"], 25)

    def test_concurrent_runner_same_ticket_starts_once(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        self.make_share()
        ticket = self.select("member-a")["executionTicket"]
        self.FakeModelService.constructed = 0
        self.FakeModelService.started = 0
        def invoke(_):
            try:
                return ("ok", self._run(ticket))
            except Exception as exc:
                return ("error", exc)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(invoke, range(2)))
        self.assertEqual(sum(1 for kind, _ in results if kind == "ok"), 1)
        self.assertTrue(any(kind == "error" and getattr(value, "code", "") in {"TICKET_ALREADY_USED", "TASK_ALREADY_BOUND", "RECEIPT_ALREADY_BOUND"} for kind, value in results), results)
        self.assertEqual(self.FakeModelService.constructed, 1)
        self.assertEqual(self.FakeModelService.started, 1)

    def test_wrong_profile_provider_is_rejected(self) -> None:
        self.make_share()
        ticket = self.select("member-a")["executionTicket"]
        class WrongProvider:
            def __init__(self, *a, **k):
                pass
            def resolve(self, profile_id, model=None):
                return {"selection": {"model": model, "providerId": "wrong-provider"}}
            def start(self, *a, **k):
                raise AssertionError("must not start")
        with self.assertRaises(psr.RunnerError) as caught:
            self._run(ticket, fake=WrongProvider, profile_provider="wrong-provider")
        self.assertEqual(caught.exception.code, "PROVIDER_MISMATCH")

    def test_revoked_ticket_never_constructs_runner(self) -> None:
        self.make_share()
        ticket = self.select("member-a")["executionTicket"]
        self._ok(self._cli(
            "revoke", "--config", str(self.config), "--share", "share-a", "--member", "member-a",
            "--now", NOW,
        ))
        class Never:
            def __init__(self, *a, **k):
                raise AssertionError("model service must not be constructed after revocation")
        with self.assertRaises(ps.ShareError) as caught:
            self._run(ticket, fake=Never)
        self.assertEqual(caught.exception.code, "MEMBER_REVOKED")

    def test_exhausted_budget_ticket_never_constructs_runner(self) -> None:
        self.make_share()
        ticket = self.select("member-a")["executionTicket"]
        self.record("fill", input_tokens=100, output_tokens=0)
        class Never:
            def __init__(self, *a, **k):
                raise AssertionError("model service must not be constructed after budget exhaustion")
        with self.assertRaises(ps.ShareError) as caught:
            self._run(ticket, fake=Never)
        self.assertEqual(caught.exception.code, "MEMBER_BUDGET_EXCEEDED")

    def test_profile_model_mismatch_is_rejected_before_execution(self) -> None:
        self.make_share()
        ticket = self.select("member-a")["executionTicket"]
        class Wrong:
            def __init__(self, *a, **k):
                pass
            def resolve(self, profile_id, model=None):
                return {"selection": {"model": "different-model"}}
            def start(self, *a, **k):
                raise AssertionError("must not start")
        with self.assertRaises(psr.RunnerError) as caught:
            self._run(ticket, fake=Wrong)
        self.assertEqual(caught.exception.code, "MODEL_MISMATCH")


class RemoteFrameTests(ShareBase):
    class FakeModelService(RunnerAdapterTests.FakeModelService):
        pass

    def _frame(self, selected: dict, *, task=None, model="model-a"):
        return {"protocol": remote.REMOTE_PROTOCOL, "version": 1, "action": "execute",
                "taskId": task or selected["authorization"]["taskId"],
                "ticket": selected["executionTicket"], "model": model,
                "prompt": "Reply with exactly SHARED_OK", "timeoutMs": 120000}

    def _execute(self, frame, fake=None):
        profile = self.root / "profiles"; profile.mkdir(mode=0o700, exist_ok=True)
        (profile / "shared-owner.json").write_text(json.dumps({
            "schemaVersion": 1, "id": "shared-owner", "name": "Synthetic",
            "engine": "claude-code", "providerId": "provider-a", "providerName": "Synthetic",
            "model": "model-a", "modelMatch": "exact", "allowedModels": ["model-a"],
            "env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1:1", "ANTHROPIC_AUTH_TOKEN": "${SYNTHETIC_TEST_TOKEN}"},
        }))
        with mock.patch.object(psr, "ModelService", fake or self.FakeModelService):
            return remote.execute_frame(
                frame, config_path=self.config, state_path=self.state, auth_key_path=self.auth_key,
                profile_dir=profile, profile_id="shared-owner", state_dir=self.root / "remote-state",
                receipt_id="remote-1", now=__import__("datetime").datetime(2026, 12, 3, 12, 0, tzinfo=__import__("datetime").timezone.utc),
            )

    def test_remote_frame_executes_once_and_hides_credentials(self) -> None:
        self.make_share()
        selected = self.select("member-a")
        frame = self._frame(selected)
        self.FakeModelService.constructed = 0; self.FakeModelService.started = 0
        result = self._execute(frame)
        self.assertTrue(result["ok"])
        self.assertEqual(result["text"], "SHARED_OK")
        self.assertEqual(result["credential"]["providerKeyExposed"], False)
        self.assertEqual(self.status()["budget"]["used"], 25)
        self.assertNotIn("prompt", json.dumps(result).lower())
        self.assertNotIn(ENV_NAME, json.dumps(result))
        with self.assertRaises(remote.RemoteFrameError) as caught:
            self._execute(frame)
        self.assertEqual(caught.exception.code, "TICKET_ALREADY_USED")
        self.assertEqual(self.FakeModelService.started, 1)

    def test_remote_task_or_model_mismatch_is_rejected(self) -> None:
        self.make_share(); selected = self.select("member-a")
        bad_task = self._frame(selected, task="other-task")
        with self.assertRaises(remote.RemoteFrameError) as caught:
            self._execute(bad_task)
        self.assertEqual(caught.exception.code, "REMOTE_FRAME_INVALID")
        bad_model = self._frame(selected, model="other-model")
        with self.assertRaises(remote.RemoteFrameError) as caught2:
            self._execute(bad_model)
        self.assertEqual(caught2.exception.code, "REMOTE_FRAME_INVALID")

    def test_remote_revocation_rejects_before_model(self) -> None:
        self.make_share(); selected = self.select("member-a"); frame = self._frame(selected)
        self._ok(self._cli("revoke", "--config", str(self.config), "--share", "share-a", "--member", "member-a", "--now", NOW))
        class Never:
            def __init__(self, *a, **k): raise AssertionError("no model after revoke")
        with self.assertRaises(ps.ShareError) as caught:
            self._execute(frame, fake=Never)
        self.assertEqual(caught.exception.code, "MEMBER_REVOKED")

    def test_remote_timeout_units_and_finite_limits(self) -> None:
        self.make_share();selected=self.select('member-a');frame=self._frame(selected)
        class TimingService(self.FakeModelService):
            actual=None
            def start(self,*args,**kwargs):
                type(self).actual=kwargs.get('timeout')
                return super().start(*args,**kwargs)
        for key,value in [('timeoutMs',float('inf')),('timeoutMs',float('nan')),('timeoutMs',600001),('maxBudgetUsd',float('inf')),('maxBudgetUsd',float('nan'))]:
            with self.assertRaises(remote.RemoteFrameError):remote.validate_request({**frame,key:value})
        self.assertTrue(self._execute(frame,fake=TimingService)['ok']);self.assertEqual(TimingService.actual,120.0)

    def test_remote_invalid_frame_is_rejected(self) -> None:
        self.make_share(); selected = self.select("member-a")
        frame = self._frame(selected); frame["extra"] = "not allowed"
        with self.assertRaises(remote.RemoteFrameError) as caught:
            validate = remote.validate_request(frame)
        self.assertEqual(caught.exception.code, "REMOTE_FRAME_INVALID")


class ReceiptShapeTests(ShareBase):
    def test_usage_ledger_shape_and_cache_exclusion(self) -> None:
        self.make_share()
        receipt = {
            "receiptId": "native-1", "accountId": "member-a", "engine": "claude-code",
            "providerId": "prov-a", "model": "model-a",
            "usage": {"inputTokens": 30, "outputTokens": 10,
                      "cacheReadTokens": 500, "cacheCreateTokens": 200},
            "total_cost_usd": 0.001,
        }
        path = self.root / "native.json"
        path.write_text(json.dumps(receipt))
        result = self._ok(self._cli(
            "record", "--config", str(self.config), "--state", str(self.state), "--share", "share-a",
            "--principal", self.principals["member-a"], "--auth-key", str(self.auth_key),
            "--receipt", str(path), "--now", NOW,
        ))
        self.assertTrue(result["billed"])
        self.assertEqual(result["budget"]["used"], 40)
        self.assertEqual(self.status()["budget"]["used"], 40)
        self.assertEqual(self.usage()["receipts"][0]["receiptId"], "native-1")

    def test_example_config_is_credential_name_only(self) -> None:
        example = ROOT / "selfhost" / "models" / "provider-sharing.example.json"
        document = ps._validate_config(json.loads(example.read_text()))
        self.assertIn("provider-a", document["providers"])
        self.assertEqual(document["providers"]["provider-a"]["credentialEnv"], "SYNTHETIC_PROVIDER_KEY")
        self.assertNotIn("apiKey", example.read_text())
        self.assertNotIn("baseUrl", example.read_text())

    def test_budget_aliases_are_normalized(self) -> None:
        document = ps._validate_config({
            "schemaVersion": 1,
            "providers": {"p": {"label": "P", "credentialEnv": ENV_NAME}},
            "shares": [{
                "shareId": "s", "ownerAccountId": "o", "providerId": "p",
                "models": ["m"], "members": [{
                    "memberId": "a", "budget": {"limitTokens": 10, "windowDays": 7},
                }],
            }],
        })
        self.assertEqual(document["shares"][0]["members"][0]["budget"],
                         {"kind": "absolute", "unit": "tokens", "limit": 10, "windowDays": 7})

    def test_invalid_config_and_unknown_provider_are_rejected(self) -> None:
        self.make_share()
        bad = json.loads(self.config.read_text())
        bad["providers"]["prov-a"]["apiKey"] = SECRET
        bad_path = self.root / "bad.json"
        bad_path.write_text(json.dumps(bad))
        result = self._cli(
            "select", "--config", str(bad_path), "--state", str(self.state), "--share", "share-a",
            "--principal", self.principals["member-a"], "--auth-key", str(self.auth_key), "--model", "model-a",
        )
        self.assertEqual(self._error(result)["code"], "SHARE_CONFIG_INVALID")
        self.assertNotIn(SECRET, result.stderr)
        self.assertNotIn(ENV_NAME, result.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
