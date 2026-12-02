#!/usr/bin/env python3
"""Deterministic M04 local discovery/selection/probe tests.

All network activity is against synthetic loopback HTTP servers created by the
test.  No LAN scan, arbitrary port scan, third-party endpoint, private profile,
credential, provider fallback or real local model inference is used.

Run from the repository root:

    python selfhost/tests/model_preview_local_models.py -v
"""

from __future__ import annotations

import json
import os
import socket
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

from selfhost.models import local_models as lm  # noqa: E402

SECRET = "sk-SYNTHETIC-LOCAL-DIAGNOSTIC"
CLI = ROOT / "selfhost" / "models" / "model_cli.py"
NOW = datetime(2026, 12, 2, 0, 0, 0, tzinfo=timezone.utc)


def _tempdir() -> str:
    parent = os.environ.get("CINDY_MODEL_PREVIEW_TMP")
    if parent:
        Path(parent).mkdir(parents=True, exist_ok=True)
        return tempfile.mkdtemp(prefix="local-models-", dir=parent)
    return tempfile.mkdtemp(prefix="local-models-")


def _endpoint_doc(base_url: str, **overrides) -> dict:
    document = {
        "id": "local-a",
        "name": "Synthetic local runtime",
        "baseUrl": base_url,
        "timeoutMs": 500,
    }
    document.update(overrides)
    return document


def _config_doc(*endpoints: dict) -> dict:
    return {"schemaVersion": 1, "endpoints": list(endpoints)}


class LocalHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args) -> None:
        return

    def _send(self, status: int, body: bytes) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass

    def do_GET(self) -> None:  # noqa: N802
        self.server.requests.append({"method": "GET", "path": self.path, "headers": dict(self.headers)})
        if self.path != "/v1/models":
            self._send(404, b'{"error":"not found"}')
            return
        mode = self.server.mode
        if mode == "timeout":
            time.sleep(0.35)
            self._send(200, b'{"data":[]}')
            return
        if mode == "malformed":
            self._send(200, ("<html>upstream diagnostic " + SECRET + "</html>").encode())
            return
        if mode == "http_error":
            self._send(503, ("service unavailable " + SECRET).encode())
            return
        if mode == "empty":
            self._send(200, b'{"data":[]}')
            return
        if mode == "models_shape":
            self._send(
                200,
                json.dumps(
                    {
                        "models": [
                            {"id": "qwen2.5:7b", "name": "Qwen 2.5 7B", "context_length": 32768},
                            "llama3.2:3b",
                        ]
                    }
                ).encode(),
            )
            return
        self._send(
            200,
            json.dumps(
                {
                    "data": [
                        {"id": "qwen2.5:7b", "name": "Qwen 2.5 7B", "context_length": 32768},
                        {"id": "llama3.2:3b", "context_length": "8192"},
                    ]
                }
            ).encode(),
        )

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length) if length else b""
        self.server.requests.append(
            {"method": "POST", "path": self.path, "headers": dict(self.headers), "body": body}
        )
        if self.path != "/v1/chat/completions":
            self._send(404, b'{"error":"not found"}')
            return
        mode = self.server.mode
        if mode == "probe_timeout":
            time.sleep(0.35)
            self._send(200, b'{"choices":[]}')
            return
        if mode == "probe_malformed":
            self._send(200, ("not json " + SECRET).encode())
            return
        if mode == "probe_500":
            self._send(500, ("probe failed " + SECRET).encode())
            return
        if mode == "probe_wrong":
            self._send(
                200,
                json.dumps(
                    {"choices": [{"message": {"content": "diagnostic " + SECRET}}]}
                ).encode(),
            )
            return
        if mode == "probe_explanatory":
            self._send(
                200,
                json.dumps(
                    {"choices": [{"message": {"content": "LOCAL_OK because mock"}}]}
                ).encode(),
            )
            return
        if mode == "probe_wrong_model":
            self._send(
                200,
                json.dumps(
                    {
                        "model": "other-model",
                        "choices": [{"message": {"content": "LOCAL_OK"}}],
                    }
                ).encode(),
            )
            return
        if mode == "probe_nonstring_model":
            self._send(
                200,
                json.dumps(
                    {
                        "model": ["qwen2.5:7b"],
                        "choices": [{"message": {"content": "LOCAL_OK"}}],
                    }
                ).encode(),
            )
            return
        if mode == "probe_correct_model":
            self._send(
                200,
                json.dumps(
                    {
                        "model": "qwen2.5:7b",
                        "choices": [{"message": {"content": " LOCAL_OK \n"}}],
                    }
                ).encode(),
            )
            return
        if mode == "probe_model_absent":
            self._send(
                200,
                json.dumps(
                    {"choices": [{"message": {"content": " LOCAL_OK \n"}}]}
                ).encode(),
            )
            return
        if mode == "probe_empty":
            self._send(200, b'{"choices":[]}')
            return
        self._send(
            200,
            json.dumps(
                {
                    "choices": [
                        {"message": {"role": "assistant", "content": "LOCAL_OK"}}
                    ]
                }
            ).encode(),
        )


