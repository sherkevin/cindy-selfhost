"""Integrated acceptance for the isolated preview launcher.

Run it directly with the same interpreter used for the backend::

    TMPDIR=<data3 path> python selfhost/tests/preview_release_e2e.py -v

The tests drive the command line, a real aiohttp listener, SQLite, the execution
queue, and the fallback browser UI's HTTP routes.  They never read or print the
bootstrap token or the pairing code.
"""
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "selfhost" / "deploy" / "preview-release.py"
PYTHON = os.environ.get("CINDY_PREVIEW_PYTHON") or sys.executable


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def mode(path):
    return path.stat().st_mode & 0o777


def load_launcher():
    spec = importlib.util.spec_from_file_location("preview_release_launcher", LAUNCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PreviewReleaseTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="cindy-preview-e2e-")
        self.addCleanup(self.folder.cleanup)
        self.home = Path(self.folder.name) / "profile"
        self.port = free_port()
        self.ui_port = free_port()
        while self.ui_port == self.port:
            self.ui_port = free_port()
        self.env = {**os.environ, "CINDY_PREVIEW_PYTHON": PYTHON}
        self.started = False

    def tearDown(self):
        if self.started:
            self.run_preview("stop", expect=0)

    def run_preview(self, command, *arguments, expect=0, env=None):
        process = subprocess.run(
            [PYTHON, str(LAUNCHER), command, *arguments,
             "--data-dir", str(self.home), "--json"],
            capture_output=True, text=True, timeout=180, env={**self.env, **(env or {})},
        )
        self.assertEqual(process.returncode, expect,
                         f"{command} exit {process.returncode}\n{process.stdout}\n{process.stderr}")
        try:
            return json.loads(process.stdout)
        except ValueError:
            self.fail(f"{command} did not return JSON:\n{process.stdout}\n{process.stderr}")

    def init(self, *arguments, env=None):
        result = self.run_preview("init", "--name", "Preview acceptance",
                                  "--port", str(self.port), "--ui-port", str(self.ui_port),
                                  *arguments, env=env)
        self.assertTrue(result["ok"])
        self.assertEqual(result["port"], self.port)
        self.assertNotIn('"token"', json.dumps(result))
        return result

    def start(self):
        result = self.run_preview("start")
        if result.get("pid"):
            self.started = True
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["authenticated"])
        return result

    def assert_loopback_listener(self, pid, port):
        table = Path(f"/proc/{pid}/net/tcp").read_text(encoding="ascii").splitlines()[1:]
        wanted = f"{port:04X}"
        entries = [line.split() for line in table if line.split()[1].endswith(":" + wanted)]
        listeners = [row for row in entries if row[3] == "0A"]
        self.assertTrue(listeners, f"no TCP listener for port {port}")
        self.assertTrue(all(row[1].startswith("0100007F") for row in listeners))
        self.assertFalse(any(row[1].startswith("00000000") for row in entries))

    # ---- fallback browser UI -------------------------------------------------

    def ui_opener(self, base):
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
            with opener.open(request, timeout=10) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read().decode("utf-8"))

    def exercise_ui(self, started):
        ui = started["ui"]
        self.assertTrue(ui["enabled"], ui)
        self.assertTrue(ui["healthy"], ui)
        self.assertTrue(ui["url"].startswith("http://127.0.0.1:"))
        self.assertEqual(mode(Path(ui["pairingCodeFile"])), 0o600)
        self.assert_loopback_listener(ui["pid"], ui["port"])
        base = ui["url"]
        opener = self.ui_opener(base)
        with opener.open(base + "/", timeout=10) as response:
            page = response.read().decode("utf-8")
        self.assertIn("最小浏览器界面", page)
        self.assertIn("不是原版 v0.1.150 renderer", page)
        self.assertIn("selfhost-web-groups.mjs", page)
        code = Path(ui["pairingCodeFile"]).read_text(encoding="utf-8").strip()
        status, body = self.ui_call(opener, base, "POST", "/api/login", {"code": "wrong-code"})
        self.assertEqual(status, 401)
        status, body = self.ui_call(opener, base, "POST", "/api/login", {"code": code})
        self.assertEqual(status, 200, body)
        status, session = self.ui_call(opener, base, "GET", "/api/session")
        self.assertEqual(status, 200)
        self.assertTrue(session["authenticated"])
        self.assertEqual(session["adapter"], "apps/host/src/selfhost-web-groups.mjs")
        status, partner = self.ui_call(opener, base, "POST", "/api/preview/partners",
                                       {"name": "UI acceptance partner"})
        self.assertEqual(status, 200, partner)
        bot = partner["partner"]["id"]
        status, group = self.ui_call(opener, base, "POST", "/api/preview/groups",
                                     {"name": "UI acceptance", "participants": [bot]})
        self.assertEqual(status, 200, group)
        room = group["roomId"]
        status, sent = self.ui_call(opener, base, "POST", "/api/rpc", {
            "action": "send",
            "args": [{"groupId": room, "text": "UI task", "clientId": str(uuid.uuid4()),
                      "mentions": {"botIds": [bot]}}],
        })
        self.assertEqual(status, 200, sent)
        self.assertTrue(sent["ok"])
        status, tasks = self.ui_call(opener, base, "GET", f"/api/preview/tasks?room={room}")
        self.assertEqual(status, 200, tasks)
        queued = [task for task in tasks["executions"] if task["status"] == "queued"]
        self.assertTrue(queued, tasks)
        task = queued[-1]
        status, claimed = self.ui_call(opener, base, "POST", "/api/preview/tasks/claim",
                                       {"botId": bot, "executionId": task["id"]})
        self.assertEqual(status, 200, claimed)
        execution = claimed["execution"]
        self.assertEqual(execution["status"], "running")
        status, complete = self.ui_call(opener, base, "POST", "/api/preview/tasks/complete", {
            "roomId": room, "executionId": execution["id"], "botId": bot,
            "epoch": execution["epoch"], "text": "UI answer",
        })
        self.assertEqual(status, 200, complete)
        status, view = self.ui_call(opener, base, "POST", "/api/rpc",
                                    {"action": "group", "args": [room]})
        self.assertEqual(status, 200, view)
        answers = [m for m in view["group"]["messages"]
                   if m["authorName"] == "UI acceptance partner" and m["content"] == "UI answer"]
        self.assertTrue(answers, view["group"]["messages"])

    # ---- tests ---------------------------------------------------------------

    def test_backend_and_fallback_ui_lifecycle(self):
        created = self.init()
        actor = created["account"]["actorId"]
        self.assertTrue(created["ui"]["enabled"])
        self.assertTrue(created["ui"]["nodeFound"])
        self.assertEqual(mode(self.home), 0o700)
        self.assertEqual(mode(self.home / "account.json"), 0o600)
        self.assertEqual(mode(self.home / "config.json"), 0o600)
        config = json.loads((self.home / "config.json").read_text(encoding="utf-8"))
        self.assertNotIn("token", json.dumps(config).lower())

        started = self.start()
        pid = started["pid"]
        self.assertTrue(started["baseUrl"].startswith("http://127.0.0.1:"))
        self.assert_loopback_listener(pid, self.port)

        status = self.run_preview("status")
        self.assertTrue(status["ok"])
        self.assertTrue(status["healthy"])
        self.assertTrue(status["ui"]["healthy"])
        self.assertEqual(status["meActorId"], actor)
        self.assertEqual(status["provider"]["region"], "global")

        self.exercise_ui(started)

        smoke = self.run_preview("smoke")
        self.assertTrue(smoke["ok"], smoke)
        self.assertTrue(all(smoke["checks"].values()), smoke["checks"])
        self.assertEqual(smoke["actorId"], actor)
        room = smoke["roomId"]

        logs = self.run_preview("logs", "--lines", "20")
        self.assertTrue(Path(logs["path"]).is_file())
        self.assertEqual(mode(Path(logs["path"])), 0o600)
        self.assertTrue(Path(logs["uiPath"]).is_file())
        self.assertEqual(mode(Path(logs["uiPath"])), 0o600)
        pairing = Path(started["ui"]["pairingCodeFile"]).read_text(encoding="utf-8").strip()
        self.assertFalse(any("Bearer " in line for line in logs["lines"] + logs["uiLines"]))
        self.assertFalse(any(pairing in line for line in logs["lines"] + logs["uiLines"]))

        ui_pid = started["ui"]["pid"]
        stopped = self.run_preview("stop")
        self.assertTrue(stopped["stopped"])
        self.assertTrue(stopped["uiStopped"])
        self.assertFalse(stopped["portListening"])
        self.started = False
        self.assertFalse(Path(f"/proc/{pid}").exists())
        self.assertFalse(Path(f"/proc/{ui_pid}").exists())
        for port in (self.port, self.ui_port):
            with self.assertRaises(OSError):
                socket.create_connection(("127.0.0.1", port), timeout=0.5).close()

        offline = self.run_preview("status", expect=3)
        self.assertFalse(offline["ok"])
        self.assertFalse(offline["process"])

        restarted = self.start()
        self.assertNotEqual(restarted["pid"], pid)
        check = self.run_preview("smoke", "--check")
        self.assertTrue(check["ok"], check)
        self.assertTrue(check["messagesPresent"])
        self.assertEqual(check["roomId"], room)
        after = self.run_preview("status")
        self.assertTrue(after["healthy"])
        self.assertTrue(after["ui"]["healthy"])
        self.assertEqual(after["meActorId"], actor)

    def test_optional_capability_flags_backend_only(self):
        self.init("--single-speaker", "--group-assistant", "--no-ui")
        started = self.start()
        self.assertFalse(started["ui"]["enabled"])
        status = self.run_preview("status")
        self.assertEqual(status["features"], {"singleSpeaker": True, "groupAssistant": True,
                                              "groupAssistantDevice": False})
        self.assertEqual(status["capabilities"].get("groupSingleSpeaker"), 1)
        self.assertEqual(status["capabilities"].get("groupAssistant"), 1)
        smoke = self.run_preview("smoke")
        self.assertTrue(smoke["ok"], smoke)

    def test_unverified_pid_is_never_signalled(self):
        dummy = subprocess.Popen([PYTHON, "-c", "import time; time.sleep(120)"])
        self.addCleanup(lambda: dummy.kill() if dummy.poll() is None else None)
        port = free_port()
        (self.home / "data").mkdir(parents=True, exist_ok=True)
        (self.home / "logs").mkdir(parents=True, exist_ok=True)
        (self.home / "config.json").write_text(json.dumps({
            "schemaVersion": 1, "port": port, "baseUrl": f"http://127.0.0.1:{port}",
            "region": "global", "features": {}, "python": PYTHON, "uiEnabled": False,
            "accountName": "Unverified test",
        }), encoding="utf-8")
        (self.home / "run.json").write_text(json.dumps({
            "schemaVersion": 1, "pid": dummy.pid, "port": port,
            "baseUrl": f"http://127.0.0.1:{port}",
            "server": str(LAUNCHER.parents[1] / "chat" / "server.py"),
            "database": str(self.home / "data" / "preview.sqlite"),
        }), encoding="utf-8")
        launcher = load_launcher()
        self.assertFalse(launcher.process_matches(dummy.pid, self.home))
        original = launcher.process_cmdline
        launcher.process_cmdline = lambda _pid: (_ for _ in ()).throw(PermissionError())
        try:
            self.assertEqual(launcher.process_state(dummy.pid, ["server.py"]), "unverified")
        finally:
            launcher.process_cmdline = original
        stop = self.run_preview("stop", expect=2)
        self.assertIn("无法验证", stop["error"])
        self.assertIsNone(dummy.poll(), "unverified pid must not be killed")
        self.assertTrue((self.home / "run.json").exists())
        start = self.run_preview("start", expect=2)
        self.assertIn("无法验证", start["error"])
        self.assertIsNone(dummy.poll(), "unverified pid must not be overwritten")
        dummy.kill()
        dummy.wait(timeout=10)
        dead = self.run_preview("stop")
        self.assertTrue(dead["alreadyStopped"])
        self.assertFalse((self.home / "run.json").exists())

    def test_email_preview_cannot_inherit_smtp(self):
        hostile = {
            "OPEN_CINDY_SMTP_HOST": "127.0.0.1",
            "OPEN_CINDY_SMTP_FROM": "production@example.invalid",
            "OPEN_CINDY_SMTP_MODE": "loopback",
            "OPEN_CINDY_SMTP_PORT": "25",
            "OPEN_CINDY_SMTP_USER": "production-user",
            "OPEN_CINDY_SMTP_PASSWORD": "production-password",
        }
        created = self.init("--email", "preview@example.invalid", env=hostile)
        self.assertFalse(created["ui"]["enabled"])
        self.assertIn("bootstrap", created["ui"]["reason"])
        config = json.loads((self.home / "config.json").read_text(encoding="utf-8"))
        config["emailSignin"] = True
        launcher = load_launcher()
        old = {key: os.environ.get(key) for key in hostile}
        try:
            os.environ.update(hostile)
            env = launcher.backend_env(config)
            self.assertFalse([key for key in env if key.startswith("OPEN_CINDY_SMTP_")], env)
        finally:
            for key, value in old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        started = self.run_preview("start", env=hostile)
        self.assertTrue(started["ok"])
        self.started = True
        status = self.run_preview("status")
        self.assertEqual(status["provider"]["email"], False)
        self.assertFalse(status["authenticated"])
        self.assertTrue(status["healthy"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
