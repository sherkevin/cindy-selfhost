#!/usr/bin/env python3
"""Deterministic M02 explicit model-group tests.

Sources are synthetic loopback ``GET /v1/models`` servers.  Quota and
credential-presence inputs are synthetic files.  No model inference, real
credential, third-party endpoint, LAN scan or default provider fallback occurs.

Run from the repository root:

    python selfhost/tests/model_preview_model_groups.py -v
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from selfhost.models import model_groups as mg  # noqa: E402

CLI = ROOT / "selfhost" / "models" / "model_groups_cli.py"
SECRET = "sk-SYNTHETIC-GROUP-CREDENTIAL"
NOW = datetime(2026, 12, 2, 0, 0, 0, tzinfo=timezone.utc)


def _tempdir() -> str:
    parent = os.environ.get("CINDY_MODEL_PREVIEW_TMP")
    if parent:
        Path(parent).mkdir(parents=True, exist_ok=True)
        return tempfile.mkdtemp(prefix="model-groups-", dir=parent)
    return tempfile.mkdtemp(prefix="model-groups-")


class GroupHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args) -> None:
        return

    def do_GET(self) -> None:  # noqa: N802
        self.server.requests.append({"method": "GET", "path": self.path})
        if self.path != "/v1/models":
            self.send_error(404)
            return
        payload = json.dumps(
            {"data": [{"id": model_id} for model_id in self.server.models]}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self) -> None:  # noqa: N802
        self.server.requests.append({"method": "POST", "path": self.path})
        self.send_error(500, "model inference is not part of M02 tests")


class LoopbackModels:
    def __init__(self, models: list[str]) -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), GroupHandler)
        self.server.daemon_threads = True
        self.server.models = models
        self.server.requests = []
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"

    def __enter__(self) -> "LoopbackModels":
        self.thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self.server.shutdown()
        self.server.server_close()

    @property
    def requests(self) -> list[dict]:
        return self.server.requests


class GroupBase(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory(prefix="group-test-", dir=_tempdir())
        self.root = Path(self._dir.name)
        self.local_config = self.root / "local.json"
        self.group_config = self.root / "groups.json"
        self.state = self.root / "state.json"
        self.credentials = self.root / "credentials.json"
        self.quota = self.root / "quota.json"

    def tearDown(self) -> None:
        self._dir.cleanup()

    def write_inputs(
        self,
        server_a: LoopbackModels,
        server_b: LoopbackModels,
        *,
        auto_switch: bool = True,
        sources: list[dict] | None = None,
        effort: str = "high",
        present: list[str] | None = None,
    ) -> None:
        local = {
            "schemaVersion": 1,
            "endpoints": [
                {"id": "local-a", "name": "Synthetic A", "baseUrl": server_a.base_url, "timeoutMs": 500},
                {"id": "local-b", "name": "Synthetic B", "baseUrl": server_b.base_url, "timeoutMs": 500},
            ],
        }
        self.local_config.write_text(json.dumps(local))
        if sources is None:
            sources = [
                {
                    "id": "src-a",
                    "localEndpointId": "local-a",
                    "model": "model-a",
                    "effort": "high",
                    "efforts": ["low", "high"],
                    "credentialEnv": "SYNTH_A",
                },
                {
                    "id": "src-b",
                    "localEndpointId": "local-b",
                    "model": "model-b",
                    "effort": "high",
                    "efforts": ["low", "high", "max"],
                    "credentialEnv": "SYNTH_B",
                },
            ]
        group = {
            "schemaVersion": 1,
            "localConfig": str(self.local_config),
            "groups": [
                {
                    "id": "group-one",
                    "name": "Two synthetic sources",
                    "strategy": "order",
                    "autoSwitch": auto_switch,
                    "effort": effort,
                    "sources": sources,
                }
            ],
        }
        self.group_config.write_text(json.dumps(group))
        self.credentials.write_text(
            json.dumps({"schemaVersion": 1, "present": present if present is not None else ["SYNTH_A", "SYNTH_B"]})
        )

    def service(self) -> mg.ModelGroupService:
        return mg.ModelGroupService.from_paths(self.group_config, credentials=mg.load_credentials(self.credentials))

    def write_quota(self, sources: dict) -> dict:
        document = {"schemaVersion": 1, "sources": sources}
        self.quota.write_text(json.dumps(document))
        return mg.load_quota(self.quota)

    def resolve(self, service: mg.ModelGroupService, event_id: str, **kwargs):
        return service.resolve(
            state_path=self.state,
            group_id="group-one",
            session_id="session-1",
            event_id=event_id,
            now=NOW,
            **kwargs,
        )


class CliBase(GroupBase):
    """Helpers for subprocess-level product CLI tests."""

    def _cli(self, *args: str) -> subprocess.CompletedProcess:
        environment = dict(os.environ)
        environment.pop("CINDY_MODEL_CONFIG_DIR", None)
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            cwd=str(ROOT), env=environment, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=60,
        )

    def _ok(self, result: subprocess.CompletedProcess) -> dict:
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def _error(self, result: subprocess.CompletedProcess) -> dict:
        self.assertEqual(result.returncode, 2, result.stderr)
        return json.loads(result.stderr)["error"]


class ResolutionTests(GroupBase):
    def test_first_allowed_source_and_decision_record(self) -> None:
        with LoopbackModels(["model-a", "extra-not-in-group"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b)
            result = self.resolve(self.service(), "event-1")
            self.assertEqual(result["outcome"], "routed")
            self.assertEqual(result["reason"], "first_usable")
            self.assertEqual(result["selection"]["sourceId"], "src-a")
            self.assertEqual(result["selection"]["model"], "model-a")
            self.assertEqual(result["selection"]["effort"], "high")
            self.assertTrue(result["recorded"])
            self.assertEqual(result["trace"][0]["state"], "picked")
            self.assertEqual(result["trace"][1]["state"], "standby")
            self.assertFalse(any(request["method"] == "POST" for request in server_a.requests + server_b.requests))
            state = json.loads(self.state.read_text())
            self.assertEqual(os.stat(self.state).st_mode & 0o777, 0o600)
            decisions = state["sessions"]["session-1"]["decisions"]
            self.assertEqual(len(decisions), 1)
            self.assertEqual(decisions[0]["sourceId"], "src-a")
            self.assertEqual(decisions[0]["model"], "model-a")
            self.assertEqual(decisions[0]["reason"], "first_usable")
            self.assertNotIn(SECRET, self.state.read_text())
            self.assertNotIn("127.0.0.1", self.state.read_text())

    def test_current_source_is_kept_and_duplicate_event_is_idempotent(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b)
            service = self.service()
            first = self.resolve(service, "event-1")
            second = self.resolve(service, "event-2")
            self.assertEqual(second["outcome"], "routed")
            self.assertEqual(second["reason"], "current_source_usable")
            self.assertEqual(second["selection"]["sourceId"], "src-a")
            duplicate = self.resolve(service, "event-1")
            self.assertTrue(duplicate["idempotent"])
            self.assertFalse(duplicate["recorded"])
            self.assertEqual(duplicate["selection"], first["selection"])
            decisions = json.loads(self.state.read_text())["sessions"]["session-1"]["decisions"]
            self.assertEqual(len(decisions), 2)

    def test_duplicate_event_with_different_request_is_rejected(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b)
            service = self.service()
            self.resolve(service, "event-1")
            with self.assertRaises(mg.GroupError) as caught:
                service.resolve(
                    state_path=self.state, group_id="group-one", session_id="session-1",
                    event_id="event-1", requested_model="model-b", now=NOW,
                )
            self.assertEqual(caught.exception.code, "EVENT_CONFLICT")
            decisions = json.loads(self.state.read_text())["sessions"]["session-1"]["decisions"]
            self.assertEqual(len(decisions), 1)

    def test_explicit_allowed_model_and_effort_selection(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b)
            service = self.service()
            self.resolve(service, "event-1")
            selected = self.resolve(service, "event-2", requested_model="model-b", requested_effort="max")
            self.assertEqual(selected["outcome"], "routed")
            self.assertEqual(selected["reason"], "user_selected_model")
            self.assertEqual(selected["selection"]["sourceId"], "src-b")
            self.assertEqual(selected["selection"]["model"], "model-b")
            self.assertEqual(selected["selection"]["effort"], "max")

    def test_wrong_model_is_rejected_without_state_change(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b)
            service = self.service()
            # The endpoint advertises an extra model, but group membership is explicit.
            server_a.server.models.append("extra-discovered-model")
            for requested in ("outside-model", "extra-discovered-model"):
                with self.subTest(requested=requested):
                    with self.assertRaises(mg.GroupError) as caught:
                        service.resolve(
                            state_path=self.state, group_id="group-one", session_id="session-1",
                            event_id="event-1", requested_model=requested, now=NOW,
                        )
                    self.assertEqual(caught.exception.code, "MODEL_NOT_ALLOWED")
            self.assertFalse(self.state.exists())

    def test_unknown_source_fields_are_rejected_without_echoing_values(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b)
            document = json.loads(self.group_config.read_text())
            document["groups"][0]["sources"][0]["apiKey"] = SECRET
            self.group_config.write_text(json.dumps(document))
            with self.assertRaises(mg.GroupError) as caught:
                self.service()
            self.assertEqual(caught.exception.code, "GROUP_CONFIG_INVALID")
            self.assertNotIn(SECRET, str(caught.exception))
            self.assertNotIn(SECRET, json.dumps(caught.exception.as_dict()))

    def test_missing_config_and_local_config_are_rejected(self) -> None:
        with self.assertRaises(mg.GroupError) as caught:
            mg.load_group_config(self.root / "missing-groups.json")
        self.assertEqual(caught.exception.code, "GROUP_CONFIG_INVALID")
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b)
            document = json.loads(self.group_config.read_text())
            document["localConfig"] = str(self.root / "missing-local.json")
            self.group_config.write_text(json.dumps(document))
            with self.assertRaises(mg.GroupError) as caught:
                self.service()
            self.assertEqual(caught.exception.code, "GROUP_CONFIG_INVALID")

    def test_unsupported_strategy_is_rejected(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b)
            document = json.loads(self.group_config.read_text())
            document["groups"][0]["strategy"] = "expiring"
            self.group_config.write_text(json.dumps(document))
            with self.assertRaises(mg.GroupError) as caught:
                self.service()
            self.assertEqual(caught.exception.code, "UNSUPPORTED_STRATEGY")


class QuotaTests(GroupBase):
    def test_quota_switch_when_auto_switch_is_enabled(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b, auto_switch=True)
            service = self.service()
            self.resolve(service, "event-1")
            quota = self.write_quota({"src-a": {"state": "exhausted"}})
            result = self.resolve(service, "event-2", quota=quota)
            self.assertEqual(result["outcome"], "routed")
            self.assertEqual(result["reason"], "auto_switch_limited")
            self.assertEqual(result["selection"]["sourceId"], "src-b")
            self.assertEqual(result["fromSourceId"], "src-a")
            self.assertEqual(result["trace"][0]["why"], "limited")
            self.assertEqual(result["trace"][1]["state"], "picked")
            decision = json.loads(self.state.read_text())["sessions"]["session-1"]["decisions"][0]
            self.assertEqual(decision["sourceId"], "src-b")
            self.assertEqual(decision["model"], "model-b")
            self.assertEqual(decision["reason"], "auto_switch_limited")
            self.assertEqual(decision["fromSourceId"], "src-a")

    def test_quota_offer_when_auto_switch_is_disabled_and_apply(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b, auto_switch=False)
            service = self.service()
            self.resolve(service, "event-1")
            quota = self.write_quota({"src-a": {"state": "exhausted"}})
            offer_result = self.resolve(service, "event-2", quota=quota)
            self.assertEqual(offer_result["outcome"], "offer")
            self.assertEqual(offer_result["reason"], "switch_offer_limited")
            self.assertEqual(offer_result["offer"]["sourceId"], "src-b")
            self.assertEqual(offer_result["offer"]["fromSourceId"], "src-a")
            replay_offer = self.resolve(service, "event-2", quota=quota)
            self.assertTrue(replay_offer["idempotent"])
            self.assertEqual(replay_offer["offer"], offer_result["offer"])
            state = json.loads(self.state.read_text())
            self.assertEqual(state["sessions"]["session-1"]["binding"]["sourceId"], "src-a")
            self.assertEqual(len(state["sessions"]["session-1"]["decisions"]), 2)
            offer_decision = state["sessions"]["session-1"]["decisions"][0]
            self.assertEqual(offer_decision["outcome"], "offer")
            self.assertEqual(offer_decision["reason"], "switch_offer_limited")
            self.assertEqual(offer_decision["fromSourceId"], "src-a")
            self.assertEqual(offer_decision["offerSourceId"], "src-b")
            self.assertEqual(offer_decision["offerModel"], "model-b")
            applied = service.apply_offer(
                state_path=self.state, group_id="group-one", session_id="session-1",
                offer_id=offer_result["offer"]["offerId"], event_id="event-3",
                quota=quota, now=NOW,
            )
            self.assertEqual(applied["outcome"], "routed")
            self.assertEqual(applied["reason"], "user_applied_offer")
            self.assertEqual(applied["selection"]["sourceId"], "src-b")
            again = service.apply_offer(
                state_path=self.state, group_id="group-one", session_id="session-1",
                offer_id=offer_result["offer"]["offerId"], event_id="event-3",
                quota=quota, now=NOW,
            )
            self.assertTrue(again["idempotent"])
            with self.assertRaises(mg.GroupError) as conflict:
                service.apply_offer(
                    state_path=self.state, group_id="group-one", session_id="session-1",
                    offer_id="a" * 20, event_id="event-3", quota=quota, now=NOW,
                )
            self.assertEqual(conflict.exception.code, "EVENT_CONFLICT")
            with self.assertRaises(mg.GroupError) as caught:
                service.apply_offer(
                    state_path=self.state, group_id="group-one", session_id="session-1",
                    offer_id=offer_result["offer"]["offerId"], event_id="event-4",
                    quota=quota, now=NOW,
                )
            self.assertEqual(caught.exception.code, "OFFER_STALE")

    def test_all_sources_exhausted_never_falls_back(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b, auto_switch=True)
            quota = self.write_quota(
                {"src-a": {"state": "exhausted"}, "src-b": {"state": "exhausted"}}
            )
            result = self.resolve(self.service(), "event-1", quota=quota)
            self.assertEqual(result["outcome"], "unavailable")
            self.assertEqual(result["reason"], "no_usable_source")
            self.assertIsNone(result["selection"])
            self.assertIsNone(result["offer"])
            self.assertEqual([entry["why"] for entry in result["trace"]], ["limited", "limited"])
            binding = json.loads(self.state.read_text())["sessions"]["session-1"].get("binding")
            self.assertIsNone(binding)

    def test_unknown_quota_is_not_treated_as_exhausted(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b, auto_switch=True)
            quota = self.write_quota({"src-a": {"state": "unknown"}})
            result = self.resolve(self.service(), "event-1", quota=quota)
            self.assertEqual(result["selection"]["sourceId"], "src-a")
            self.assertEqual(result["selection"]["quota"]["state"], "unknown")

    def test_expired_quota_reset_is_usable(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b, auto_switch=True)
            quota = self.write_quota(
                {"src-a": {"state": "exhausted", "resetAtMs": int(NOW.timestamp() * 1000) - 1000}}
            )
            result = self.resolve(self.service(), "event-1", quota=quota)
            self.assertEqual(result["outcome"], "routed")
            self.assertEqual(result["selection"]["sourceId"], "src-a")
            self.assertEqual(result["selection"]["quota"]["state"], "exhausted")


class CredentialAndAvailabilityTests(GroupBase):
    def test_missing_credential_skips_source_and_all_missing_rejects(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b, auto_switch=True, present=["SYNTH_B"])
            result = self.resolve(self.service(), "event-1")
            self.assertEqual(result["outcome"], "routed")
            self.assertEqual(result["selection"]["sourceId"], "src-b")
            self.assertEqual(result["trace"][0]["reason"], "credential_missing")
            self.assertNotIn(SECRET, json.dumps(result))
        self.state.unlink(missing_ok=True)
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b, auto_switch=True, present=[])
            result = self.resolve(self.service(), "event-1")
            self.assertEqual(result["outcome"], "unavailable")
            self.assertEqual(result["reason"], "no_usable_source")
            self.assertEqual([entry["reason"] for entry in result["trace"]], ["credential_missing", "credential_missing"])

    def test_missing_discovered_model_and_off_source_are_skipped(self) -> None:
        with LoopbackModels(["something-else"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b, auto_switch=True)
            result = self.resolve(self.service(), "event-1")
            self.assertEqual(result["selection"]["sourceId"], "src-b")
            self.assertEqual(result["trace"][0]["reason"], "model_unavailable")
        self.state.unlink(missing_ok=True)
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            sources = [
                {
                    "id": "src-a", "localEndpointId": "local-a", "model": "model-a",
                    "efforts": ["high"], "credentialEnv": "SYNTH_A", "off": True,
                },
                {
                    "id": "src-b", "localEndpointId": "local-b", "model": "model-b",
                    "efforts": ["high"], "credentialEnv": "SYNTH_B",
                },
            ]
            self.write_inputs(server_a, server_b, sources=sources)
            result = self.resolve(self.service(), "event-1")
            self.assertEqual(result["selection"]["sourceId"], "src-b")
            self.assertEqual(result["trace"][0]["why"], "off")

    def test_unsupported_effort_skips_source(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b, effort="low")
            result = self.resolve(self.service(), "event-1", requested_effort="max")
            self.assertEqual(result["selection"]["sourceId"], "src-b")
            self.assertEqual(result["selection"]["effort"], "max")
            self.assertEqual(result["trace"][0]["reason"], "effort_unsupported")


class RestartAndStateTests(GroupBase):
    def test_restart_restores_binding_and_duplicate_event(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b)
            first_service = self.service()
            first = self.resolve(first_service, "event-1")
            restart_service = self.service()
            second = self.resolve(restart_service, "event-2")
            self.assertEqual(second["reason"], "current_source_usable")
            self.assertEqual(second["selection"]["sourceId"], first["selection"]["sourceId"])
            replay = self.resolve(restart_service, "event-1")
            self.assertTrue(replay["idempotent"])
            self.assertFalse(replay["recorded"])
            decisions = restart_service.decisions(self.state, "session-1")["decisions"]
            self.assertEqual(len(decisions), 2)

    def test_dry_run_does_not_touch_state(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b)
            result = self.resolve(self.service(), None, dry_run=True)
            self.assertEqual(result["outcome"], "routed")
            self.assertFalse(result["recorded"])
            self.assertFalse(self.state.exists())

    def test_state_rejects_secrets_and_private_urls(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b)
            self.resolve(self.service(), "event-1")
            rendered = self.state.read_text()
            self.assertNotIn(SECRET, rendered)
            self.assertNotIn("127.0.0.1", rendered)
            self.assertNotIn("SYNTH_A", rendered)
            self.assertNotIn("SYNTH_B", rendered)

    def test_corrupt_state_is_explicit(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b)
            self.state.write_text("{not json")
            with self.assertRaises(mg.GroupError) as caught:
                self.resolve(self.service(), "event-1")
            self.assertEqual(caught.exception.code, "GROUP_STATE_INVALID")


class OperatorCliScenarioTests(GroupBase):
    """End-to-end operator flow using only the published CLI."""

    def _cli(self, *args: str) -> subprocess.CompletedProcess:
        environment = dict(os.environ)
        environment.pop("CINDY_MODEL_CONFIG_DIR", None)
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            cwd=str(ROOT), env=environment, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=60,
        )

    def _ok(self, result: subprocess.CompletedProcess) -> dict:
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_two_groups_build_change_switch_restart_and_idempotency(self) -> None:
        with LoopbackModels(["a-1", "a-2"]) as server_a, LoopbackModels(["b-1", "b-2"]) as server_b:
            local = self.root / "local.json"
            local.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "endpoints": [
                            {"id": "local-a", "name": "A", "baseUrl": server_a.base_url, "timeoutMs": 500},
                            {"id": "local-b", "name": "B", "baseUrl": server_b.base_url, "timeoutMs": 500},
                        ],
                    }
                )
            )
            config = self.root / "groups.json"
            state = self.root / "state.json"
            credentials = self.root / "credentials.json"
            quota = self.root / "quota.json"

            self._ok(self._cli("init", "--config", str(config), "--local-config", str(local)))
            self.assertEqual(os.stat(config).st_mode & 0o777, 0o600)
            self._ok(self._cli("group-set", "--config", str(config), "--id", "group-a",
                               "--name", "Group A", "--effort", "high", "--auto-switch"))
            self._ok(self._cli("group-set", "--config", str(config), "--id", "group-b",
                               "--name", "Group B", "--effort", "low", "--no-auto-switch"))
            for group, source, endpoint, model, env, effort in (
                ("group-a", "source-a1", "local-a", "a-1", "A_ONE", "high"),
                ("group-a", "source-a2", "local-b", "b-1", "A_TWO", "high"),
                ("group-b", "source-b1", "local-a", "a-2", "B_ONE", "low"),
                ("group-b", "source-b2", "local-b", "b-2", "B_TWO", "low"),
            ):
                self._ok(
                    self._cli(
                        "source-set", "--config", str(config), "--group", group, "--id", source,
                        "--local-endpoint", endpoint, "--model", model,
                        "--effort", effort, "--efforts", "low,high",
                        "--credential-env", env,
                    )
                )
            self._ok(self._cli("credentials-set", "--credentials", str(credentials),
                               "--present", "A_ONE,A_TWO,B_ONE,B_TWO"))
            validated = self._ok(self._cli("validate", "--config", str(config)))
            self.assertEqual(len(validated["groups"]), 2)
            self.assertEqual([group["id"] for group in validated["groups"]], ["group-a", "group-b"])

            common_a = [
                "--config", str(config), "--state", str(state), "--group", "group-a",
                "--session", "task-a", "--credentials", str(credentials),
            ]
            first = self._ok(self._cli("resolve", *common_a, "--event-id", "a-1"))
            self.assertEqual(first["selection"]["sourceId"], "source-a1")
            self.assertEqual(first["selection"]["effort"], "high")

            self._ok(self._cli("quota-set", "--quota", str(quota), "--source", "source-a1",
                               "--state", "exhausted"))
            switched = self._ok(self._cli("resolve", *common_a, "--event-id", "a-2",
                                          "--quota", str(quota)))
            self.assertEqual(switched["reason"], "auto_switch_limited")
            self.assertEqual(switched["selection"]["sourceId"], "source-a2")

            # A fresh CLI process is a restart: current source is retained, and
            # replaying the switch event settles no second decision.
            restarted = self._ok(self._cli("resolve", *common_a, "--event-id", "a-3",
                                           "--quota", str(quota)))
            self.assertEqual(restarted["reason"], "current_source_usable")
            self.assertEqual(restarted["selection"]["sourceId"], "source-a2")
            replay = self._ok(self._cli("resolve", *common_a, "--event-id", "a-2",
                                        "--quota", str(quota)))
            self.assertTrue(replay["idempotent"])
            self.assertFalse(replay["recorded"])

            # Change handling: reset A1, disable current A2, group A may switch back.
            self._ok(self._cli("quota-set", "--quota", str(quota), "--source", "source-a1",
                               "--state", "available"))
            self._ok(self._cli("source-set", "--config", str(config), "--group", "group-a",
                               "--id", "source-a2", "--off"))
            changed = self._ok(self._cli("resolve", *common_a, "--event-id", "a-4",
                                         "--quota", str(quota)))
            self.assertEqual(changed["selection"]["sourceId"], "source-a1")
            self.assertEqual(changed["reason"], "auto_switch_unavailable")
            decisions_a = self._ok(self._cli(
                "decisions", "--config", str(config), "--state", str(state), "--session", "task-a"
            ))["decisions"]
            self.assertEqual(len(decisions_a), 4)
            self.assertEqual(decisions_a[0]["sourceId"], "source-a1")
            self.assertEqual(decisions_a[1]["sourceId"], "source-a2")

            common_b = [
                "--config", str(config), "--state", str(state), "--group", "group-b",
                "--session", "task-b", "--credentials", str(credentials),
            ]
            first_b = self._ok(self._cli("resolve", *common_b, "--event-id", "b-1"))
            self.assertEqual(first_b["selection"]["sourceId"], "source-b1")
            self._ok(self._cli("quota-set", "--quota", str(quota), "--source", "source-b1",
                               "--state", "exhausted"))
            offered = self._ok(self._cli("resolve", *common_b, "--event-id", "b-2",
                                         "--quota", str(quota)))
            self.assertEqual(offered["outcome"], "offer")
            self.assertEqual(offered["offer"]["sourceId"], "source-b2")
            applied = self._ok(self._cli(
                "apply-offer", *common_b, "--offer-id", offered["offer"]["offerId"],
                "--event-id", "b-3", "--quota", str(quota),
            ))
            self.assertEqual(applied["reason"], "user_applied_offer")
            self.assertEqual(applied["selection"]["sourceId"], "source-b2")
            replayed_apply = self._ok(self._cli(
                "apply-offer", *common_b, "--offer-id", offered["offer"]["offerId"],
                "--event-id", "b-3", "--quota", str(quota),
            ))
            self.assertTrue(replayed_apply["idempotent"])

            # All group B sources exhausted: unavailable, no default fallback.
            self._ok(self._cli("quota-set", "--quota", str(quota), "--source", "source-b2",
                               "--state", "exhausted"))
            exhausted = self._ok(self._cli("resolve", *common_b, "--event-id", "b-4",
                                           "--quota", str(quota)))
            self.assertEqual(exhausted["outcome"], "unavailable")
            self.assertIsNone(exhausted["selection"])
            self.assertEqual([item["reason"] for item in exhausted["trace"]],
                             ["quota_exhausted", "quota_exhausted"])
            decisions_b = self._ok(self._cli(
                "decisions", "--config", str(config), "--state", str(state), "--session", "task-b"
            ))["decisions"]
            self.assertEqual(len(decisions_b), 4)

            rendered_state = state.read_text()
            self.assertNotIn(SECRET, rendered_state)
            self.assertNotIn("127.0.0.1", rendered_state)
            self.assertNotIn("A_ONE", rendered_state)
            self.assertEqual(os.stat(state).st_mode & 0o777, 0o600)
            self.assertFalse(any(request["method"] == "POST" for request in server_a.requests + server_b.requests))


    def test_operator_edit_errors_are_structured(self) -> None:
        local = self.root / "local-offline.json"
        local.write_text(
            json.dumps(
                {
                    "schemaVersion": 1,
                    "endpoints": [
                        {"id": "local-a", "baseUrl": "http://127.0.0.1:1", "timeoutMs": 100}
                    ],
                }
            )
        )
        config = self.root / "groups-offline.json"
        self._ok(self._cli("init", "--config", str(config), "--local-config", str(local)))
        duplicate = self._cli("init", "--config", str(config), "--local-config", str(local))
        self.assertEqual(duplicate.returncode, 2)
        self.assertEqual(json.loads(duplicate.stderr)["error"]["code"], "GROUP_CONFIG_EXISTS")
        missing_group = self._cli(
            "source-set", "--config", str(config), "--group", "missing", "--id", "source-a",
            "--local-endpoint", "local-a", "--model", "m1",
        )
        self.assertEqual(missing_group.returncode, 2)
        self.assertEqual(json.loads(missing_group.stderr)["error"]["code"], "GROUP_NOT_FOUND")
        self._ok(self._cli("group-set", "--config", str(config), "--id", "group-c"))
        incomplete = self._cli(
            "source-set", "--config", str(config), "--group", "group-c", "--id", "source-a",
            "--local-endpoint", "local-a",
        )
        self.assertEqual(incomplete.returncode, 2)
        self.assertEqual(json.loads(incomplete.stderr)["error"]["code"], "GROUP_CONFIG_INVALID")
        missing_source = self._cli(
            "source-remove", "--config", str(config), "--group", "group-c", "--id", "source-x"
        )
        self.assertEqual(missing_source.returncode, 2)
        self.assertEqual(json.loads(missing_source.stderr)["error"]["code"], "GROUP_SOURCE_NOT_FOUND")
        bad_credentials = self._cli(
            "credentials-set", "--credentials", str(self.credentials), "--present", "bad-name"
        )
        self.assertEqual(bad_credentials.returncode, 2)
        self.assertEqual(json.loads(bad_credentials.stderr)["error"]["code"], "GROUP_CREDENTIALS_INVALID")


class LegacyBindingTests(GroupBase):
    def setUp(self) -> None:
        super().setUp()
        # Emitted by 36ad6cd9 resolve(), including its event and decision records.
        fixture = Path(__file__).with_name("fixtures") / "m02-binding-36ad6cd9.json"
        self.original = fixture.read_bytes()
        self.state.write_bytes(self.original)
        self.legacy = json.loads(self.original)["sessions"]["session-1"]

    def test_same_model_on_changed_engine_or_endpoint_needs_consent(self) -> None:
        with LoopbackModels(["model-a"]) as first, LoopbackModels(["model-a", "model-b"]) as second:
            for change in ("engine", "endpoint_id", "endpoint_url"):
                with self.subTest(change=change):
                    self.write_inputs(first, second, auto_switch=False)
                    groups = json.loads(self.group_config.read_text())
                    source = groups["groups"][0]["sources"][0]
                    source["providerId"] = "local-a"  # Keep the historical provider in every case.
                    if change == "engine":
                        source["engine"] = "pi"
                    elif change == "endpoint_id":
                        source["localEndpointId"] = "local-b"
                    else:
                        local = json.loads(self.local_config.read_text())
                        local["endpoints"][0]["baseUrl"] = second.base_url
                        self.local_config.write_text(json.dumps(local))
                    self.group_config.write_text(json.dumps(groups))
                    self.state.write_bytes(self.original)
                    prefix = mg.migrate_event_history(self.state)["newEventPrefix"]
                    result = self.resolve(self.service(), prefix + "next", requested_model="model-a")
                    self.assertEqual(result["outcome"], "offer")
                    self.assertIsNone(result["selection"])
                    self.assertEqual(result["offer"]["sourceId"], "src-a")
                    self.assertEqual(result["offer"]["reason"], "binding_source_unverified")
                    session = json.loads(self.state.read_bytes())["sessions"]["session-1"]
                    self.assertEqual(session["binding"], self.legacy["binding"])
                    self.assertEqual(session["events"]["legacy-start"], self.legacy["events"]["legacy-start"])
                    self.assertEqual(session["decisions"][1:], self.legacy["decisions"])

    def test_replay_dry_run_and_confirmation_across_restarts(self) -> None:
        with LoopbackModels(["model-a"]) as first, LoopbackModels(["model-b"]) as second:
            self.write_inputs(first, second, auto_switch=False)
            replay = self.resolve(self.service(), "legacy-start")
            self.assertTrue(replay["idempotent"])
            self.assertEqual(replay["selection"], self.legacy["events"]["legacy-start"]["result"]["selection"])
            with self.assertRaises(mg.GroupError) as conflict:
                self.resolve(self.service(), "legacy-start", requested_model="model-b")
            self.assertEqual(conflict.exception.code, "EVENT_CONFLICT")
            dry = self.resolve(self.service(), "next", dry_run=True)
            self.assertEqual(dry["outcome"], "offer")
            self.assertEqual(self.state.read_bytes(), self.original)
            prefix = mg.migrate_event_history(self.state)["newEventPrefix"]
            proposed = self.resolve(self.service(), prefix + "next")["offer"]
            args = dict(state_path=self.state, group_id="group-one", session_id="session-1",
                        offer_id=proposed["offerId"], event_id=prefix + "confirm", now=NOW)
            confirmed = self.service().apply_offer(**args)
            self.assertEqual(confirmed["reason"], "user_applied_offer")
            session = json.loads(self.state.read_bytes())["sessions"]["session-1"]
            for key in ("sourceId", "engine", "providerId", "localEndpointId", "model", "effort", "sourceFingerprint"):
                self.assertEqual(session["binding"][key], proposed[key])
            stable_state = self.state.read_bytes()
            self.assertTrue(self.service().apply_offer(**args)["idempotent"])
            self.assertTrue(self.resolve(self.service(), "legacy-start")["idempotent"])
            self.assertEqual(self.state.read_bytes(), stable_state)
            self.assertEqual(self.resolve(self.service(), prefix + "after-restart")["reason"], "current_source_usable")

    def test_authorized_selection_and_no_usable_sources(self) -> None:
        with LoopbackModels(["model-a"]) as first, LoopbackModels(["model-b"]) as second:
            for auto, model, present, expected in (
                (True, None, ["SYNTH_B"], "auto_switch_unavailable"),
                (False, "model-b", ["SYNTH_B"], "user_selected_model"),
                (True, None, [], "no_usable_source"),
                (False, None, [], "no_usable_source"),
            ):
                with self.subTest(auto=auto, model=model, present=present):
                    self.state.write_bytes(self.original)
                    self.write_inputs(first, second, auto_switch=auto, present=present)
                    prefix = mg.migrate_event_history(self.state)["newEventPrefix"]
                    result = self.resolve(self.service(), prefix + "next", requested_model=model)
                    self.assertEqual(result["reason"], expected)
                    session = json.loads(self.state.read_bytes())["sessions"]["session-1"]
                    if result["outcome"] == "unavailable":
                        self.assertEqual(session["binding"], self.legacy["binding"])
                    else:
                        self.assertEqual(session["binding"]["sourceId"], "src-b")
                        self.assertEqual(session["binding"]["sourceFingerprint"], result["selection"]["sourceFingerprint"])


class RegressionTests(GroupBase):
    def _rewrite_group(self, mutator) -> None:
        document = json.loads(self.group_config.read_text())
        mutator(document)
        self.group_config.write_text(json.dumps(document))

    def test_removed_binding_never_auto_switches_when_auto_switch_off(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b, auto_switch=False)
            service = self.service()
            first = self.resolve(service, "event-1")
            self.assertEqual(first["selection"]["sourceId"], "src-a")
            self._rewrite_group(
                lambda document: document["groups"][0].update(
                    sources=[source for source in document["groups"][0]["sources"] if source["id"] != "src-a"]
                )
            )
            restarted = self.service()
            offered = self.resolve(restarted, "event-2")
            self.assertEqual(offered["outcome"], "offer")
            self.assertEqual(offered["reason"], "switch_offer_unavailable")
            self.assertEqual(offered["offer"]["sourceId"], "src-b")
            self.assertEqual(offered["fromSourceId"], "src-a")
            state = json.loads(self.state.read_text())
            self.assertEqual(state["sessions"]["session-1"]["binding"]["sourceId"], "src-a")
            self.assertEqual(len(state["sessions"]["session-1"]["decisions"]), 2)
            applied = restarted.apply_offer(
                state_path=self.state, group_id="group-one", session_id="session-1",
                offer_id=offered["offer"]["offerId"], event_id="event-3", now=NOW,
            )
            self.assertEqual(applied["reason"], "user_applied_offer")
            self.assertEqual(applied["selection"]["sourceId"], "src-b")
            after_restart = self.service()
            current = self.resolve(after_restart, "event-4")
            self.assertEqual(current["reason"], "current_source_usable")
            self.assertEqual(current["selection"]["sourceId"], "src-b")

    def test_removed_binding_auto_switches_only_when_enabled(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b, auto_switch=True)
            service = self.service()
            self.resolve(service, "event-1")
            self._rewrite_group(
                lambda document: document["groups"][0].update(
                    sources=[source for source in document["groups"][0]["sources"] if source["id"] != "src-a"]
                )
            )
            switched = self.resolve(self.service(), "event-2")
            self.assertEqual(switched["outcome"], "routed")
            self.assertEqual(switched["reason"], "auto_switch_unavailable")
            self.assertEqual(switched["selection"]["sourceId"], "src-b")
            self.assertEqual(switched["fromSourceId"], "src-a")

    def test_stale_offer_is_rejected_after_target_repoint_and_fresh_offer_works(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b, auto_switch=False)
            service = self.service()
            self.resolve(service, "event-1")
            quota = self.write_quota({"src-a": {"state": "exhausted"}})
            offered = self.resolve(service, "event-2", quota=quota)
            self.assertEqual(offered["outcome"], "offer")
            self.assertEqual(offered["offer"]["sourceId"], "src-b")
            old_offer_id = offered["offer"]["offerId"]
            self._rewrite_group(
                lambda document: next(
                    source for source in document["groups"][0]["sources"] if source["id"] == "src-b"
                ).update(
                    {
                        "engine": "pi",
                        "providerId": "new-provider",
                        "localEndpointId": "local-a",
                        "model": "model-a",
                    }
                )
            )
            changed_service = self.service()
            with self.assertRaises(mg.GroupError) as caught:
                changed_service.apply_offer(
                    state_path=self.state, group_id="group-one", session_id="session-1",
                    offer_id=old_offer_id, event_id="event-3", quota=quota, now=NOW,
                )
            self.assertEqual(caught.exception.code, "OFFER_STALE")
            state_after_stale = json.loads(self.state.read_text())
            self.assertEqual(state_after_stale["sessions"]["session-1"]["binding"]["sourceId"], "src-a")
            fresh = self.resolve(changed_service, "event-4", quota=quota)
            self.assertEqual(fresh["outcome"], "offer")
            self.assertNotEqual(fresh["offer"]["offerId"], old_offer_id)
            self.assertEqual(fresh["offer"]["engine"], "pi")
            self.assertEqual(fresh["offer"]["localEndpointId"], "local-a")
            self.assertEqual(fresh["offer"]["model"], "model-a")
            applied = changed_service.apply_offer(
                state_path=self.state, group_id="group-one", session_id="session-1",
                offer_id=fresh["offer"]["offerId"], event_id="event-5", quota=quota, now=NOW,
            )
            self.assertEqual(applied["reason"], "user_applied_offer")
            self.assertEqual(applied["selection"]["sourceId"], "src-b")
            self.assertEqual(applied["selection"]["engine"], "pi")
            self.assertEqual(applied["selection"]["localEndpointId"], "local-a")

    def test_reconfigured_binding_requires_fresh_offer_and_can_be_confirmed(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b, auto_switch=False)
            self.resolve(self.service(), "event-1")
            self._rewrite_group(
                lambda document: next(
                    source for source in document["groups"][0]["sources"] if source["id"] == "src-a"
                ).update(
                    {
                        "engine": "pi",
                        "providerId": "repointed",
                        "localEndpointId": "local-b",
                        "model": "model-b",
                    }
                )
            )
            service = self.service()
            offered = self.resolve(service, "event-2")
            self.assertEqual(offered["outcome"], "offer")
            self.assertEqual(offered["offer"]["sourceId"], "src-a")
            self.assertEqual(offered["offer"]["engine"], "pi")
            self.assertEqual(offered["offer"]["localEndpointId"], "local-b")
            applied = service.apply_offer(
                state_path=self.state, group_id="group-one", session_id="session-1",
                offer_id=offered["offer"]["offerId"], event_id="event-3", now=NOW,
            )
            self.assertEqual(applied["reason"], "user_applied_offer")
            self.assertEqual(applied["selection"]["sourceId"], "src-a")
            self.assertEqual(applied["selection"]["engine"], "pi")
            self.assertEqual(applied["selection"]["model"], "model-b")

    def test_duplicate_source_id_across_groups_is_rejected_with_migration(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b)
            document = {
                "schemaVersion": 1,
                "localConfig": str(self.local_config),
                "groups": [
                    {
                        "id": "group-a", "name": "A", "strategy": "order", "autoSwitch": False,
                        "sources": [{
                            "id": "primary", "localEndpointId": "local-a", "model": "model-a",
                            "credentialEnv": "SYNTH_A",
                        }],
                    },
                    {
                        "id": "group-b", "name": "B", "strategy": "order", "autoSwitch": False,
                        "sources": [{
                            "id": "primary", "localEndpointId": "local-b", "model": "model-b",
                            "credentialEnv": "SYNTH_B",
                        }],
                    },
                ],
            }
            self.group_config.write_text(json.dumps(document))
            with self.assertRaises(mg.GroupError) as caught:
                self.service()
            self.assertEqual(caught.exception.code, "DUPLICATE_SOURCE_ID")
            self.assertIn("alpha-primary", caught.exception.detail)
            # Migration: namespace ids per group and update quota keys.
            document["groups"][0]["sources"][0]["id"] = "group-a-primary"
            document["groups"][1]["sources"][0]["id"] = "group-b-primary"
            self.group_config.write_text(json.dumps(document))
            migrated = mg.load_group_config(self.group_config)
            self.assertEqual(len(migrated.groups), 2)
            quota = self.write_quota({"group-a-primary": {"state": "exhausted"}})
            service = self.service()
            resolved = service.resolve(
                state_path=self.state, group_id="group-b", session_id="session-b",
                event_id="event-b", quota=quota, now=NOW,
            )
            self.assertEqual(resolved["selection"]["sourceId"], "group-b-primary")

    def test_oversized_legacy_state_is_loaded_compacted_and_restart_safe(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b)
            sessions = {}
            for index in range(30):
                events = {
                    f"old-{index}-{event}": {
                        "fingerprint": f"{index:02d}{event:02d}" + "f" * 28,
                        "result": {"pad": "x" * 900, "event": event},
                    }
                    for event in range(40)
                }
                sessions[f"old-{index}"] = {
                    "groupId": "group-one",
                    "binding": None,
                    "decisions": [],
                    "events": events,
                    "offers": {},
                }
            state = {"schemaVersion": 1, "sessions": sessions}
            raw = (json.dumps(state, indent=2) + "\n").encode()
            self.assertGreater(len(raw), mg.MAX_STATE_BYTES)
            self.state.write_bytes(raw)
            service = self.service()
            prefix = mg.migrate_event_history(self.state)["newEventPrefix"]
            result = self.resolve(service, prefix + "capacity-1")
            self.assertEqual(result["outcome"], "routed")
            self.assertLessEqual(self.state.stat().st_size, mg.MAX_STATE_BYTES)
            json.loads(self.state.read_text())
            restarted = self.service()
            current = self.resolve(restarted, prefix + "capacity-2")
            self.assertEqual(current["reason"], "current_source_usable")
            decisions = restarted.decisions(self.state, "session-1")["decisions"]
            self.assertEqual(len(decisions), 2)
            self.assertEqual(decisions[0]["eventId"], prefix + "capacity-2")

    def test_capacity_failure_preserves_previous_readable_state(self) -> None:
        old_state = {
            "schemaVersion": 1,
            "sessions": {
                "session-1": {
                    "groupId": "group-one", "binding": None, "decisions": [], "events": {}, "offers": {},
                }
            },
        }
        mg._write_state(self.state, old_state, max_bytes=4096)
        before = self.state.read_bytes()
        huge = {
            "schemaVersion": 1,
            "sessions": {
                "huge": {
                    "groupId": "group-one",
                    "binding": None,
                    "decisions": [],
                    "events": {"e": {"fingerprint": "f" * 32, "result": {"pad": "x" * 8192}}},
                    "offers": {},
                }
            },
        }
        with self.assertRaises(mg.GroupError) as caught:
            mg._write_state(self.state, huge, protected_session="huge", max_bytes=256)
        self.assertEqual(caught.exception.code, "GROUP_STATE_CAPACITY")
        self.assertEqual(self.state.read_bytes(), before)
        self.assertEqual(mg._load_state(self.state)["sessions"]["session-1"]["groupId"], "group-one")


class LegacyUpgradeCliTests(CliBase):
    """G1: an operator upgrades real legacy data only through the CLI."""

    def _legacy_inputs(self, server: LoopbackModels) -> tuple[Path, Path, Path]:
        local = self.root / "local.json"
        local.write_text(json.dumps({
            "schemaVersion": 1,
            "endpoints": [{"id": "local-a", "name": "A", "baseUrl": server.base_url, "timeoutMs": 500}],
        }))
        config = self.root / "legacy-groups.json"
        source = {
            "id": "primary", "engine": "claude-code", "providerId": "local-a",
            "localEndpointId": "local-a", "model": "model-a", "effort": "high",
        }
        config.write_text(json.dumps({
            "schemaVersion": 1,
            "localConfig": str(local),
            "groups": [
                {"id": "one", "autoSwitch": False, "sources": [dict(source)]},
                {"id": "two", "autoSwitch": False, "sources": [dict(source)]},
            ],
        }))
        quota = self.root / "legacy-quota.json"
        quota.write_text(json.dumps({
            "schemaVersion": 1,
            "sources": {"primary": {"state": "exhausted"}},
        }))
        return config, quota, self.root / "legacy-state.json"

    def test_migration_rejects_using_the_config_as_the_quota_file(self) -> None:
        self.group_config.write_text('{"schemaVersion": 1, "groups": []}')
        before = self.group_config.read_bytes()
        with self.assertRaises(mg.GroupError) as invalid:
            mg.migrate_source_ids(self.group_config, [("one", "previous", "new")], quota_path=self.group_config)
        self.assertEqual(invalid.exception.code, "GROUP_CONFIG_INVALID")
        self.assertEqual(before, self.group_config.read_bytes())

    def test_duplicate_source_and_quota_migrate_together(self) -> None:
        with LoopbackModels(["model-a"]) as server:
            config, quota, state = self._legacy_inputs(server)
            duplicate = self._cli("validate", "--config", str(config))
            self.assertEqual(self._error(duplicate)["code"], "DUPLICATE_SOURCE_ID")
            migrated = self._ok(self._cli(
                "migrate-source-ids", "--config", str(config), "--quota", str(quota),
                "--rename", "one:primary=alpha-primary",
                "--rename", "two:primary=beta-primary",
            ))
            self.assertEqual(migrated["movedQuotaRows"], {"primary": ["alpha-primary", "beta-primary"]})
            validated = self._ok(self._cli("validate", "--config", str(config)))
            self.assertEqual(
                [group["sources"][0]["id"] for group in validated["groups"]],
                ["alpha-primary", "beta-primary"],
            )
            rows = json.loads(quota.read_text())["sources"]
            self.assertNotIn("primary", rows)
            self.assertEqual(rows["alpha-primary"]["state"], "exhausted")
            self.assertEqual(rows["beta-primary"]["state"], "exhausted")

            # The legacy shared row was exhausted.  Copying it to both new
            # ids means neither group can silently route after the migration.
            unavailable_one = self._ok(self._cli(
                "resolve", "--config", str(config), "--state", str(state), "--group", "one",
                "--session", "one-session", "--event-id", "one-1", "--quota", str(quota),
            ))
            self.assertEqual(unavailable_one["outcome"], "unavailable")
            unavailable_two = self._ok(self._cli(
                "resolve", "--config", str(config), "--state", str(state), "--group", "two",
                "--session", "two-session", "--event-id", "two-1", "--quota", str(quota),
            ))
            self.assertEqual(unavailable_two["outcome"], "unavailable")

            # An explicit quota decision for one source then routes normally.
            self._ok(self._cli("quota-set", "--quota", str(quota), "--source", "beta-primary", "--state", "available"))
            routed = self._ok(self._cli(
                "resolve", "--config", str(config), "--state", str(state), "--group", "two",
                "--session", "two-session", "--event-id", "two-2", "--quota", str(quota),
            ))
            self.assertEqual(routed["selection"]["sourceId"], "beta-primary")

    def test_partial_migration_is_rejected_and_old_quota_is_not_silently_ignored(self) -> None:
        with LoopbackModels(["model-a"]) as server:
            config, quota, state = self._legacy_inputs(server)
            before = config.read_bytes()
            partial = self._cli(
                "migrate-source-ids", "--config", str(config),
                "--rename", "one:primary=alpha-primary",
            )
            self.assertEqual(self._error(partial)["code"], "SOURCE_MIGRATION_INCOMPLETE")
            self.assertEqual(config.read_bytes(), before)
            self.assertEqual(json.loads(quota.read_text())["sources"]["primary"]["state"], "exhausted")

            # Renaming the config without moving quota rows leaves the old
            # exhausted key unmatched and no row for either new source.  The
            # resolver must refuse instead of treating both as available.
            self._ok(self._cli(
                "migrate-source-ids", "--config", str(config),
                "--rename", "one:primary=alpha-primary",
                "--rename", "two:primary=beta-primary",
            ))
            blocked = self._cli(
                "resolve", "--config", str(config), "--state", str(state), "--group", "two",
                "--session", "two-session", "--event-id", "two-1", "--quota", str(quota),
            )
            self.assertEqual(self._error(blocked)["code"], "QUOTA_MIGRATION_INCOMPLETE")
            self.assertFalse(state.exists())

            # Explicitly covering every configured source makes the old stale
            # key ignorable; the operator still has to decide each new row.
            self._ok(self._cli("quota-set", "--quota", str(quota), "--source", "alpha-primary", "--state", "exhausted"))
            self._ok(self._cli("quota-set", "--quota", str(quota), "--source", "beta-primary", "--state", "available"))
            routed = self._ok(self._cli(
                "resolve", "--config", str(config), "--state", str(state), "--group", "two",
                "--session", "two-session", "--event-id", "two-1", "--quota", str(quota),
            ))
            self.assertEqual(routed["selection"]["sourceId"], "beta-primary")
            blocked_one = self._ok(self._cli(
                "resolve", "--config", str(config), "--state", str(state), "--group", "one",
                "--session", "one-session", "--event-id", "one-1", "--quota", str(quota),
            ))
            self.assertEqual(blocked_one["outcome"], "unavailable")


class MaintenanceCliTests(CliBase):
    """G2: two-group maintenance, explicit limits and non-destructive rejects."""

    def test_last_source_ninth_source_and_other_group_availability(self) -> None:
        with LoopbackModels(["m-1", "m-2"]) as server:
            local = self.root / "local.json"
            local.write_text(json.dumps({
                "schemaVersion": 1,
                "endpoints": [{"id": "local-a", "name": "A", "baseUrl": server.base_url, "timeoutMs": 500}],
            }))
            config = self.root / "groups.json"
            state = self.root / "state.json"
            self._ok(self._cli("init", "--config", str(config), "--local-config", str(local)))
            self._ok(self._cli("group-set", "--config", str(config), "--id", "group-a", "--auto-switch"))
            self._ok(self._cli("group-set", "--config", str(config), "--id", "group-b", "--no-auto-switch"))
            for index in range(1, 9):
                self._ok(self._cli(
                    "source-set", "--config", str(config), "--group", "group-a",
                    "--id", f"a-{index}", "--local-endpoint", "local-a", "--model", "m-1",
                ))
            self._ok(self._cli(
                "source-set", "--config", str(config), "--group", "group-b",
                "--id", "b-1", "--local-endpoint", "local-a", "--model", "m-2",
            ))
            valid = self._ok(self._cli("validate", "--config", str(config)))
            self.assertEqual(len(valid["groups"][0]["sources"]), 8)
            before_ninth = config.read_bytes()
            ninth = self._cli(
                "source-set", "--config", str(config), "--group", "group-a",
                "--id", "a-9", "--local-endpoint", "local-a", "--model", "m-1",
            )
            self.assertEqual(self._error(ninth)["code"], "GROUP_SOURCE_LIMIT")
            self.assertEqual(config.read_bytes(), before_ninth)
            self.assertEqual(len(self._ok(self._cli("show", "--config", str(config), "--group", "group-a"))["group"]["sources"]), 8)

            before_remove = config.read_bytes()
            last = self._cli("source-remove", "--config", str(config), "--group", "group-b", "--id", "b-1")
            self.assertEqual(self._error(last)["code"], "GROUP_LAST_SOURCE")
            self.assertEqual(config.read_bytes(), before_remove)
            # The rejected edit leaves group A fully readable/resolvable.
            routed = self._ok(self._cli(
                "resolve", "--config", str(config), "--state", str(state),
                "--group", "group-a", "--session", "a-session", "--event-id", "a-1",
            ))
            self.assertEqual(routed["selection"]["sourceId"], "a-1")
            routed_b = self._ok(self._cli(
                "resolve", "--config", str(config), "--state", str(state),
                "--group", "group-b", "--session", "b-session", "--event-id", "b-1",
            ))
            self.assertEqual(routed_b["selection"]["sourceId"], "b-1")

            # Enable/disable is an ordinary edit and the removal above only
            # failed for the last source; a non-last removal succeeds.
            self._ok(self._cli("source-set", "--config", str(config), "--group", "group-a", "--id", "a-1", "--off"))
            shown = self._ok(self._cli("show", "--config", str(config), "--group", "group-a"))
            self.assertTrue(next(source for source in shown["group"]["sources"] if source["id"] == "a-1")["off"])
            self._ok(self._cli("source-set", "--config", str(config), "--group", "group-a", "--id", "a-1", "--on"))
            self._ok(self._cli("source-remove", "--config", str(config), "--group", "group-a", "--id", "a-8"))
            self.assertEqual(len(self._ok(self._cli("show", "--config", str(config), "--group", "group-a"))["group"]["sources"]), 7)

    def test_concurrent_source_edits_are_serialized_and_reread(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        with LoopbackModels(["m-1"]) as server:
            local = self.root / "local.json"
            local.write_text(json.dumps({
                "schemaVersion": 1,
                "endpoints": [{"id": "local-a", "name": "A", "baseUrl": server.base_url, "timeoutMs": 500}],
            }))
            config = self.root / "groups.json"
            self._ok(self._cli("init", "--config", str(config), "--local-config", str(local)))
            self._ok(self._cli("group-set", "--config", str(config), "--id", "group-c"))
            def add(index: int):
                return self._cli(
                    "source-set", "--config", str(config), "--group", "group-c",
                    "--id", f"c-{index}", "--local-endpoint", "local-a", "--model", "m-1",
                )
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(add, range(1, 9)))
            self.assertTrue(all(result.returncode == 0 for result in results),
                            [result.stderr for result in results if result.returncode])
            # A fresh process sees every serialized edit, none lost.
            shown = self._ok(self._cli("show", "--config", str(config), "--group", "group-c"))
            self.assertEqual({source["id"] for source in shown["group"]["sources"]}, {f"c-{i}" for i in range(1, 9)})

    def test_empty_group_draft_is_not_usable_until_a_source_exists(self) -> None:
        local = self.root / "local.json"
        local.write_text(json.dumps({
            "schemaVersion": 1,
            "endpoints": [{"id": "local-a", "baseUrl": "http://127.0.0.1:1", "timeoutMs": 100}],
        }))
        config = self.root / "groups.json"
        self._ok(self._cli("init", "--config", str(config), "--local-config", str(local)))
        self._ok(self._cli("group-set", "--config", str(config), "--id", "empty"))
        rejected = self._cli("validate", "--config", str(config))
        self.assertEqual(self._error(rejected)["code"], "GROUP_CONFIG_INVALID")
        self._ok(self._cli(
            "source-set", "--config", str(config), "--group", "empty",
            "--id", "source", "--local-endpoint", "local-a", "--model", "m-1",
        ))
        self._ok(self._cli("validate", "--config", str(config)))

    def test_quota_and_config_size_bounds_preserve_previous_files(self) -> None:
        quota = self.root / "quota-large.json"
        rows = {}
        index = 0
        while len((json.dumps({"schemaVersion": 1, "sources": rows}, indent=2) + "\n").encode()) < mg.MAX_CONFIG_BYTES - 60:
            rows[f"{index:064d}"] = {"state": "available"}
            index += 1
        while len((json.dumps({"schemaVersion": 1, "sources": rows}, indent=2) + "\n").encode()) > mg.MAX_CONFIG_BYTES:
            rows.popitem()
        document = {"schemaVersion": 1, "sources": rows}
        quota.write_text(json.dumps(document, indent=2) + "\n")
        before = quota.read_bytes()
        self.assertLessEqual(len(before), mg.MAX_CONFIG_BYTES)
        overflow = self._cli("quota-set", "--quota", str(quota), "--source", "9" * 64, "--state", "available")
        self.assertEqual(self._error(overflow)["code"], "GROUP_QUOTA_CAPACITY")
        self.assertEqual(quota.read_bytes(), before)

        oversized_config = self.root / "too-large.json"
        oversized_config.write_bytes(b'{"schemaVersion":1,"groups":[]}' + b" " * mg.MAX_CONFIG_BYTES)
        result = self._cli("validate", "--config", str(oversized_config))
        self.assertEqual(self._error(result)["code"], "GROUP_CONFIG_INVALID")
        self.assertIn("bounded", self._error(result)["message"])


class ReplayConcurrencyTests(CliBase):
    """G3: one committed routing decision per event id."""

    def test_replay_after_sixty_four_events_in_new_process_is_idempotent(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b)
            service = self.service()
            first = self.resolve(service, "event-0")
            self.assertTrue(first["recorded"])
            for index in range(1, 65):
                self.resolve(service, f"event-{index}")
            before = self.state.read_bytes()
            replay = subprocess.run(
                [sys.executable, str(CLI), "resolve", "--config", str(self.group_config),
                 "--state", str(self.state), "--group", "group-one", "--session", "session-1",
                 "--event-id", "event-0", "--credentials", str(self.credentials)],
                cwd=str(ROOT), env={**os.environ, "CINDY_MODEL_CONFIG_DIR": ""},
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(replay.returncode, 0, replay.stderr)
            result = json.loads(replay.stdout)
            self.assertTrue(result["idempotent"])
            self.assertFalse(result["recorded"])
            self.assertEqual(self.state.read_bytes(), before)
            decisions = self.service().decisions(self.state, "session-1")["decisions"]
            self.assertEqual(len(decisions), mg.MAX_DECISIONS)
            stored = json.loads(self.state.read_text())["sessions"]["session-1"]
            self.assertIn("event-0", stored["settled"])

    def test_settled_marker_survives_event_cache_eviction(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(
                server_a, server_b,
                sources=[{"id": "src-off", "localEndpointId": "local-a", "model": "model-a", "off": True}],
            )
            service = self.service()
            self.resolve(service, "old-event")
            # Simulate the bounded event cache having moved past the original
            # result while the compact settled marker remains.
            document = json.loads(self.state.read_text())
            session = document["sessions"]["session-1"]
            session["events"] = {
                "filler": {"fingerprint": "f" * 32, "result": {"outcome": "unavailable"}}
            }
            self.state.write_text(json.dumps(document, indent=2) + "\n")
            stored = json.loads(self.state.read_text())["sessions"]["session-1"]
            self.assertNotIn("old-event", stored["events"])
            self.assertIn("old-event", stored["settled"])
            before = self.state.read_bytes()
            replay = self.service().resolve(
                state_path=self.state, group_id="group-one", session_id="session-1",
                event_id="old-event", now=NOW,
            )
            self.assertTrue(replay["idempotent"])
            self.assertFalse(replay["recorded"])
            self.assertEqual(replay["reason"], "event_already_settled")
            self.assertEqual(self.state.read_bytes(), before)

    def test_upgrade_reserves_a_stable_namespace_and_rejects_unknown_old_events(self) -> None:
        with LoopbackModels(["model-a"]) as local, LoopbackModels(["model-b"]) as backup:
            self.write_inputs(local, backup)
            fixture = Path(__file__).with_name("fixtures") / "m02-binding-36ad6cd9.json"
            self.state.write_bytes(fixture.read_bytes())
            before = self.state.read_bytes()
            with self.assertRaises(mg.GroupError) as unknown:
                self.resolve(self.service(), "forgotten")
            self.assertEqual(unknown.exception.code, "LEGACY_EVENT_UNKNOWN")
            self.assertEqual(before, self.state.read_bytes())
            def migrate():
                return self._ok(self._cli("state-migrate-events", "--state", str(self.state)))["newEventPrefix"]
            prefix = migrate()
            self.assertEqual(prefix, migrate())
            with self.assertRaises(mg.GroupError) as still_unknown:
                self.resolve(self.service(), "forgotten")
            self.assertEqual(still_unknown.exception.code, "LEGACY_EVENT_UNKNOWN")
            self.assertTrue(self.resolve(self.service(), "legacy-start")["idempotent"])
            self.assertTrue(self.resolve(self.service(), prefix + "new")["recorded"])
            self.assertTrue(self.resolve(self.service(), prefix + "new")["idempotent"])

    def test_full_state_refuses_new_settlements_and_preserves_other_sessions(self) -> None:
        with LoopbackModels(["model-a"]) as local, LoopbackModels(["model-b"]) as backup:
            self.write_inputs(local, backup)
            self.resolve(self.service(), "first")
            document = json.loads(self.state.read_bytes())
            session = document["sessions"]["session-1"]
            for index in range(mg.MAX_SETTLED_EVENTS - 1):
                session["settled"][f"older-{index}"] = mg.LEGACY_SETTLED_MARKER
            for index in range(mg.MAX_SESSIONS - 1):
                document["sessions"][f"s-{index}"] = {"groupId": "group-one"}
            self.state.write_text(json.dumps(document))
            before = self.state.read_bytes()
            service = self.service()
            for session_id in ("session-1", "new-session"):
                with self.assertRaises(mg.GroupError) as full:
                    service.resolve(state_path=self.state, group_id="group-one", session_id=session_id,
                                    event_id="new-event", now=NOW)
                self.assertEqual(full.exception.code, "GROUP_STATE_CAPACITY")
            self.assertTrue(self.resolve(service, "first")["idempotent"])
            self.assertEqual(self.state.read_bytes(), before)

    def test_same_event_concurrently_settles_once(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(
                server_a, server_b,
                sources=[{
                    "id": "src-off", "localEndpointId": "local-a", "model": "model-a", "off": True,
                }],
            )
            service = self.service()
            def call(_index: int) -> dict:
                return self.resolve(service, "same-event")
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(call, range(8)))
            self.assertEqual(sum(1 for result in results if result["recorded"]), 1)
            self.assertEqual(sum(1 for result in results if result["idempotent"]), 7)
            decisions = self.service().decisions(self.state, "session-1")["decisions"]
            self.assertEqual([decision["eventId"] for decision in decisions], ["same-event"])

    def test_explicit_legacy_settlement_import_is_operator_path(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b)
            self.state.write_text(json.dumps({
                "schemaVersion": 1,
                "sessions": {"session-1": {
                    "groupId": "group-one", "binding": None, "decisions": [],
                    "events": {}, "offers": {},
                }},
            }))
            marked = self._ok(self._cli(
                "state-mark-settled", "--state", str(self.state),
                "--session", "session-1", "--event-id", "legacy-unknown",
            ))
            self.assertEqual(marked["marker"], "legacy-settled")
            before = self.state.read_bytes()
            replay = self.resolve(self.service(), "legacy-unknown")
            self.assertTrue(replay["idempotent"])
            self.assertFalse(replay["recorded"])
            self.assertEqual(replay["reason"], "event_already_settled")
            self.assertEqual(self.state.read_bytes(), before)
            self.assertEqual(self.service().decisions(self.state, "session-1")["decisions"], [])

    def test_legacy_decision_only_event_is_answered_conservatively(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b)
            self.state.write_text(json.dumps({
                "schemaVersion": 1,
                "sessions": {
                    "session-1": {
                        "groupId": "group-one",
                        "binding": None,
                        "decisions": [{"eventId": "legacy-event", "sourceId": "src-a"}],
                        "events": {},
                        "offers": {},
                    }
                },
            }))
            before = self.state.read_bytes()
            replay = self.resolve(self.service(), "legacy-event")
            self.assertTrue(replay["idempotent"])
            self.assertFalse(replay["recorded"])
            self.assertEqual(replay["reason"], "event_already_settled")
            self.assertEqual(self.state.read_bytes(), before)


class ExampleInputTests(unittest.TestCase):
    def test_examples_are_credential_free_and_parseable(self) -> None:
        models = ROOT / "selfhost" / "models"
        for name in ("model-groups.example.json", "group-quota.example.json", "group-credentials.example.json"):
            path = models / name
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("sk-", text)
            self.assertNotIn(SECRET, text)
            json.loads(text)
        credentials = mg.load_credentials(models / "group-credentials.example.json")
        self.assertEqual(credentials.present, frozenset({"SYNTHETIC_A", "SYNTHETIC_B"}))
        quota = mg.load_quota(models / "group-quota.example.json")
        self.assertEqual(quota["source-a"].state, "exhausted")
        self.assertEqual(quota["source-b"].state, "available")


class CliTests(GroupBase):
    def _run(self, *args: str) -> subprocess.CompletedProcess:
        environment = dict(os.environ)
        environment.pop("CINDY_MODEL_CONFIG_DIR", None)
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            cwd=str(ROOT), env=environment, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=60,
        )

    def test_cli_list_show_resolve_decisions_and_offer(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b, auto_switch=False)
            listed = self._run("list", "--config", str(self.group_config))
            self.assertEqual(listed.returncode, 0, listed.stderr)
            self.assertEqual(json.loads(listed.stdout)["groups"][0]["id"], "group-one")
            shown = self._run("show", "--config", str(self.group_config), "--group", "group-one")
            self.assertEqual(shown.returncode, 0, shown.stderr)
            self.assertEqual(len(json.loads(shown.stdout)["group"]["sources"]), 2)
            first = self._run(
                "resolve", "--config", str(self.group_config), "--state", str(self.state),
                "--group", "group-one", "--session", "session-1", "--event-id", "event-1",
                "--credentials", str(self.credentials),
            )
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(json.loads(first.stdout)["selection"]["sourceId"], "src-a")
            quota = self.write_quota({"src-a": {"state": "exhausted"}})
            offer = self._run(
                "resolve", "--config", str(self.group_config), "--state", str(self.state),
                "--group", "group-one", "--session", "session-1", "--event-id", "event-2",
                "--credentials", str(self.credentials), "--quota", str(self.quota),
            )
            self.assertEqual(offer.returncode, 0, offer.stderr)
            offer_body = json.loads(offer.stdout)
            self.assertEqual(offer_body["outcome"], "offer")
            applied = self._run(
                "apply-offer", "--config", str(self.group_config), "--state", str(self.state),
                "--group", "group-one", "--session", "session-1",
                "--offer-id", offer_body["offer"]["offerId"], "--event-id", "event-3",
                "--credentials", str(self.credentials), "--quota", str(self.quota),
            )
            self.assertEqual(applied.returncode, 0, applied.stderr)
            self.assertEqual(json.loads(applied.stdout)["selection"]["sourceId"], "src-b")
            decisions = self._run(
                "decisions", "--config", str(self.group_config), "--state", str(self.state),
                "--session", "session-1",
            )
            self.assertEqual(decisions.returncode, 0, decisions.stderr)
            self.assertEqual(len(json.loads(decisions.stdout)["decisions"]), 3)
            self.assertNotIn(SECRET, decisions.stdout)

    def test_cli_does_not_read_ambient_credentials(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b)
            environment = dict(os.environ)
            environment["ANTHROPIC_AUTH_TOKEN"] = SECRET
            result = subprocess.run(
                [
                    sys.executable, str(CLI), "resolve",
                    "--config", str(self.group_config), "--state", str(self.state),
                    "--group", "group-one", "--session", "session-1", "--event-id", "event-1",
                ],
                cwd=str(ROOT), env=environment, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            body = json.loads(result.stdout)
            self.assertEqual(body["outcome"], "unavailable")
            self.assertEqual([item["reason"] for item in body["trace"]], ["credential_missing", "credential_missing"])
            self.assertNotIn(SECRET, result.stdout + result.stderr)

    def test_cli_errors_are_structured(self) -> None:
        with LoopbackModels(["model-a"]) as server_a, LoopbackModels(["model-b"]) as server_b:
            self.write_inputs(server_a, server_b)
            missing = self._run("show", "--config", str(self.group_config), "--group", "missing")
            self.assertEqual(missing.returncode, 2)
            self.assertEqual(json.loads(missing.stderr)["error"]["code"], "GROUP_NOT_FOUND")
            wrong = self._run(
                "resolve", "--config", str(self.group_config), "--state", str(self.state),
                "--group", "group-one", "--session", "session-1", "--event-id", "event-1",
                "--model", "outside-model",
            )
            self.assertEqual(wrong.returncode, 2)
            self.assertEqual(json.loads(wrong.stderr)["error"]["code"], "MODEL_NOT_ALLOWED")
            self.assertNotIn(SECRET, wrong.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
