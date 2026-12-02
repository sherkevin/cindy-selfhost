"""Fast contract checks for the persistent preview runner.

These run without a model or network. They cover operator config validation,
receipt sanitization, the example config and the offline ``--check`` path.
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

SELFHOST = Path(__file__).resolve().parents[2]
RUNNER = SELFHOST / "runner"
for _part in ("runner", "chat"):
    _path = str(SELFHOST / _part)
    if _path not in sys.path:
        sys.path.insert(0, _path)

import preview_agent as preview  # noqa: E402

MODEL = "tencent-cloud/deepseek-v4.1-flash-1017[1m]"
PYTHON = sys.executable


def write_private(path, text):
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return path


def valid_config(root, model=MODEL):
    settings = write_private(
        root / "settings.json",
        json.dumps(
            {
                "model": model,
                "env": {
                    "ANTHROPIC_BASE_URL": "http://127.0.0.1:1",
                    "ANTHROPIC_AUTH_TOKEN": "local-test-only",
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
    def test_accepts_a_complete_operator_config(self):
        with tempfile.TemporaryDirectory() as root:
            config = valid_config(Path(root))
            self.assertIs(preview.validate_config(config), config)

    def test_rejects_reserved_keys(self):
        with tempfile.TemporaryDirectory() as root:
            config = valid_config(Path(root))
            config["_guard_key"] = "x"
            with self.assertRaises(ValueError):
                preview.validate_config(config)

    def test_rejects_missing_fields(self):
        with tempfile.TemporaryDirectory() as root:
            config = valid_config(Path(root))
            del config["role"]
            with self.assertRaises(ValueError):
                preview.validate_config(config)

    def test_rejects_a_non_uuid_actor(self):
        with tempfile.TemporaryDirectory() as root:
            config = valid_config(Path(root))
            config["actor_id"] = "not-a-uuid"
            with self.assertRaises(ValueError):
                preview.validate_config(config)

    def test_rejects_a_model_that_differs_from_the_private_reference(self):
        with tempfile.TemporaryDirectory() as root:
            config = valid_config(Path(root), model=MODEL)
            config["model"] = "another-model"
            with self.assertRaises(ValueError):
                preview.validate_config(config)

    def test_rejects_a_duplicate_member_actor(self):
        with tempfile.TemporaryDirectory() as root:
            config = valid_config(Path(root))
            config["members"] = {"Review engineer": config["actor_id"], "Lead": config["actor_id"]}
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
        cleaned = preview.sanitize_event(event, "Implementation engineer")
        self.assertEqual(cleaned["role"], "Implementation engineer")
        self.assertEqual(cleaned["status"], "completed")
        self.assertEqual(cleaned["nativeElapsedSeconds"], 1.25)
        self.assertEqual(cleaned["heartbeatCount"], 2)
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


class CommandLine(unittest.TestCase):
    def test_example_config_is_valid_json_with_required_fields(self):
        result = subprocess.run(
            [PYTHON, str(RUNNER / "preview_agent.py"), "--example-config"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        document = json.loads(result.stdout)
        for key in preview.REQUIRED:
            self.assertIn(key, document)

    def test_check_validates_without_claiming_work(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            config = valid_config(folder)
            config_file = write_private(
                folder / "runner.json", json.dumps(config)
            )
            token_file = write_private(
                folder / "token", "rnr_" + "a" * 48
            )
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
                env={**os.environ, "PYTHONUNBUFFERED": "1"},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            document = json.loads(result.stdout)
            self.assertEqual(document["status"], "ready")
            self.assertEqual(document["model"], MODEL)
            self.assertFalse(document["projectFiles"])


if __name__ == "__main__":
    unittest.main()
