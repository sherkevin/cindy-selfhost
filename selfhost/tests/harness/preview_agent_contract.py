"""Fast contract checks for the persistent preview runner.

These run without a model or network. They cover operator config validation
(environment reference and settings-file compatibility), receipt sanitization,
device labels, the offline ``--check`` path and the stopped-lease cancellation
path.
"""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest import mock

SELFHOST = Path(__file__).resolve().parents[2]
RUNNER = SELFHOST / "runner"
for _part in ("runner", "chat"):
    _path = str(SELFHOST / _part)
    if _path not in sys.path:
        sys.path.insert(0, _path)

import preview_agent as preview  # noqa: E402

MODEL = "tencent-cloud/deepseek-v4.1-flash-1017[1m]"
PYTHON = sys.executable
ENVIRONMENT = {
    "ANTHROPIC_BASE_URL": "http://127.0.0.1:1",
    "ANTHROPIC_AUTH_TOKEN": "local-test-only",
}


def write_private(path, text):
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return path


def environment_config(model=MODEL):
    return {
        "base_url": "http://127.0.0.1:3018",
        "actor_id": str(uuid.uuid4()),
        "role": "Implementation engineer",
        "device": "linux-a",
        "harness": "claude",
        "binary": "/bin/true",
        "model": model,
        "model_env": True,
        "instructions": "Follow CURRENT_TASK exactly.",
        "members": {},
        "project_files": False,
    }


def settings_config(root, model=MODEL):
    settings = write_private(
        root / "settings.json",
        json.dumps(
            {
                "model": model,
                "env": {
                    "ANTHROPIC_BASE_URL": ENVIRONMENT["ANTHROPIC_BASE_URL"],
                    "ANTHROPIC_AUTH_TOKEN": ENVIRONMENT["ANTHROPIC_AUTH_TOKEN"],
                },
            }
        ),
    )
    return {
        "base_url": "http://127.0.0.1:3018",
        "actor_id": str(uuid.uuid4()),
        "role": "Implementation engineer",
        "harness": "claude",
        "binary": "/bin/true",
        "model": model,
        "settings_file": str(settings),
        "members": {},
        "project_files": False,
    }