class LoopbackServer:
    def __init__(self, mode: str = "available") -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), LocalHandler)
        self.server.daemon_threads = True
        self.server.mode = mode
        self.server.requests = []
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"

    def __enter__(self) -> "LoopbackServer":
        self.thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self.server.shutdown()
        self.server.server_close()

    @property
    def requests(self) -> list[dict]:
        return self.server.requests


class ConfigTests(unittest.TestCase):
    def tearDown(self) -> None:
        pass

    def test_valid_config_and_loopback_validation(self) -> None:
        endpoints = lm.parse_local_config(
            _config_doc(
                _endpoint_doc("http://127.0.0.1:11434"),
                _endpoint_doc("http://localhost:1234", id="local-b", name="LM Studio"),
            )
        )
        self.assertEqual([endpoint.id for endpoint in endpoints], ["local-a", "local-b"])
        self.assertTrue(endpoints[0].describe()["endpointKind"].startswith("loopback"))
        self.assertNotIn("apiKey", json.dumps(endpoints[0].describe()))

    def test_non_loopback_lan_and_path_are_rejected(self) -> None:
        for base_url in (
            "http://192.168.1.10:11434",
            "http://10.0.0.2:11434",
            "http://0.0.0.0:11434",
            "http://example.com:11434",
            "http://127.0.0.1",
            "http://127.0.0.1:0",
            "http://127.0.0.1:11434/v1",
            "http://user:pass@127.0.0.1:11434",
            "http://127.0.0.1:11434?x=1",
        ):
            with self.subTest(base_url=base_url):
                with self.assertRaises(lm.LocalModelError) as caught:
                    lm.parse_local_config(_config_doc(_endpoint_doc(base_url)))
                self.assertEqual(caught.exception.category, "config_invalid")
                self.assertNotIn(SECRET, str(caught.exception))

    def test_credentials_and_unknown_fields_are_rejected_without_values(self) -> None:
        for field, value in (
            ("apiKey", SECRET),
            ("authorization", SECRET),
            ("token", SECRET),
        ):
            endpoint = _endpoint_doc("http://127.0.0.1:11434")
            endpoint[field] = value
            with self.subTest(field=field):
                with self.assertRaises(lm.LocalModelError) as caught:
                    lm.parse_local_config(_config_doc(endpoint))
                self.assertNotIn(SECRET, json.dumps(caught.exception.as_dict()))
                self.assertNotIn(SECRET, str(caught.exception))

    def test_duplicate_ids_and_too_many_endpoints(self) -> None:
        duplicate = _config_doc(
            _endpoint_doc("http://127.0.0.1:11434"),
            _endpoint_doc("http://127.0.0.1:11435"),
        )
        with self.assertRaises(lm.LocalModelError):
            lm.parse_local_config(duplicate)
        with self.assertRaises(lm.LocalModelError):
            lm.parse_local_config(
                _config_doc(
                    *[
                        _endpoint_doc(f"http://127.0.0.1:{11434 + i}", id=f"local-{i}")
                        for i in range(9)
                    ]
                )
            )

    def test_config_file_loading_bounds_and_json(self) -> None:
        with tempfile.TemporaryDirectory(dir=_tempdir()) as directory:
            path = Path(directory) / "local.json"
            path.write_text(json.dumps(_config_doc(_endpoint_doc("http://127.0.0.1:11434"))))
            self.assertEqual(len(lm.load_local_config(path)), 1)
            path.write_text("{not json")
            with self.assertRaises(lm.LocalModelError):
                lm.load_local_config(path)
            with self.assertRaises(lm.LocalModelError):
                lm.load_local_config(Path(directory) / "missing.json")


class ParserTests(unittest.TestCase):
    def _endpoint(self) -> lm.LocalEndpoint:
        return lm.parse_local_endpoint(_endpoint_doc("http://127.0.0.1:11434"), index=0)

    def _parse(self, payload) -> list[lm.LocalModel]:
        issues: list[dict] = []
        return lm.parse_models_response(payload, self._endpoint(), issues=issues)

    def test_supported_list_shapes_and_metadata(self) -> None:
        for payload in (
            {"data": [{"id": "m1", "name": "Model One", "context_length": 4096}]},
            {"models": [{"id": "m1", "name": "Model One", "context_window": "4096"}]},
            [{"id": "m1", "name": "Model One", "max_input_tokens": 4096}],
            ["m1"],
        ):
            with self.subTest(payload=payload):
                models = self._parse(payload)
                self.assertEqual([model.id for model in models], ["m1"])
                if payload != ["m1"]:
                    self.assertEqual(models[0].name, "Model One")
                    self.assertEqual(models[0].context_window, 4096)

    def test_entity_id_keys_are_reused_from_upstream_parser(self) -> None:
        models = self._parse(
            {
                "data": [
                    {"slug": "slug-model"},
                    {"key": "key-model"},
                    {"model_name": "named-model"},
                    {"model_id": "id-model"},
                ]
            }
        )
        self.assertEqual(
            [model.id for model in models],
            ["slug-model", "key-model", "named-model", "id-model"],
        )

    def test_duplicate_and_invalid_entries_are_skipped(self) -> None:
        issues: list[dict] = []
        models = lm.parse_models_response(
            {
                "data": [
                    {"id": "m1", "name": "First"},
                    {"id": "m1", "name": "Second"},
                    {"name": "missing id"},
                    ["bad"],
                ]
            },
            self._endpoint(),
            issues=issues,
        )
        self.assertEqual([model.id for model in models], ["m1"])
        self.assertTrue(any(issue["code"] == "duplicate-local-model" for issue in issues))
        self.assertTrue(any(issue["code"] == "local-model-skipped" for issue in issues))

    def test_malformed_shapes_are_rejected(self) -> None:
        for payload in ({"data": "no"}, {"models": {"id": "m1"}}, {}, 42):
            with self.subTest(payload=payload):
                with self.assertRaises(lm.LocalModelError) as caught:
                    self._parse(payload)
                self.assertEqual(caught.exception.category, "malformed_response")
        with self.assertRaises(lm.LocalModelError):
            self._parse({"data": [{"not": "a model"}]})

    def test_empty_list_is_a_successful_empty_inventory(self) -> None:
        self.assertEqual(self._parse({"data": []}), [])


