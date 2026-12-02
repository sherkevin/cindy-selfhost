"""Read a restored profile back through the published original-web entry.

Uses only a synthetic local profile, a loopback SMTP sink and a dummy loopback
model endpoint (the restored runner is idle, so no inference is attempted).
The original-web launcher and Host default to this checkout; a matching prebuilt
Host and renderer can also be supplied.
"""
import hashlib
import http.cookiejar
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "selfhost" / "deploy" / "preview-release.py"
SERVER = ROOT / "selfhost" / "chat" / "server.py"
PYTHON = os.environ.get("CINDY_PREVIEW_PYTHON") or sys.executable
CLAUDE = os.environ.get("CINDY_PREVIEW_CLAUDE") or "/media/data3/dengkw/ai-stack/bin/claude"
ORIGINAL_REPO = Path(os.environ.get("CINDY_ORIGINAL_WEB_REPO") or ROOT)
ORIGINAL_WEB = Path(os.environ.get(
    "CINDY_ORIGINAL_WEB", str(ORIGINAL_REPO / "selfhost/deploy/original-web.py")))

sys.path.insert(0, str(ROOT / "selfhost" / "chat"))
from store import Store  # noqa: E402
from supervisor import Supervisor  # noqa: E402


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def run(argv, env, timeout=300):
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env)