class ConfigValidation(unittest.TestCase):
    def test_environment_reference_reads_no_file(self):
        with tempfile.TemporaryDirectory() as root:
            with mock.patch.dict(os.environ, ENVIRONMENT, clear=False):
                config = environment_config()
                self.assertIs(preview.validate_config(config), config)
                self.assertFalse((Path(root) / "settings.json").exists())

    def test_environment_reference_requires_the_operator_environment(self):
        with tempfile.TemporaryDirectory():
            config = environment_config()
            with mock.patch.dict(os.environ, {}, clear=True):
                with self.assertRaises(ValueError):
                    preview.validate_config(config)

    def test_provisioning_check_defers_only_environment_resolution(self):
        config = environment_config()
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIs(preview.validate_config(config, defer_model_environment=True), config)
            with self.assertRaises(ValueError):
                preview.validate_config(config)
            config["model_env"] = "inherit"
            with self.assertRaises(ValueError):
                preview.validate_config(config, defer_model_environment=True)

    def test_explicit_environment_names(self):
        with tempfile.TemporaryDirectory():
            with mock.patch.dict(
                os.environ,
                {
                    "PREVIEW_GATEWAY_URL": "http://127.0.0.1:2",
                    "PREVIEW_GATEWAY_TOKEN": "local-test-only",
                },
                clear=True,
            ):
                config = environment_config()
                config["model_env"] = {
                    "base_url": "PREVIEW_GATEWAY_URL",
                    "token": "PREVIEW_GATEWAY_TOKEN",
                }
                self.assertIs(preview.validate_config(config), config)

    def test_settings_file_compatibility(self):
        with tempfile.TemporaryDirectory() as root:
            config = settings_config(Path(root))
            self.assertIs(preview.validate_config(config), config)

    def test_rejects_both_model_sources(self):
        with tempfile.TemporaryDirectory() as root:
            with mock.patch.dict(os.environ, ENVIRONMENT, clear=False):
                config = settings_config(Path(root))
                config["model_env"] = True
                with self.assertRaises(ValueError):
                    preview.validate_config(config)

    def test_rejects_reserved_keys(self):
        with tempfile.TemporaryDirectory():
            with mock.patch.dict(os.environ, ENVIRONMENT, clear=False):
                config = environment_config()
                config["_guard_key"] = "x"
                with self.assertRaises(ValueError):
                    preview.validate_config(config)

    def test_rejects_missing_fields(self):
        with tempfile.TemporaryDirectory():
            with mock.patch.dict(os.environ, ENVIRONMENT, clear=False):
                config = environment_config()
                del config["role"]
                with self.assertRaises(ValueError):
                    preview.validate_config(config)

    def test_rejects_a_non_uuid_actor(self):
        with tempfile.TemporaryDirectory():
            with mock.patch.dict(os.environ, ENVIRONMENT, clear=False):
                config = environment_config()
                config["actor_id"] = "not-a-uuid"
                with self.assertRaises(ValueError):
                    preview.validate_config(config)

    def test_rejects_a_bad_device_label(self):
        with tempfile.TemporaryDirectory():
            with mock.patch.dict(os.environ, ENVIRONMENT, clear=False):
                config = environment_config()
                config["device"] = "../escape"
                with self.assertRaises(ValueError):
                    preview.validate_config(config)

    def test_rejects_a_model_that_differs_from_the_private_reference(self):
        with tempfile.TemporaryDirectory() as root:
            config = settings_config(Path(root), model=MODEL)
            config["model"] = "another-model"
            with self.assertRaises(ValueError):
                preview.validate_config(config)

    def test_rejects_a_duplicate_member_actor(self):
        with tempfile.TemporaryDirectory():
            with mock.patch.dict(os.environ, ENVIRONMENT, clear=False):
                config = environment_config()
                config["members"] = {
                    "Review engineer": config["actor_id"],
                    "Lead": config["actor_id"],
                }
                with self.assertRaises(ValueError):
                    preview.validate_config(config)


class ReceiptSanitization(unittest.TestCase):
    def test_replaces_session_job_and_room_identifiers(self):
        event = {
            "status": "completed",
            "jobId": "job-1",
            "roomId": "room-1",
            "nativeSessionId": "session-1",
            "nativeElapsedSeconds": 1.25,
            "heartbeatCount": 2,
        }
        cleaned = preview.sanitize_event(event, "Implementation engineer", "linux-a")
        self.assertEqual(cleaned["role"], "Implementation engineer")
        self.assertEqual(cleaned["device"], "linux-a")
        self.assertEqual(cleaned["status"], "completed")
        self.assertEqual(cleaned["nativeElapsedSeconds"], 1.25)
        self.assertEqual(
            cleaned["sessionHash"], hashlib.sha256(b"session-1").hexdigest()
        )
        self.assertEqual(
            cleaned["jobHash"], hashlib.sha256(b"job-1").hexdigest()[:16]
        )
        self.assertEqual(
            cleaned["roomHash"], hashlib.sha256(b"room-1").hexdigest()[:16]
        )
        for raw in ("session-1", "job-1", "room-1"):
            self.assertNotIn(raw, json.dumps(cleaned))

    def test_none_session_stays_none(self):
        cleaned = preview.sanitize_event({"nativeSessionId": None}, "Role")
        self.assertIsNone(cleaned["sessionHash"])


