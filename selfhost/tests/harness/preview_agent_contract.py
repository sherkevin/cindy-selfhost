"""Fast contract checks for the preview operator entrypoint.

These run without a model or network. They cover the deterministic leader,
the sanitized snapshot verifier, private file layout and project provisioning
so a regression is visible before the real native acceptance runs.
"""

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SELFHOST = Path(__file__).resolve().parents[2]
for _part in ("runner", "chat"):
    _path = str(SELFHOST / _part)
    if _path not in sys.path:
        sys.path.insert(0, _path)

import preview_agent as preview  # noqa: E402
from store import Store  # noqa: E402
from supervisor import Supervisor  # noqa: E402


def current_task(text):
    return "OPERATOR_POLICY\npolicy\nRECENT_HISTORY\n[]\nCURRENT_TASK\n" + json.dumps(
        {"authorId": "actor", "text": text}
    )


def snapshot(files, *, passed=True):
    return {
        "files": [
            {
                "name": name,
                "text": text,
                "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "revision": 1,
            }
            for name, text in files.items()
        ],
        "receipts": [
            {"action": "check_delivery", "result": {"passed": passed, "checks": []}}
        ],
    }


class LeadFixture(unittest.TestCase):
    def test_recruit_echoes_payload_and_template_key(self):
        reply = json.loads(
            preview.LeadFixture.reply(
                [current_task("RECRUIT engineering: build the preview board")]
            )
        )
        self.assertEqual(
            reply,
            {
                "text": "build the preview board",
                "mentions": [],
                "recruitTemplates": ["engineering"],
            },
        )

    def test_non_recruit_task_is_only_acknowledged(self):
        reply = json.loads(
            preview.LeadFixture.reply([current_task("something unrelated")])
        )
        self.assertEqual(reply, {"text": "LEAD_ACK", "mentions": []})


class SnapshotVerifier(unittest.TestCase):
    def test_accepts_matching_bytes_and_passing_check(self):
        files = {
            "index.html": "<!doctype html><h1>Preview Board</h1>",
            "theme.css": "@media (max-width: 40rem) { body { } }",
            "status.json": '{"state": "PREVIEW_READY"}',
            "notes.md": "Handoff",
        }
        result, check = preview.verify_snapshot(
            snapshot(files), preview.PREVIEW_MANIFEST
        )
        self.assertEqual(set(result), set(files))
        self.assertTrue(check["passed"])

    def test_rejects_a_hash_mismatch(self):
        files = {name: "value" for name in preview.PREVIEW_MANIFEST["files"]}
        data = snapshot(files)
        data["files"][0]["text"] = "tampered"
        with self.assertRaises(AssertionError):
            preview.verify_snapshot(data, preview.PREVIEW_MANIFEST)

    def test_rejects_a_missing_file(self):
        files = {name: "value" for name in preview.PREVIEW_MANIFEST["files"][1:]}
        with self.assertRaises(AssertionError):
            preview.verify_snapshot(snapshot(files), preview.PREVIEW_MANIFEST)

    def test_rejects_a_failing_final_check(self):
        files = {name: "value" for name in preview.PREVIEW_MANIFEST["files"]}
        with self.assertRaises(AssertionError):
            preview.verify_snapshot(
                snapshot(files, passed=False), preview.PREVIEW_MANIFEST
            )


class Provisioning(unittest.TestCase):
    def test_provisions_scoped_project_room_and_delivery(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            store = Store(folder / "preview.sqlite")
            try:
                settings = folder / "settings.json"
                settings.write_text("{}", encoding="utf-8")
                settings.chmod(0o600)
                provisioned = preview.provision(
                    store,
                    owner_name="Owner",
                    project_name="Preview",
                    leader_role="Preview lead",
                    template_key="engineering",
                    template_role="Implementation engineer",
                    harness="claude",
                    binary=Path("/bin/true"),
                    leader_binary=Path("/bin/true"),
                    model="approved-model",
                    settings_file=settings,
                )
                project = provisioned["project"]
                self.assertTrue(
                    store.db.execute(
                        "SELECT 1 FROM control_projects WHERE id=?", (project,)
                    ).fetchone()
                )
                self.assertTrue(
                    store.db.execute(
                        "SELECT 1 FROM control_bots WHERE project=? AND bot=?",
                        (project, provisioned["leader"]),
                    ).fetchone()
                )
                self.assertTrue(
                    store.db.execute(
                        "SELECT 1 FROM control_grants WHERE project=? AND role='manager'",
                        (project,),
                    ).fetchone()
                )
                self.assertTrue(
                    store.db.execute(
                        "SELECT 1 FROM runner_grants WHERE project=? AND bot=?",
                        (project, provisioned["leader"]),
                    ).fetchone()
                )
                template = store.db.execute(
                    "SELECT * FROM recruit_templates WHERE project=? AND key=?",
                    (project, "engineering"),
                ).fetchone()
                self.assertEqual(
                    (template["role"], template["harness"]),
                    ("Implementation engineer", "claude"),
                )
                supervisor = Supervisor(store)
                with store.transaction(True):
                    room = supervisor.create_room(
                        supervisor.project(project),
                        {
                            "name": "Delivery",
                            "memberIds": [provisioned["leader"]],
                            "leaderId": provisioned["leader"],
                        },
                    )["roomId"]
                preview.configure_room_delivery(
                    store,
                    project,
                    room,
                    folder / "delivery",
                    preview.PREVIEW_MANIFEST,
                )
                self.assertTrue(
                    store.db.execute(
                        "SELECT 1 FROM delivery_rooms WHERE room=?", (room,)
                    ).fetchone()
                )
                self.assertEqual(
                    (folder / "delivery").stat().st_mode & 0o777, 0o700
                )
            finally:
                store.db.close()

    def test_operator_settings_are_absolute_and_private(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            environment = {
                "ANTHROPIC_BASE_URL": "http://127.0.0.1:1",
                "ANTHROPIC_AUTH_TOKEN": "local-test-token",
            }
            with mock.patch.dict(os.environ, environment, clear=False):
                path = preview.operator_settings(folder, "approved-model")
            self.assertTrue(path.is_absolute())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            document = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(document["model"], "approved-model")
            self.assertNotIn("local-test-token", str(document.get("model")))


if __name__ == "__main__":
    unittest.main()