class DiscoveryTests(unittest.TestCase):
    def test_available_loopback_discovery(self) -> None:
        with LoopbackServer("available") as server:
            endpoint = lm.parse_local_endpoint(
                _endpoint_doc(server.base_url), index=0
            )
            snapshot = lm.discover_snapshot(endpoint, now=NOW)
            self.assertEqual(snapshot.effective_state(NOW), "fresh")
            self.assertEqual([model.id for model in snapshot.models], ["qwen2.5:7b", "llama3.2:3b"])
            self.assertEqual(snapshot.models[0].name, "Qwen 2.5 7B")
            self.assertEqual(snapshot.models[0].context_window, 32768)
            self.assertEqual(snapshot.models[1].context_window, 8192)
            self.assertIsNone(snapshot.error)
            self.assertEqual(snapshot.as_dict(NOW)["health"]["state"], "available")
            self.assertEqual(len([r for r in server.requests if r["path"] == "/v1/models"]), 1)
            self.assertNotIn(SECRET, json.dumps(snapshot.as_dict(NOW)))

    def test_models_shape_is_supported_and_empty_is_authoritative(self) -> None:
        with LoopbackServer("models_shape") as server:
            endpoint = lm.parse_local_endpoint(_endpoint_doc(server.base_url), index=0)
            snapshot = lm.discover_snapshot(endpoint, now=NOW)
            self.assertEqual([model.id for model in snapshot.models], ["qwen2.5:7b", "llama3.2:3b"])
        with LoopbackServer("empty") as server:
            endpoint = lm.parse_local_endpoint(_endpoint_doc(server.base_url), index=0)
            previous = lm.discover_snapshot(lm.parse_local_endpoint(_endpoint_doc("http://127.0.0.1:1"), index=0), now=NOW)
            snapshot = lm.discover_snapshot(endpoint, previous=previous, now=NOW)
            self.assertEqual(snapshot.effective_state(NOW), "fresh")
            self.assertEqual(snapshot.models, ())

    def test_unreachable_endpoint_has_explicit_error(self) -> None:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        endpoint = lm.parse_local_endpoint(_endpoint_doc(f"http://127.0.0.1:{port}"), index=0)
        snapshot = lm.discover_snapshot(endpoint, now=NOW)
        self.assertEqual(snapshot.effective_state(NOW), "unavailable")
        self.assertEqual(snapshot.error["category"], "endpoint_unreachable")
        self.assertEqual(snapshot.models, ())
        self.assertNotIn(SECRET, json.dumps(snapshot.as_dict(NOW)))

    def test_malformed_response_is_safe_and_stale_keeps_previous_models(self) -> None:
        with LoopbackServer("available") as server:
            endpoint = lm.parse_local_endpoint(_endpoint_doc(server.base_url), index=0)
            previous = lm.discover_snapshot(endpoint, now=NOW)
            server.server.mode = "malformed"
            no_cache = lm.discover_snapshot(endpoint, now=NOW)
            self.assertEqual(no_cache.effective_state(NOW), "unavailable")
            self.assertEqual(no_cache.error["category"], "malformed_response")
            self.assertNotIn(SECRET, json.dumps(no_cache.as_dict(NOW)))
            stale = lm.discover_snapshot(endpoint, previous=previous, now=NOW + timedelta(seconds=5))
            self.assertEqual(stale.effective_state(NOW + timedelta(seconds=5)), "stale")
            self.assertEqual([model.id for model in stale.models], ["qwen2.5:7b", "llama3.2:3b"])
            self.assertEqual(stale.error["category"], "malformed_response")
            self.assertNotIn(SECRET, json.dumps(stale.as_dict(NOW)))

    def test_changed_endpoint_route_does_not_reuse_old_models(self) -> None:
        previous_endpoint = lm.parse_local_endpoint(_endpoint_doc("http://127.0.0.1:11434"), index=0)
        previous = lm.LocalModelSnapshot(
            endpoint=previous_endpoint,
            models=(lm.LocalModel("m1", "M1", "model-id", None, "unknown", None, "unknown"),),
            checked_at="2026-12-02T00:00:00Z",
            last_success_at="2026-12-02T00:00:00Z",
        )
        with LoopbackServer("http_error") as server:
            endpoint = lm.parse_local_endpoint(_endpoint_doc(server.base_url), index=0)
            snapshot = lm.discover_snapshot(endpoint, previous=previous, now=NOW)
            self.assertEqual(snapshot.models, ())
            self.assertEqual(snapshot.effective_state(NOW), "unavailable")

    def test_timeout_and_http_error_are_categorized(self) -> None:
        with LoopbackServer("timeout") as server:
            endpoint = lm.parse_local_endpoint(
                _endpoint_doc(server.base_url, timeoutMs=50), index=0
            )
            snapshot = lm.discover_snapshot(endpoint, now=NOW)
            self.assertEqual(snapshot.error["category"], "timeout")
        with LoopbackServer("http_error") as server:
            endpoint = lm.parse_local_endpoint(_endpoint_doc(server.base_url), index=0)
            snapshot = lm.discover_snapshot(endpoint, now=NOW)
            self.assertEqual(snapshot.error["category"], "provider_unavailable")
            self.assertEqual(snapshot.error["status"], 503)
            self.assertNotIn(SECRET, json.dumps(snapshot.as_dict(NOW)))

    def test_ttl_marks_result_stale_without_network(self) -> None:
        with LoopbackServer("available") as server:
            endpoint = lm.parse_local_endpoint(
                _endpoint_doc(server.base_url, staleAfterSeconds=1), index=0
            )
            snapshot = lm.discover_snapshot(endpoint, now=NOW)
            self.assertEqual(snapshot.effective_state(NOW), "fresh")
            self.assertEqual(snapshot.effective_state(NOW + timedelta(seconds=2)), "stale")
            payload = snapshot.as_dict(NOW + timedelta(seconds=2))
            self.assertEqual(payload["state"], "stale")
            self.assertEqual(payload["health"]["category"], "stale_result")