class StoppedLease(unittest.TestCase):
    def test_cancels_without_a_model_turn_and_reports_sanitized(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            state = folder / "state"
            state.mkdir(mode=0o700)
            config = environment_config()
            receipt = folder / "receipt.jsonl"
            worker = preview.PreviewWorker(
                config, state, "rnr_" + "a" * 48, receipt
            )
            try:
                job_id, room, message = (
                    str(uuid.uuid4()),
                    str(uuid.uuid4()),
                    str(uuid.uuid4()),
                )
                execution = {
                    "id": job_id,
                    "conversation_id": room,
                    "source_message_id": message,
                    "bot_id": config["actor_id"],
                    "epoch": 1,
                }
                context = {
                    "execution": execution,
                    "room": {"id": room},
                    "members": [
                        {
                            "id": config["actor_id"],
                            "kind": "bot",
                            "name": config["role"],
                        }
                    ],
                    "message": {
                        "id": message,
                        "authorId": str(uuid.uuid4()),
                        "content": [{"type": "text", "text": "do the task"}],
                    },
                    "history": [],
                }
                calls = []

                class FakeApi:
                    def request(self, method, route, payload=None):
                        calls.append((method, route, payload))
                        if route == "claim":
                            return {"execution": execution}
                        if method == "GET":
                            return context
                        if payload["action"] == "heartbeat":
                            raise preview.ApiError(409, "STALE_EXECUTOR")
                        return {}

                worker.api = FakeApi()
                self.assertTrue(worker.once())
                actions = [
                    payload["action"]
                    for method, _route, payload in calls
                    if method == "POST"
                    and isinstance(payload, dict)
                    and "action" in payload
                ]
                self.assertIn("heartbeat", actions)
                self.assertIn("cancel", actions)
                self.assertNotIn("complete", actions)
                events = [
                    json.loads(line)
                    for line in receipt.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ]
                self.assertEqual(events[-1]["status"], "cancelled")
                self.assertEqual(events[-1]["role"], config["role"])
                self.assertEqual(events[-1]["device"], "linux-a")
                self.assertNotIn(job_id, receipt.read_text(encoding="utf-8"))
            finally:
                worker.db.close()


class CommandLine(unittest.TestCase):
    def test_example_config_is_valid_json_with_required_fields(self):
        result = subprocess.run(
            [PYTHON, str(RUNNER / "preview_agent.py"), "--example-config"],
            capture_output=True,
            text=True,
            timeout=30,
            env={**os.environ, **ENVIRONMENT},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        document = json.loads(result.stdout)
        for key in preview.REQUIRED:
            self.assertIn(key, document)
        self.assertTrue(document["model_env"])

    def test_check_validates_environment_mode_without_claiming_work(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            config = environment_config()
            config_file = write_private(folder / "runner.json", json.dumps(config))
            token_file = write_private(folder / "token", "rnr_" + "a" * 48)
            state = folder / "state"
            state.mkdir(mode=0o700)
            result = subprocess.run(
                [
                    PYTHON,
                    str(RUNNER / "preview_agent.py"),
                    "--config",
                    str(config_file),
                    "--token-file",
                    str(token_file),
                    "--state",
                    str(state),
                    "--check",
                ],
                capture_output=True,
                text=True,
                timeout=30,
                env={**os.environ, **ENVIRONMENT, "PYTHONUNBUFFERED": "1"},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            document = json.loads(result.stdout)
            self.assertEqual(document["status"], "ready")
            self.assertEqual(document["model"], MODEL)
            self.assertEqual(document["modelConfig"], "environment")
            self.assertEqual(document["device"], "linux-a")
            self.assertFalse(document["projectFiles"])
            self.assertNotIn(ENVIRONMENT["ANTHROPIC_AUTH_TOKEN"], result.stdout)

    def test_check_keeps_settings_file_compatibility(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            config = settings_config(folder)
            config_file = write_private(folder / "runner.json", json.dumps(config))
            token_file = write_private(folder / "token", "rnr_" + "a" * 48)
            state = folder / "state"
            state.mkdir(mode=0o700)
            result = subprocess.run(
                [
                    PYTHON,
                    str(RUNNER / "preview_agent.py"),
                    "--config",
                    str(config_file),
                    "--token-file",
                    str(token_file),
                    "--state",
                    str(state),
                    "--check",
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            document = json.loads(result.stdout)
            self.assertEqual(document["modelConfig"], "settings-file")
            self.assertNotIn(ENVIRONMENT["ANTHROPIC_AUTH_TOKEN"], result.stdout)


if __name__ == "__main__":
    unittest.main()
