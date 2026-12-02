"""Real-model acceptance for the integrated preview.

Requires the operator-approved native Claude Code binary and ANTHROPIC_* model
environment. The launcher provisions a project/partner and starts the existing
persistent ``preview_agent.py``. The test drives the browser-facing HTTP routes,
sends two arbitrary safe tasks, restarts the preview, sends a third task in the
same group, and verifies that one native session was resumed with the exact
authorized model.

Run with the backend virtualenv, for example::

    TMPDIR=/data3/.../tmp \
    CINDY_PREVIEW_PYTHON=/data3/.../venv/bin/python \
    python selfhost/tests/preview_release_real_e2e.py -v

No token, raw room ID, raw job ID or native session ID is written to the
evidence file.
"""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "selfhost" / "deploy" / "preview-release.py"
PYTHON = os.environ.get("CINDY_PREVIEW_PYTHON") or sys.executable
MODEL = "tencent-cloud/deepseek-v4.1-flash-1017[1m]"
CLAUDE = os.environ.get("CINDY_PREVIEW_CLAUDE") or "/media/data3/dengkw/ai-stack/bin/claude"


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def mode(path):
    return path.stat().st_mode & 0o777


def model_environment_ready():
    return bool(
        os.environ.get("ANTHROPIC_BASE_URL")
        and (os.environ.get("ANTHROPIC_AUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY"))
        and Path(CLAUDE).is_file()
        and (ROOT / "selfhost" / "runner" / "preview_agent.py").is_file()
    )