class SmtpSink:
    """Loopback SMTP fixture; no message leaves this process."""

    def __init__(self):
        self.messages = []
        self.port = free_port()
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", self.port))
        self.server.listen(8)
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def _serve(self):
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._session, args=(connection,), daemon=True).start()

    def _session(self, connection):
        buffer, in_data, message = "", False, ""
        connection.sendall(b"220 restore-test-smtp\r\n")
        try:
            while True:
                chunk = connection.recv(4096)
                if not chunk:
                    return
                buffer += chunk.decode("utf-8", "replace")
                while "\r\n" in buffer:
                    line, buffer = buffer.split("\r\n", 1)
                    if in_data:
                        if line == ".":
                            in_data = False
                            self.messages.append(message)
                            message = ""
                            connection.sendall(b"250 OK\r\n")
                        else:
                            message += line + "\n"
                    elif re.match(r"^(EHLO|HELO)", line, re.I):
                        connection.sendall(b"250-test\r\n250 OK\r\n")
                    elif re.match(r"^(MAIL FROM|RCPT TO|RSET|NOOP)", line, re.I):
                        connection.sendall(b"250 OK\r\n")
                    elif re.match(r"^DATA", line, re.I):
                        in_data = True
                        connection.sendall(b"354 End data\r\n")
                    elif re.match(r"^QUIT", line, re.I):
                        connection.sendall(b"221 Bye\r\n")
                        return
                    else:
                        connection.sendall(b"250 OK\r\n")
        finally:
            connection.close()

    def wait_code(self, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            for message in self.messages:
                match = re.search(r"\b(\d{6})\b", message)
                if match:
                    return match.group(1)
            time.sleep(0.1)
        return None

    def close(self):
        try:
            self.server.close()
        except OSError:
            pass


class PreviewOriginalWebTest(unittest.TestCase):
    evidence = []

    def setUp(self):
        if not ORIGINAL_WEB.is_file():
            self.skipTest(f"original-web launcher unavailable: {ORIGINAL_WEB}")
        for relative in ("apps/desktop/.vite/renderer/main_window/index.html",
                         "apps/host/src/main.ts", "node_modules/tsx"):
            if not (ORIGINAL_REPO / relative).exists():
                self.skipTest(f"original-web runtime asset unavailable: {relative}")
        if not Path(CLAUDE).is_file() or not shutil.which("node") or not shutil.which("openssl"):
            self.skipTest("Claude harness, Node or openssl unavailable")
        parent = os.environ.get("CINDY_PREVIEW_BACKUP_TMP") or tempfile.gettempdir()
        self.folder = tempfile.TemporaryDirectory(prefix="cindy-original-web-", dir=parent)
        self.addCleanup(self.folder.cleanup)
        self.base = Path(self.folder.name)
        self.source = self.base / "source profile"
        self.target = self.base / "restored profile"
        self.archive = self.base / "backup.tar.gz"
        self.port = free_port()
        self.ui_port = free_port()
        while self.ui_port == self.port:
            self.ui_port = free_port()
        self.email = "restored-owner@example.test"
        self.smtp = SmtpSink().start()
        self.addCleanup(self.smtp.close)
        self.env = {key: value for key, value in os.environ.items()
                    if key not in ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN",
                                   "ANTHROPIC_API_KEY")
                    and not key.startswith("OPEN_CINDY_SMTP_")}
        self.env.update({
            "CINDY_PREVIEW_PYTHON": PYTHON,
            "OPEN_CINDY_SMTP_HOST": "127.0.0.1",
            "OPEN_CINDY_SMTP_PORT": str(self.smtp.port),
            "OPEN_CINDY_SMTP_MODE": "loopback",
            "OPEN_CINDY_SMTP_FROM": self.email,
            "ANTHROPIC_BASE_URL": "http://127.0.0.1:9",
            "ANTHROPIC_AUTH_TOKEN": "synthetic-original-web-placeholder",
        })
        self.original_started = False

    def tearDown(self):
        if self.original_started:
            run([PYTHON, str(ORIGINAL_WEB), "stop", "--profile", str(self.target), "--json"],
                self.env, timeout=120)
            self.original_started = False

    def cli(self, command, data_dir=None, *arguments, expect=0):
        argv = [PYTHON, str(LAUNCHER), command]
        if data_dir is not None:
            argv += ["--data-dir", str(data_dir)]
        argv += list(arguments) + ["--json"]
        process = run(argv, self.env, timeout=300)
        self.assertEqual(process.returncode, expect,
                         f"{command} exit {process.returncode}\n{process.stdout}\n{process.stderr}")
        return json.loads(process.stdout)

    def rpc(self, opener, origin, action, args=None):
        data = json.dumps({"action": action, "args": args or []}).encode()
        request = urllib.request.Request(
            origin + "selfhost-web/rpc", data=data, method="POST",
            headers={"Content-Type": "application/json", "Origin": origin.rstrip("/")})
        try:
            with opener.open(request, timeout=20) as response:
                return response.status, json.loads(response.read().decode())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read().decode())

    def test_restored_original_web_reads_group_and_messages(self):
        created = self.cli("init", self.source, "--name", "Restored owner",
                           "--port", str(self.port), "--ui-port", str(self.ui_port),
                           "--real", "--claude", CLAUDE, "--partner", "Restored partner",
                           "--project-name", "Restored project")
        self.assertTrue(created["ok"], created)
        self.cli("start", self.source, "--no-runner")
        self.cli("stop", self.source)
        config = json.loads((self.source / "config.json").read_text())
        real = config["real"]
        partner = real["partners"][0]
        store = Store(self.source / "data" / "preview.sqlite")
        try:
            supervisor = Supervisor(store)
            project_row = supervisor.project(real["projectId"])
            room = supervisor.create_room(project_row, {
                "name": "Restored room", "memberIds": [partner["partnerId"]],
                "leaderId": partner["partnerId"]})["roomId"]
            manager = store.db.execute(
                "SELECT id FROM control_grants WHERE project=? AND role='manager' "
                "AND token_hash IS NOT NULL ORDER BY expires DESC LIMIT 1",
                (real["projectId"],)).fetchone()
            supervisor.dispatch(project_row, room, {"id": manager[0]}, {
                "targetId": partner["partnerId"],
                "text": "Restored original page message one"})
            supervisor.dispatch(project_row, room, {"id": manager[0]}, {
                "targetId": partner["partnerId"],
                "text": "Restored original page message two"})
            owner = project_row["owner"]
            linked = store.register_bot(owner, {"kind": "bot", "externalId": "restore-linked",
                                               "name": "Operator-linked partner"})["id"]
            stopped = store.register_bot(owner, {"kind": "bot", "externalId": "restore-revoked",
                                                "name": "Revoked partner"})["id"]
            store.db.commit()
        finally:
            store.db.close()
        for actor in (linked, stopped):
            result = run([PYTHON, str(ORIGINAL_WEB), "link-partner", "--profile", str(self.source),
                          "--partner-actor", actor, "--backend-repo", str(ROOT), "--json"], self.env)
            self.assertEqual(result.returncode, 0, result.stderr)
            if actor == linked:
                original_grant = json.loads(result.stdout)["grantId"]
            else:
                stopped_grant = json.loads(result.stdout)["grantId"]
        store = Store(self.source / "data" / "preview.sqlite")
        try:
            from runner_api import RunnerAPI
            RunnerAPI(store).revoke(real["projectId"], stopped_grant)
        finally:
            store.db.close()
        bind = run([PYTHON, str(SERVER), "--db", config["database"], "bind-email",
                    owner, self.email], self.env, timeout=60)
        self.assertEqual(bind.returncode, 0, bind.stderr)
        source_hashes = {str(path.relative_to(self.source)): hashlib.sha256(path.read_bytes()).hexdigest()
                         for path in self.source.rglob("*") if path.is_file()}
        backup = self.cli("backup", self.source, "--output", str(self.archive))
        self.assertTrue(backup["ok"], backup)
        restored = self.cli("restore", None, "--archive", str(self.archive),
                            "--data-dir", str(self.target))
        self.assertTrue(restored["ok"], restored)
        config = json.loads((self.target / "config.json").read_text())
        self.assertEqual(set(source_hashes), {
            str(path.relative_to(self.source)) for path in self.source.rglob("*") if path.is_file()})
        # A restored profile must not be startable through preview-release while
        # the other published entry is live.
        started = run([PYTHON, str(LAUNCHER), "start", "--data-dir", str(self.target),
                       "--no-runner", "--json"], self.env, timeout=120)
        self.assertEqual(started.returncode, 0, started.stdout + started.stderr)
        original_while_preview = run(
            [PYTHON, str(ORIGINAL_WEB), "start", "--profile", str(self.target),
             "--repo", str(ORIGINAL_REPO), "--backend-repo", str(ROOT),
             "--link-harness", "--json"], self.env, timeout=120)
        self.assertNotEqual(original_while_preview.returncode, 0,
                            "both entries started against the same profile/port")
        self.cli("stop", self.target)
        # A crash after publishing config but before clearing the marker still requires resume.
        marker = self.target / ".restore-in-progress.json"
        marker.write_text("{}\n")
        try:
            partial_start = run([PYTHON, str(ORIGINAL_WEB), "start", "--profile", str(self.target),
                                 "--repo", str(ORIGINAL_REPO), "--backend-repo", str(ROOT),
                                 "--json"], self.env, timeout=120)
            self.assertEqual(partial_start.returncode, 2)
            self.assertIn("restore", partial_start.stderr)
        finally:
            marker.unlink()
        payload = None
        process = run([PYTHON, str(ORIGINAL_WEB), "start", "--profile", str(self.target),
                       "--repo", str(ORIGINAL_REPO), "--backend-repo", str(ROOT),
                       "--link-harness", "--json"], self.env, timeout=420)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        payload = json.loads(process.stdout)
        self.original_started = True
        self.assertTrue(payload["ok"], payload)
        self.assertTrue((self.target / "original-web" / "state.json").is_file())
        preview_while_original = run(
            [PYTHON, str(LAUNCHER), "start", "--data-dir", str(self.target), "--no-runner", "--json"],
            self.env, timeout=120)
        self.assertEqual(preview_while_original.returncode, 2,
                         preview_while_original.stdout + preview_while_original.stderr)
        self.assertIn("原版网页入口", preview_while_original.stdout)
        stop_while_original = run(
            [PYTHON, str(LAUNCHER), "stop", "--data-dir", str(self.target), "--json"],
            self.env, timeout=120)
        self.assertEqual(stop_while_original.returncode, 2,
                         stop_while_original.stdout + stop_while_original.stderr)
        backup_while_original = run(
            [PYTHON, str(LAUNCHER), "backup", "--data-dir", str(self.target),
             "--output", str(self.base / "while-running.tar.gz"), "--json"], self.env, timeout=120)
        self.assertEqual(backup_while_original.returncode, 2,
                         backup_while_original.stdout + backup_while_original.stderr)
        self.assertIn("原版网页入口", backup_while_original.stdout)
        host_port = payload["ports"]["host"]
        root = f"http://127.0.0.1:{host_port}/"
        token = (self.target / "original-web" / "host-profile" / "host-api-token").read_text().strip()
        pair_request = urllib.request.Request(
            root + "web/pair", method="POST", data=b"",
            headers={"Authorization": "Bearer " + token})
        with urllib.request.urlopen(pair_request, timeout=20) as response:
            code = json.loads(response.read().decode())["code"]
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        session_request = urllib.request.Request(
            root + "web/session", method="POST",
            data=json.dumps({"code": code}).encode(),
            headers={"Content-Type": "application/json"})
        with opener.open(session_request, timeout=20) as response:
            self.assertEqual(response.status, 200)
        status, login_state = self.rpc(opener, root, "loginState", [])
        self.assertEqual(status, 200, login_state)
        self.assertTrue(login_state["success"], login_state)
        status, requested = self.rpc(opener, root, "login", [{
            "type": "request-code", "kind": "email", "email": self.email}])
        self.assertEqual(status, 200, requested)
        self.assertTrue(requested["success"], requested)
        code = self.smtp.wait_code()
        self.assertRegex(code or "", r"^\d{6}$")
        status, verified = self.rpc(opener, root, "login", [{
            "type": "verify-code", "kind": "email",
            "identifier": self.email, "code": code}])
        self.assertEqual(status, 200, verified)
        self.assertTrue(verified["success"], verified)
        self.assertEqual(verified["state"]["step"], "completed", verified)
        status, groups = self.rpc(opener, root, "groups", [])
        self.assertEqual(status, 200, groups)
        self.assertTrue(groups["ok"], groups)
        group = next((item for item in groups["groups"]
                      if item.get("name") == "Restored room"), None)
        self.assertIsNotNone(group, groups)
        status, detail = self.rpc(opener, root, "group", [group["id"]])
        self.assertEqual(status, 200, detail)
        self.assertTrue(detail["ok"], detail)
        texts = [message.get("content", "") for message in detail["group"]["messages"]]
        self.assertIn("Restored original page message one", texts)
        self.assertIn("Restored original page message two", texts)
        status, projection = self.rpc(opener, root, "partnerExecution")
        self.assertEqual(status, 200)
        active = projection["executions"][linked]
        self.assertEqual(active["state"], "runnable")
        links = json.loads((self.target / "original-web" / "partner-links.json").read_text())["links"]
        restored_link = next(link for link in links if link["actorId"] == linked)
        self.assertEqual(restored_link["source"], "operator-link")
        self.assertEqual(restored_link["ownerAccountId"], owner)
        self.assertEqual(restored_link["grantId"], active["grantId"])
        self.assertNotEqual(active["grantId"], original_grant)
        rows = restored["audit"]["reissued"]["details"]
        row = next(row for row in rows if row.get("partnerId") == linked)
        self.assertEqual((row["sourceGrantId"], row["newGrantId"]), (original_grant, active["grantId"]))
        revoked = projection["executions"][stopped]
        self.assertEqual(revoked["state"], "needs-config")
        self.assertIn(stopped, revoked["command"])
        config_partner = next(p for p in config["real"]["partners"] if p["partnerId"] == stopped)
        self.assertFalse(Path(config_partner["tokenFile"]).exists())
        self.evidence.append({
            "name": "restored-original-web-readback",
            "result": "PASS",
            "room": group["name"],
            "messageTexts": texts,
            "emailCodeReceived": True, "restoredOwner": owner, "roomId": group["id"],
            "linkedActor": linked, "oldGrant": original_grant, "newGrant": active["grantId"],
            "linkedState": active["state"], "revokedState": revoked["state"],
            "previewRefusedWhileOriginalRunning": True,
            "sourceUnchanged": True,
            "urls": payload.get("urls"),
        })
        stop = run([PYTHON, str(ORIGINAL_WEB), "stop", "--profile", str(self.target), "--json"],
                   self.env, timeout=120)
        self.assertEqual(stop.returncode, 0, stop.stdout + stop.stderr)
        self.original_started = False
        # After original-web stops, the normal preview entry starts the same restored profile.
        self.cli("start", self.target, "--no-runner")
        status = self.cli("status", self.target)
        self.assertTrue(status["ok"], status)
        self.cli("stop", self.target)
        self.assertEqual(source_hashes, {
            str(path.relative_to(self.source)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in self.source.rglob("*") if path.is_file()})


    @classmethod
    def tearDownClass(cls):
        target = os.environ.get("CINDY_PREVIEW_BACKUP_EVIDENCE")
        if target and cls.evidence:
            path = Path(target)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_text(json.dumps(cls.evidence, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")


if __name__ == "__main__":
    unittest.main(verbosity=2)
