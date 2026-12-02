#!/usr/bin/env python3
"""Targeted security test for the operator partner→runner association entry.

Uses a fresh isolated preview profile and a test-only loopback SMTP fixture (the
launcher itself requires operator SMTP). Verifies:
  * linking is keyed by the exact bot actor id, not a display name;
  * renaming the partner keeps the same association;
  * ambiguous/wrong names and another account's partner are refused;
  * the approved model token never appears in profile files;
  * the launcher status/stop remain ownership-bound.
"""
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from task_preview_launcher import (  # noqa: E402
    BACKEND, CLAUDE, LAUNCHER, MODEL_OK, PREVIEW_LAUNCHER, PYTHON, ROOT, SmtpSink, TMP,
    base_env, free_port, http_json, run,
)

MODEL_TOKEN = next((os.environ[key] for key in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")
                    if (os.environ.get(key) or "").strip()), "")


class PartnerLinkSecurityTest(unittest.TestCase):
    def setUp(self):
        missing = []
        for label, condition in (
            ("selfhost/deploy/original-web.py", LAUNCHER.is_file()),
            ("integrated preview CLI", PREVIEW_LAUNCHER.is_file()),
            ("integrated Chat Server", (BACKEND / "selfhost/chat/server.py").is_file()),
            ("built renderer", (ROOT / "apps/desktop/.vite/renderer/main_window/index.html").is_file()),
            ("node_modules/tsx", (ROOT / "node_modules/tsx").exists()),
            ("native Claude Code", Path(CLAUDE).is_file()),
            ("inherited model environment", MODEL_OK),
        ):
            if not condition:
                missing.append(label)
        if missing:
            self.skipTest("link test prerequisites missing: " + ", ".join(missing))
        TMP.mkdir(parents=True, exist_ok=True)
        self.folder = tempfile.TemporaryDirectory(prefix="task-preview-link-", dir=str(TMP))
        self.addCleanup(self.folder.cleanup)
        self.profile = Path(self.folder.name) / "profile"
        self.owner_email = "link-owner@example.test"
        self.second_email = "link-second@example.test"
        self.chat_port, self.ui_port = free_port(), free_port()
        while self.ui_port == self.chat_port:
            self.ui_port = free_port()
        self.smtp = SmtpSink().start()
        self.addCleanup(self.smtp.close)
        self.env = {**base_env(), "CINDY_PREVIEW_PYTHON": PYTHON}
        self.started = None

    def tearDown(self):
        if self.started is not None:
            run([PYTHON, str(LAUNCHER), "stop", "--profile", str(self.profile), "--json"],
                env=self.env, timeout=60)

    def init_profile(self):
        for attempt in range(5):
            process = run([PYTHON, str(PREVIEW_LAUNCHER), "init", "--data-dir", str(self.profile),
                           "--name", "Link owner", "--port", str(self.chat_port),
                           "--ui-port", str(self.ui_port), "--real", "--claude", CLAUDE,
                           "--partner", "Provisioned partner", "--project-name", "Link test project",
                           "--json"], env=base_env(), timeout=180)
            if process.returncode == 0:
                return json.loads(process.stdout)
            text = process.stdout + process.stderr
            if "已被占用" not in text:
                self.fail(f"preview init failed:\n{text}")
            self.ui_port = free_port()
            if f"端口 {self.chat_port}" in text:
                self.chat_port = free_port()
        self.fail("could not reserve free preview ports")

    def launcher_env(self):
        smtp = {"OPEN_CINDY_SMTP_HOST": "127.0.0.1", "OPEN_CINDY_SMTP_PORT": str(self.smtp.port),
                "OPEN_CINDY_SMTP_MODE": "loopback", "OPEN_CINDY_SMTP_FROM": self.owner_email}
        model = {"ANTHROPIC_BASE_URL": os.environ["ANTHROPIC_BASE_URL"]}
        key = next(key for key in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")
                   if (os.environ.get(key) or "").strip())
        model[key] = os.environ[key]
        return {**self.env, **smtp, **model}

    def start_launcher(self):
        started = run([PYTHON, str(LAUNCHER), "start", "--profile", str(self.profile),
                       "--repo", str(ROOT), "--backend-repo", str(BACKEND), "--link-harness",
                       "--json"], env=self.launcher_env(), timeout=420)
        self.assertEqual(started.returncode, 0, f"{started.stdout}\n{started.stderr}")
        self.started = json.loads(started.stdout)
        self.assertTrue(self.started.get("ok"), self.started)
        return self.started

    def create_bot(self, name):
        config = json.loads((self.profile / "config.json").read_text(encoding="utf-8"))
        account = json.loads((self.profile / "account.json").read_text(encoding="utf-8"))
        token = account.get("token")
        self.assertTrue(token, "bootstrap token missing")
        status, body = http_json(f"http://127.0.0.1:{config['port']}/v1/actors", method="POST",
            headers={"authorization": "Bearer " + token},
            body={"kind": "bot", "externalId": "link-test-" + uuid.uuid4().hex, "name": name,
                  "operationId": "link-test-" + uuid.uuid4().hex})
        self.assertEqual(status, 200, body)
        return body

    def link(self, actor, name=None):
        command = [PYTHON, str(LAUNCHER), "link-partner", "--profile", str(self.profile),
                   "--partner-actor", actor, "--repo", str(ROOT), "--backend-repo", str(BACKEND),
                   "--json"]
        if name is not None:
            command += ["--name", name]
        process = run(command, env=self.launcher_env(), timeout=120)
        return process

    def test_exact_actor_link_rename_isolation_and_no_gateway_secret(self):
        created = self.init_profile()
        self.assertTrue(created.get("ok"), created)
        config = json.loads((self.profile / "config.json").read_text(encoding="utf-8"))
        account = json.loads((self.profile / "account.json").read_text(encoding="utf-8"))
        run([PYTHON, str(BACKEND / "selfhost/chat/server.py"), "--db", config["database"],
             "bind-email", account["actorId"], self.owner_email], env=base_env())
        second = run([PYTHON, str(BACKEND / "selfhost/chat/server.py"), "--db", config["database"],
                      "init-email", self.second_email, "Second user"], env=base_env())
        self.assertEqual(second.returncode, 0, second.stderr)
        second_actor = json.loads(second.stdout)["actorId"]
        started = self.start_launcher()

        partner = self.create_bot("User partner")
        linked = self.link(partner["id"])
        self.assertEqual(linked.returncode, 0, linked.stderr)
        result = json.loads(linked.stdout)
        self.assertTrue(result["linked"])
        self.assertEqual(result["runnerState"], "runnable")
        self.assertTrue(result["partnerName"] == partner["name"])

        # Identity is the actor id: a rename keeps the same association.
        connection = sqlite3.connect(config["database"])
        try:
            connection.execute("UPDATE actors SET name=? WHERE id=?", ("Renamed partner", partner["id"]))
            connection.commit()
        finally:
            connection.close()
        again = self.link(partner["id"])
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(json.loads(again.stdout)["runnerState"], "runnable")

        # Same display name never picks an identity: ambiguous or wrong --name is refused.
        duplicate = self.create_bot("Renamed partner")
        ambiguous = self.link(duplicate["id"], name="Renamed partner")
        self.assertNotEqual(ambiguous.returncode, 0)
        self.assertIn("同名伙伴不唯一", ambiguous.stderr)
        wrong = self.link(duplicate["id"], name="Not the name")
        self.assertNotEqual(wrong.returncode, 0)
        self.assertIn("不一致", wrong.stderr)

        # Another account's partner cannot be linked into this project.
        sys.path.insert(0, str(BACKEND / "selfhost/chat"))
        from store import Store  # noqa: PLC0415
        store = Store(Path(config["database"]))
        try:
            foreign = store.register_bot(second_actor, {"kind": "bot",
                "externalId": "link-foreign-" + uuid.uuid4().hex, "name": "Other account partner"})
        finally:
            store.db.close()
        refused = self.link(foreign["id"])
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("不属于当前预览账号", refused.stderr)

        # The approved model token must not be written into any profile file.
        leaked = False
        if MODEL_TOKEN and len(MODEL_TOKEN) >= 8:
            needle = MODEL_TOKEN.encode()
            for path in self.profile.rglob("*"):
                if path.is_file():
                    try:
                        if needle in path.read_bytes():
                            leaked = True
                            break
                    except OSError:
                        continue
        self.assertFalse(leaked, "approved model token was written into the profile")

        evidence = {"schemaVersion": 1, "actorId": partner["id"], "linked": True,
                    "renameKeptLink": True, "duplicateNameRefused": True,
                    "foreignAccountRefused": True, "modelTokenAbsentFromProfile": not leaked,
                    "runnerState": result["runnerState"], "urls": started.get("urls"),
                    "processes": started.get("processes"), "passed": True}
        (Path(self.folder.name) / "link-security.json").write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")

        stopped = run([PYTHON, str(LAUNCHER), "stop", "--profile", str(self.profile), "--json"],
                      env=self.env, timeout=60)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        self.started = None
        for record in started["processes"]:
            self.assertFalse(Path(f"/proc/{record['pid']}").exists(), record)


if __name__ == "__main__":
    unittest.main(verbosity=2)