class SelectionTests(unittest.TestCase):
    def _service(self, server: LoopbackServer, **endpoint_overrides) -> lm.LocalModelService:
        endpoint = lm.parse_local_endpoint(
            _endpoint_doc(server.base_url, **endpoint_overrides), index=0
        )
        return lm.LocalModelService([endpoint])

    def test_exact_selection_and_no_fuzzy_or_fallback(self) -> None:
        with LoopbackServer("available") as server:
            service = self._service(server)
            service.discover(now=NOW)
            selected = service.select("local-a", "qwen2.5:7b", now=NOW)
            self.assertEqual(selected["selection"]["modelId"], "qwen2.5:7b")
            self.assertEqual(selected["snapshotState"], "fresh")
            self.assertEqual(selected["health"]["state"], "unknown")
            self.assertEqual(selected["health"]["category"], "unobserved")
            self.assertIsNone(selected["selection"]["price"])
            self.assertEqual(selected["selection"]["priceSource"], "unknown")
            self.assertEqual(selected["invocation"]["protocol"], "openai-chat")
            self.assertEqual(selected["invocation"]["modelId"], "qwen2.5:7b")
            self.assertEqual(selected["invocation"]["authentication"], "none")
            for wrong in ("qwen2.5", "QWEN2.5:7B", "llama3.2"):
                with self.subTest(model=wrong):
                    with self.assertRaises(lm.LocalModelError) as caught:
                        service.select("local-a", wrong, now=NOW)
                    self.assertEqual(caught.exception.code, "LOCAL_MODEL_NOT_FOUND")
                    self.assertIn("qwen2.5:7b", caught.exception.available_models)
            self.assertNotIn(SECRET, json.dumps(selected))

    def test_selection_requires_discovery_or_unavailable_snapshot(self) -> None:
        with LoopbackServer("available") as server:
            service = self._service(server)
            with self.assertRaises(lm.LocalModelError) as caught:
                service.select("local-a", "qwen2.5:7b", now=NOW)
            self.assertEqual(caught.exception.code, "LOCAL_DISCOVERY_REQUIRED")
        with LoopbackServer("http_error") as server:
            service = self._service(server)
            service.discover(now=NOW)
            with self.assertRaises(lm.LocalModelError) as caught:
                service.select("local-a", "qwen2.5:7b", now=NOW)
            self.assertEqual(caught.exception.code, "LOCAL_DISCOVERY_UNAVAILABLE")

    def test_stale_snapshot_still_selects_exact_model_but_reports_stale(self) -> None:
        with LoopbackServer("available") as server:
            service = self._service(server, staleAfterSeconds=1)
            service.discover(now=NOW)
            selected = service.select("local-a", "qwen2.5:7b", now=NOW + timedelta(seconds=5))
            self.assertEqual(selected["snapshotState"], "stale")
            self.assertTrue(selected["stale"])
            self.assertEqual(selected["selection"]["modelId"], "qwen2.5:7b")