class RealPreviewTest(unittest.TestCase):
    def setUp(self):
        if not model_environment_ready():
            self.skipTest("operator model environment or native Claude Code is unavailable")
        parent = os.environ.get("CINDY_PREVIEW_REAL_TMP") or tempfile.gettempdir()
        self.folder = tempfile.TemporaryDirectory(prefix="cindy-preview-real-", dir=parent)
        self.addCleanup(self.folder.cleanup)
        self.home = Path(self.folder.name) / "profile"
        self.port = free_port()
        self.ui_port = free_port()
        while self.ui_port == self.port:
            self.ui_port = free_port()
        self.env = {**os.environ, "CINDY_PREVIEW_PYTHON": PYTHON}
        self.started = False
        self.pids = []
        self.room = None
        self.partner_name = None

    def tearDown(self):
        if self.started:
            self.run_preview("stop", expect=0)

    def run_preview(self, command, *arguments, expect=0):
        process = subprocess.run(
            [PYTHON, str(LAUNCHER), command, *arguments,
             "--data-dir", str(self.home), "--json"],
            capture_output=True, text=True, timeout=300, env=self.env,
        )
        self.assertEqual(process.returncode, expect,
                         f"{command} exit {process.returncode}\n{process.stdout}\n{process.stderr}")
        try:
            return json.loads(process.stdout)
        except ValueError:
            self.fail(f"{command} did not return JSON:\n{process.stdout}\n{process.stderr}")

    def ui_opener(self):
        import http.cookiejar
        jar = http.cookiejar.CookieJar()
        return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def ui_call(self, opener, base, method, path, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"}
        if method == "POST":
            headers["Origin"] = base
        request = urllib.request.Request(base + path, data=data, headers=headers, method=method)
        try:
            with opener.open(request, timeout=20) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read().decode("utf-8"))

    def login(self):
        config = json.loads((self.home / "config.json").read_text(encoding="utf-8"))
        base = f"http://127.0.0.1:{config['uiPort']}"
        code = (self.home / "ui-code").read_text(encoding="utf-8").strip()
        opener = self.ui_opener()
        status, body = self.ui_call(opener, base, "POST", "/api/login", {"code": code})
        self.assertEqual(status, 200, body)
        return opener, base

    def wait_reply(self, opener, base, marker, timeout=240):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            status, result = self.ui_call(opener, base, "POST", "/api/rpc",
                                          {"action": "group", "args": [self.room]})
            self.assertEqual(status, 200, result)
            messages = result["group"]["messages"]
            last = messages
            replies = [message for message in messages
                       if message.get("authorName") == self.partner_name
                       and marker in (message.get("content") or "")]
            if replies:
                return messages
            time.sleep(1.5)
        self.fail(f"no partner reply containing {marker}; last messages: {last}")

    def send(self, opener, base, text):
        status, sent = self.ui_call(opener, base, "POST", "/api/rpc", {
            "action": "send",
            "args": [{
                "groupId": self.room,
                "text": text,
                "clientId": str(uuid.uuid4()),
                "mentions": {"botIds": []},
            }],
        })
        self.assertEqual(status, 200, sent)
        self.assertTrue(sent.get("ok"), sent)

    def receipt_events(self):
        path = self.home / "logs" / "runner-receipt.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()]

    def test_real_model_two_tasks_restart_and_resume(self):
        started_at = time.monotonic()
        created = self.run_preview(
            "init", "--name", "Real preview acceptance",
            "--port", str(self.port), "--ui-port", str(self.ui_port),
            "--real", "--claude", CLAUDE,
        )
        self.assertTrue(created["ok"], created)
        real = created["real"]
        self.assertTrue(real["enabled"], real)
        self.assertEqual(real["model"], MODEL)
        self.assertEqual(real["check"]["model"], MODEL)
        self.assertNotIn("ANTHROPIC_", json.dumps(created, ensure_ascii=False))
        for path in (self.home / "runner" / "model-settings.json",
                     self.home / "runner" / "runner.token",
                     self.home / "runner" / "manager.token",
                     self.home / "runner" / "ui-real.json"):
            self.assertTrue(path.is_file(), path)
            self.assertEqual(mode(path), 0o600, path)

        started = self.run_preview("start")
        self.started = True
        self.pids.append(started["pid"])
        self.assertTrue(started["ui"]["healthy"], started)
        self.assertTrue(started["real"]["runner"]["running"], started["real"])
        self.assertEqual(started["real"]["model"], MODEL)
        self.pids.append(started["ui"]["pid"])
        self.pids.append(started["real"]["runner"]["pid"])
        status_result = self.run_preview("status")
        self.assertTrue(status_result["ok"], status_result)
        self.assertTrue(status_result["real"]["runner"]["running"])

        opener, base = self.login()
        with opener.open(base + "/", timeout=15) as response:
            page = response.read().decode("utf-8")
        self.assertIn("真实模式", page)
        self.assertIn("preview_agent", page)
        status, session = self.ui_call(opener, base, "GET", "/api/session")
        self.assertEqual(status, 200)
        self.assertEqual(session["mode"], "real")
        self.partner_name = session["real"]["partnerName"]
        self.assertEqual(session["real"]["model"], MODEL)

        status, partners = self.ui_call(opener, base, "GET", "/api/preview/partners")
        self.assertEqual(status, 200)
        self.assertEqual(len(partners["partners"]), 1)
        self.assertTrue(partners["partners"][0]["realRunner"])

        status, created_room = self.ui_call(opener, base, "POST", "/api/preview/groups", {
            "name": "Real acceptance", "participants": [],
        })
        self.assertEqual(status, 200, created_room)
        self.room = created_room["roomId"]

        # Real mode must not offer the synthetic manual executor.
        status, denied = self.ui_call(opener, base, "POST", "/api/preview/tasks/claim", {})
        self.assertEqual(status, 403)
        self.assertEqual(denied["error"]["code"], "REAL_MODE_MANUAL_EXECUTION_DISABLED")

        self.send(opener, base, "Reply with text exactly PREVIEW_REAL_ONE and use an empty mentions array.")
        self.wait_reply(opener, base, "PREVIEW_REAL_ONE")
        self.send(opener, base, "Reply with text exactly PREVIEW_REAL_TWO and use an empty mentions array.")
        self.wait_reply(opener, base, "PREVIEW_REAL_TWO")
        events = self.receipt_events()
        self.assertEqual(len(events), 2, events)
        self.assertTrue(all(event["status"] == "completed" for event in events), events)
        self.assertTrue(all(event["model"] == MODEL for event in events), events)
        first_session = {event["sessionHash"] for event in events}
        self.assertEqual(len(first_session), 1, events)

        # Restart the whole preview, then continue the same room. The persisted
        # runner lane must resume the same native session.
        restarted = self.run_preview("restart")
        self.pids.append(restarted["pid"])
        self.pids.append(restarted["ui"]["pid"])
        self.pids.append(restarted["real"]["runner"]["pid"])
        self.assertTrue(restarted["ui"]["healthy"], restarted)
        self.assertTrue(restarted["real"]["runner"]["running"], restarted["real"])
        opener, base = self.login()
        status, session = self.ui_call(opener, base, "GET", "/api/session")
        self.assertEqual(status, 200)
        self.assertEqual(session["mode"], "real")
        self.send(opener, base, "Reply with text exactly PREVIEW_REAL_THREE and use an empty mentions array.")
        messages = self.wait_reply(opener, base, "PREVIEW_REAL_THREE")

        events = self.receipt_events()
        self.assertEqual(len(events), 3, events)
        self.assertTrue(all(event["status"] == "completed" for event in events), events)
        self.assertTrue(all(event["model"] == MODEL for event in events), events)
        sessions = {event["sessionHash"] for event in events}
        self.assertEqual(len(sessions), 1, events)
        self.assertEqual(len({event["roomHash"] for event in events}), 1, events)
        self.assertNotIn(created["real"]["partnerId"], json.dumps(events, ensure_ascii=False))
        self.assertNotIn(self.room, json.dumps(events, ensure_ascii=False))

        status, tasks = self.ui_call(opener, base, "GET",
                                     f"/api/preview/tasks?room={self.room}")
        self.assertEqual(status, 200)
        self.assertTrue(all(item["status"] == "completed" for item in tasks["executions"]),
                        tasks)
        status_result = self.run_preview("status")
        self.assertTrue(status_result["ok"], status_result)
        stopped = self.run_preview("stop")
        self.started = False
        self.assertTrue(stopped["stopped"], stopped)
        self.assertTrue(stopped["uiStopped"], stopped)
        self.assertTrue(stopped["runnerStopped"], stopped)
        for pid in self.pids:
            self.assertFalse(Path(f"/proc/{pid}").exists(), pid)
        for port in (self.port, self.ui_port):
            with self.assertRaises(OSError):
                socket.create_connection(("127.0.0.1", port), timeout=0.5).close()

        evidence = {
            "result": "PASS",
            "mode": "real",
            "model": MODEL,
            "nativeHarness": "Claude Code native CLI",
            "tasks": 3,
            "markers": ["PREVIEW_REAL_ONE", "PREVIEW_REAL_TWO", "PREVIEW_REAL_THREE"],
            "restartCount": 1,
            "oneSessionAcrossRestart": True,
            "sessionHash": events[0]["sessionHash"],
            "roomHash": events[0]["roomHash"],
            "taskHashes": [event["jobHash"] for event in events],
            "modelReportedByRunner": [event["model"] for event in events],
            "messagesSeen": len(messages),
            "manualExecutionRejected": True,
            "elapsedSeconds": round(time.monotonic() - started_at, 1),
        }
        target = os.environ.get("CINDY_PREVIEW_REAL_EVIDENCE")
        if target:
            Path(target).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            Path(target).write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n",
                                    encoding="utf-8")
        print(json.dumps(evidence, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main(verbosity=2)