class SnapshotTests(unittest.TestCase):
    def test_snapshot_roundtrip_supports_offline_selection(self) -> None:
        with LoopbackServer("available") as server:
            endpoint = lm.parse_local_endpoint(_endpoint_doc(server.base_url), index=0)
            snapshot = lm.discover_snapshot(endpoint, now=NOW)
            payload = lm.LocalModelService([endpoint]).snapshot_payload([snapshot], now=NOW)
        restored = lm.snapshots_from_document(payload, [endpoint])
        service = lm.LocalModelService([endpoint], snapshots=restored)
        selected = service.select("local-a", "qwen2.5:7b", now=NOW)
        self.assertEqual(selected["selection"]["modelId"], "qwen2.5:7b")

    def test_snapshot_endpoint_binding_is_exact(self) -> None:
        endpoint_a = lm.parse_local_endpoint(_endpoint_doc("http://127.0.0.1:11434"), index=0)
        endpoint_b = lm.parse_local_endpoint(_endpoint_doc("http://127.0.0.1:11435"), index=0)
        snapshot = lm.LocalModelSnapshot(
            endpoint=endpoint_a,
            models=(lm.LocalModel("m1", "M1", "model-id", None, "unknown", None, "unknown"),),
            checked_at="2026-12-02T00:00:00Z",
            last_success_at="2026-12-02T00:00:00Z",
        )
        service = lm.LocalModelService([endpoint_b], snapshots={})
        with self.assertRaises(lm.LocalModelError) as caught:
            service.select("local-a", "m1", snapshot=snapshot, now=NOW)
        self.assertEqual(caught.exception.code, "LOCAL_SNAPSHOT_ROUTE_MISMATCH")
        self.assertEqual(caught.exception.category, "selection_invalid")

    def test_snapshot_input_redacts_errors_and_drops_untrusted_warnings(self) -> None:
        endpoint = lm.parse_local_endpoint(_endpoint_doc("http://127.0.0.1:11434"), index=0)
        document = {
            "schemaVersion": 1,
            "snapshots": [
                {
                    "endpointId": "local-a",
                    "models": [{"modelId": "m1", "name": "Model", "contextWindow": 1024}],
                    "checkedAt": "not-a-time " + SECRET,
                    "lastSuccessAt": "not-a-time " + SECRET,
                    "error": {
                        "code": "RAW",
                        "category": "timeout",
                        "description": "supplier said " + SECRET,
                        "status": 999,
                    },
                    "warnings": [{"code": "raw", "message": SECRET, "severity": "warning"}],
                }
            ],
        }
        snapshots = lm.snapshots_from_document(document, [endpoint])
        snapshot = snapshots["local-a"]
        self.assertIsNone(snapshot.checked_at)
        self.assertIsNone(snapshot.last_success_at)
        self.assertEqual(snapshot.error["category"], "timeout")
        self.assertEqual(snapshot.error["description"], lm.LOCAL_HEALTH_DESCRIPTIONS["timeout"])
        self.assertIsNone(snapshot.error["status"])
        self.assertEqual(snapshot.warnings, ())
        self.assertNotIn(SECRET, json.dumps(snapshot.as_dict(NOW)))


class SnapshotPersistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory(prefix="local-atomic-", dir=_tempdir())
        self.root = Path(self._dir.name)

    def tearDown(self) -> None:
        self._dir.cleanup()

    def test_atomic_write_replaces_without_temporary_and_failure_keeps_old(self) -> None:
        path = self.root / "snapshot.json"
        old = {"schemaVersion": 1, "snapshots": [], "marker": "old"}
        lm.write_private_json_atomic(path, old)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(path.read_text()), old)
        self.assertEqual(list(self.root.glob(f".{path.name}.*.tmp")), [])

        def interrupted(src, dst):
            raise OSError("simulated interruption before replace")

        with self.assertRaises(OSError):
            lm.write_private_json_atomic(
                path, {"schemaVersion": 1, "snapshots": [], "marker": "new"},
                replace_func=interrupted,
            )
        self.assertEqual(json.loads(path.read_text()), old)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(list(self.root.glob(f".{path.name}.*.tmp")), [])

    def test_snapshot_route_compatibility_and_legacy_entries(self) -> None:
        old_endpoint = lm.parse_local_endpoint(_endpoint_doc("http://127.0.0.1:11434"), index=0)
        new_endpoint = lm.parse_local_endpoint(_endpoint_doc("http://127.0.0.1:11435"), index=0)
        other_endpoint = lm.parse_local_endpoint(
            _endpoint_doc("http://127.0.0.1:1234", id="local-b"), index=1
        )
        document = {
            "schemaVersion": 1,
            "snapshots": [
                {
                    "endpointId": "local-a",
                    "endpoint": {"baseUrl": "http://127.0.0.1:11434", "modelsPath": "/v1/models"},
                    "models": [{"modelId": "old-model"}],
                    "lastSuccessAt": "2026-12-02T00:00:00Z",
                },
                {
                    "endpointId": "local-b",
                    "endpoint": {"baseUrl": "http://127.0.0.1:1234", "modelsPath": "/v1/models"},
                    "models": [{"modelId": "other-model"}],
                    "lastSuccessAt": "2026-12-02T00:00:00Z",
                },
                {
                    "endpointId": "local-c",
                    "models": [{"modelId": "legacy-model"}],
                    "lastSuccessAt": "2026-12-02T00:00:00Z",
                },
            ],
        }
        endpoints = [new_endpoint, other_endpoint]
        snapshots = lm.snapshots_from_document(document, endpoints)
        self.assertEqual(set(snapshots), {"local-b"})
        self.assertEqual([model.id for model in snapshots["local-b"].models], ["other-model"])

    def test_legacy_route_without_endpoint_block_is_accepted(self) -> None:
        endpoint = lm.parse_local_endpoint(_endpoint_doc("http://127.0.0.1:11434"), index=0)
        document = {
            "schemaVersion": 1,
            "snapshots": [
                {
                    "endpointId": "local-a",
                    "models": [{"modelId": "legacy-model"}],
                    "lastSuccessAt": "2026-12-02T00:00:00Z",
                }
            ],
        }
        snapshots = lm.snapshots_from_document(document, [endpoint])
        self.assertEqual([model.id for model in snapshots["local-a"].models], ["legacy-model"])


class PartialRefreshTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory(prefix="local-merge-", dir=_tempdir())
        self.root = Path(self._dir.name)

    def tearDown(self) -> None:
        self._dir.cleanup()

    def test_output_only_failed_refresh_retains_last_success(self) -> None:
        with LoopbackServer("available") as server:
            config = self.root / "local.json"
            config.write_text(json.dumps(_config_doc(_endpoint_doc(server.base_url, id="local-a"))))
            out = self.root / "snapshot.json"
            options = ("discover", "--config", str(config), "--endpoint", "local-a", "--snapshot-out", str(out))
            first = self._cli(*options)
            self.assertEqual(first.returncode, 0, first.stderr)
            known = json.loads(out.read_text())["snapshots"][0]
            server.server.mode = "http_error"
            failed = self._cli(*options)
            self.assertEqual(failed.returncode, 0, failed.stderr)
            stale = json.loads(out.read_text())["snapshots"][0]
            self.assertEqual(stale["state"], "stale")
            self.assertEqual(stale["error"]["status"], 503)
            self.assertEqual(stale["models"], known["models"])
            self.assertEqual(stale["lastSuccessAt"], known["lastSuccessAt"])

    def test_sequential_partial_refresh_keeps_other_endpoint(self) -> None:
        with LoopbackServer("available") as server_a, LoopbackServer("available") as server_b:
            config = self.root / "local.json"
            config.write_text(
                json.dumps(
                    _config_doc(
                        _endpoint_doc(server_a.base_url, id="local-a"),
                        _endpoint_doc(server_b.base_url, id="local-b"),
                    )
                )
            )
            snapshot = self.root / "snapshot.json"
            first = self._cli("discover", "--config", str(config), "--endpoint", "local-a",
                              "--snapshot-out", str(snapshot))
            self.assertEqual(first.returncode, 0, first.stderr)
            second = self._cli("discover", "--config", str(config), "--endpoint", "local-b",
                               "--snapshot-in", str(snapshot), "--snapshot-out", str(snapshot))
            self.assertEqual(second.returncode, 0, second.stderr)
            document = json.loads(snapshot.read_text())
            entries = {entry["endpointId"]: entry for entry in document["snapshots"]}
            self.assertEqual(entries["local-a"]["state"], "fresh")
            self.assertEqual(entries["local-b"]["state"], "fresh")
            self.assertEqual(
                [model["modelId"] for model in entries["local-a"]["models"]],
                ["qwen2.5:7b", "llama3.2:3b"],
            )
            self.assertEqual(
                [model["modelId"] for model in entries["local-b"]["models"]],
                ["qwen2.5:7b", "llama3.2:3b"],
            )

    def test_changed_endpoint_config_isolates_old_models(self) -> None:
        with LoopbackServer("available") as server_a, LoopbackServer("available") as server_b:
            old_config = self.root / "old.json"
            old_config.write_text(
                json.dumps(
                    _config_doc(
                        _endpoint_doc(server_a.base_url, id="local-a"),
                        _endpoint_doc(server_b.base_url, id="local-b"),
                    )
                )
            )
            snapshot = self.root / "snapshot.json"
            self.assertEqual(
                self._cli("discover", "--config", str(old_config), "--snapshot-out", str(snapshot)).returncode,
                0,
            )
            new_config = self.root / "new.json"
            new_config.write_text(
                json.dumps(
                    _config_doc(
                        _endpoint_doc("http://127.0.0.1:11435", id="local-a"),
                        _endpoint_doc(server_b.base_url, id="local-b"),
                    )
                )
            )
            refreshed = self._cli(
                "discover", "--config", str(new_config), "--endpoint", "local-b",
                "--snapshot-in", str(snapshot), "--snapshot-out", str(snapshot),
            )
            self.assertEqual(refreshed.returncode, 0, refreshed.stderr)
            document = json.loads(snapshot.read_text())
            entries = {entry["endpointId"]: entry for entry in document["snapshots"]}
            self.assertEqual(entries["local-a"]["state"], "unknown")
            self.assertEqual(entries["local-a"]["models"], [])
            self.assertEqual(entries["local-b"]["state"], "fresh")

    def test_concurrent_refresh_waits_for_lock_and_keeps_both_entries(self) -> None:
        with LoopbackServer("available") as server_a, LoopbackServer("available") as server_b:
            config = self.root / "local.json"
            config.write_text(
                json.dumps(
                    _config_doc(
                        _endpoint_doc(server_a.base_url, id="local-a"),
                        _endpoint_doc(server_b.base_url, id="local-b"),
                    )
                )
            )
            snapshot = self.root / "snapshot.json"
            self.assertEqual(
                self._cli("discover", "--config", str(config), "--endpoint", "local-a",
                          "--snapshot-out", str(snapshot)).returncode,
                0,
            )
            command = [
                sys.executable, str(CLI), "local", "discover",
                "--config", str(config), "--endpoint", "local-b",
                "--snapshot-in", str(snapshot), "--snapshot-out", str(snapshot),
            ]
            environment = dict(os.environ)
            environment.pop("CINDY_MODEL_CONFIG_DIR", None)
            with lm.snapshot_file_lock(snapshot):
                process = subprocess.Popen(
                    command, cwd=str(ROOT), env=environment,
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, text=True,
                )
                time.sleep(0.4)
                self.assertIsNone(process.poll(), "refresh should wait for the snapshot lock")
            stdout, stderr = process.communicate(timeout=30)
            self.assertEqual(process.returncode, 0, stderr)
            document = json.loads(snapshot.read_text())
            entries = {entry["endpointId"]: entry for entry in document["snapshots"]}
            self.assertEqual(entries["local-a"]["state"], "fresh")
            self.assertEqual(entries["local-b"]["state"], "fresh")

    def _cli(self, *args: str) -> subprocess.CompletedProcess:
        environment = dict(os.environ)
        environment.pop("CINDY_MODEL_CONFIG_DIR", None)
        return subprocess.run(
            [sys.executable, str(CLI), "local", *args],
            cwd=str(ROOT), env=environment, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=60,
        )


class ProbeTests(unittest.TestCase):
    def _service(self, server: LoopbackServer) -> lm.LocalModelService:
        endpoint = lm.parse_local_endpoint(_endpoint_doc(server.base_url, timeoutMs=80), index=0)
        service = lm.LocalModelService([endpoint])
        service.discover(now=NOW)
        return service

    def test_mock_probe_available_and_no_output_copy(self) -> None:
        with LoopbackServer("available") as server:
            service = self._service(server)
            result = service.probe("local-a", "qwen2.5:7b", now=NOW)
            self.assertEqual(result["health"]["state"], "available")
            self.assertEqual(result["health"]["category"], "probe_available")
            self.assertTrue(result["health"]["matchedExpectedText"])
            payload = json.dumps(result)
            self.assertNotIn("LOCAL_OK", payload)
            self.assertNotIn(SECRET, payload)
            posts = [request for request in server.requests if request["method"] == "POST"]
            self.assertEqual(len(posts), 1)
            self.assertEqual(posts[0]["path"], "/v1/chat/completions")
            self.assertNotIn("Authorization", posts[0]["headers"])
            body = json.loads(posts[0]["body"])
            self.assertEqual(body["model"], "qwen2.5:7b")

    def test_probe_requires_exact_ack_and_exact_reported_model(self) -> None:
        for mode, category in (
            ("probe_explanatory", "unexpected_response"),
            ("probe_wrong_model", "model_mismatch"),
            ("probe_nonstring_model", "model_mismatch"),
        ):
            with self.subTest(mode=mode):
                with LoopbackServer(mode) as server:
                    service = self._service(server)
                    with self.assertRaises(lm.LocalModelError) as caught:
                        service.probe("local-a", "qwen2.5:7b", now=NOW)
                    self.assertEqual(caught.exception.code, "LOCAL_PROBE_FAILED")
                    self.assertEqual(caught.exception.category, category)
                    rendered = json.dumps(caught.exception.as_dict())
                    self.assertNotIn(SECRET, rendered)
        for mode in ("probe_correct_model", "probe_model_absent"):
            with self.subTest(mode=mode):
                with LoopbackServer(mode) as server:
                    service = self._service(server)
                    result = service.probe("local-a", "qwen2.5:7b", now=NOW)
                    self.assertEqual(result["health"]["category"], "probe_available")
                    self.assertTrue(result["health"]["matchedExpectedText"])

    def test_probe_wrong_text_malformed_http_and_timeout_are_safe(self) -> None:
        cases = (
            ("probe_wrong", "unexpected_response"),
            ("probe_malformed", "malformed_response"),
            ("probe_500", "provider_unavailable"),
            ("probe_empty", "empty_response"),
            ("probe_timeout", "timeout"),
        )
        for mode, category in cases:
            with self.subTest(mode=mode):
                with LoopbackServer(mode) as server:
                    service = self._service(server)
                    with self.assertRaises(lm.LocalModelError) as caught:
                        service.probe("local-a", "qwen2.5:7b", now=NOW)
                    self.assertEqual(caught.exception.code, "LOCAL_PROBE_FAILED")
                    self.assertEqual(caught.exception.category, category)
                    rendered = json.dumps(caught.exception.as_dict())
                    self.assertNotIn(SECRET, rendered)
                    self.assertNotIn("diagnostic", rendered)

    def test_probe_requires_exact_discovered_model(self) -> None:
        with LoopbackServer("available") as server:
            service = self._service(server)
            with self.assertRaises(lm.LocalModelError) as caught:
                service.probe("local-a", "qwen2.5", now=NOW)
            self.assertEqual(caught.exception.category, "model_not_found")


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory(prefix="local-cli-", dir=_tempdir())
        self.root = Path(self._dir.name)

    def tearDown(self) -> None:
        self._dir.cleanup()

    def _write_config(self, base_url: str, **overrides) -> Path:
        path = self.root / "local.json"
        path.write_text(json.dumps(_config_doc(_endpoint_doc(base_url, **overrides))))
        return path

    def _run(self, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
        base_env = dict(os.environ)
        base_env.pop("CINDY_MODEL_CONFIG_DIR", None)
        if env:
            base_env.update(env)
        return subprocess.run(
            [sys.executable, str(CLI), "local", *args],
            cwd=str(ROOT),
            env=base_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_cli_discover_and_offline_select(self) -> None:
        with LoopbackServer("available") as server:
            config = self._write_config(server.base_url)
            snapshot_path = self.root / "snapshot.json"
            discovered = self._run(
                "discover", "--config", str(config), "--snapshot-out", str(snapshot_path),
                env={"ANTHROPIC_AUTH_TOKEN": SECRET},
            )
            self.assertEqual(discovered.returncode, 0, discovered.stderr)
            payload = json.loads(discovered.stdout)
            self.assertEqual(payload["snapshots"][0]["state"], "fresh")
            self.assertEqual(
                [model["modelId"] for model in payload["snapshots"][0]["models"]],
                ["qwen2.5:7b", "llama3.2:3b"],
            )
            self.assertNotIn(SECRET, discovered.stdout + discovered.stderr)
            self.assertEqual(os.stat(snapshot_path).st_mode & 0o777, 0o600)
        selected = self._run(
            "select", "--config", str(config), "--endpoint", "local-a",
            "--model", "qwen2.5:7b", "--snapshot-in", str(snapshot_path),
        )
        self.assertEqual(selected.returncode, 0, selected.stderr)
        result = json.loads(selected.stdout)
        self.assertEqual(result["selection"]["modelId"], "qwen2.5:7b")
        self.assertNotIn(SECRET, selected.stdout + selected.stderr)

    def test_cli_exact_selection_error_is_safe(self) -> None:
        with LoopbackServer("available") as server:
            config = self._write_config(server.base_url)
            snapshot_path = self.root / "snapshot.json"
            self.assertEqual(
                self._run(
                    "discover", "--config", str(config), "--snapshot-out", str(snapshot_path)
                ).returncode,
                0,
            )
        missing = self._run(
            "select", "--config", str(config), "--endpoint", "local-a",
            "--model", "qwen2.5", "--snapshot-in", str(snapshot_path),
        )
        self.assertEqual(missing.returncode, 2)
        error = json.loads(missing.stderr)["error"]
        self.assertEqual(error["code"], "LOCAL_MODEL_NOT_FOUND")
        self.assertEqual(error["category"], "model_not_found")
        self.assertIn("qwen2.5:7b", error["availableModels"])
        self.assertNotIn(SECRET, missing.stderr)

    def test_cli_malformed_endpoint_is_a_snapshot_state(self) -> None:
        with LoopbackServer("malformed") as server:
            config = self._write_config(server.base_url)
            result = self._run("discover", "--config", str(config))
            self.assertEqual(result.returncode, 0, result.stderr)
            snapshot = json.loads(result.stdout)["snapshots"][0]
            self.assertEqual(snapshot["state"], "unavailable")
            self.assertEqual(snapshot["error"]["category"], "malformed_response")
            self.assertNotIn(SECRET, result.stdout + result.stderr)

    def test_cli_config_rejection_and_probe(self) -> None:
        bad = self.root / "bad.json"
        bad.write_text(json.dumps(_config_doc(_endpoint_doc("http://192.168.1.5:11434"))))
        rejected = self._run("discover", "--config", str(bad))
        self.assertEqual(rejected.returncode, 2)
        self.assertEqual(json.loads(rejected.stderr)["error"]["category"], "config_invalid")
        with LoopbackServer("available") as server:
            config = self._write_config(server.base_url)
            snapshot_path = self.root / "snapshot.json"
            self.assertEqual(
                self._run(
                    "discover", "--config", str(config), "--snapshot-out", str(snapshot_path)
                ).returncode,
                0,
            )
            probe = self._run(
                "probe", "--config", str(config), "--endpoint", "local-a",
                "--model", "qwen2.5:7b", "--snapshot-in", str(snapshot_path),
            )
            self.assertEqual(probe.returncode, 0, probe.stderr)
            health = json.loads(probe.stdout)["health"]
            self.assertEqual(health["category"], "probe_available")
            self.assertNotIn(SECRET, probe.stdout + probe.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
