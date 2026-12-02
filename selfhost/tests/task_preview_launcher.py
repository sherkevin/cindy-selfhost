#!/usr/bin/env python3
"""Targeted test for the original-Web operator launcher.

Provisions a fresh isolated preview profile with the integrated preview CLI,
binds a synthetic email to the owner, then runs selfhost/deploy/original-web.py
start/status/pair/stop. The SMTP listener below is a test fixture only: the
launcher itself requires operator SMTP settings and ships no mail service.

Run with the backend virtualenv:

    CINDY_PREVIEW_LAUNCHER=<integrated>/selfhost/deploy/preview-release.py \
    CINDY_PREVIEW_BACKEND=<integrated> \
    CINDY_PREVIEW_PYTHON=<venv>/bin/python \
    CINDY_TEST_TMP=/media/data3/.../tmp \
    python selfhost/tests/task_preview_launcher.py -v

The inherited ANTHROPIC_BASE_URL / ANTHROPIC_AUTH_TOKEN (or API_KEY) are passed
to the launcher process and reach only its runner child; they are never printed.
"""
import hashlib
import json
import runpy
import tempfile
from unittest.mock import patch
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "selfhost" / "deploy" / "original-web.py"
PREVIEW_LAUNCHER = Path(os.environ.get("CINDY_PREVIEW_LAUNCHER") or
                        ROOT / "selfhost" / "deploy" / "preview-release.py")
BACKEND = Path(os.environ.get("CINDY_PREVIEW_BACKEND") or PREVIEW_LAUNCHER.parents[2])
PYTHON = os.environ.get("CINDY_PREVIEW_PYTHON") or sys.executable
CLAUDE = os.environ.get("CINDY_PREVIEW_CLAUDE") or str(ROOT / "apps/claude-code-bin/linux-x64/claude")
TMP = Path(os.environ.get("CINDY_TEST_TMP") or ROOT.parent / "tmp")
MODEL_OK = bool((os.environ.get("ANTHROPIC_BASE_URL") or "").strip()) and any(
    (os.environ.get(key) or "").strip() for key in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"))


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def base_env():
    keys = ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR", "SYSTEMROOT", "COMSPEC",
            "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME")
    return {key: os.environ[key] for key in keys if os.environ.get(key) is not None}


class SmtpSink:
    """Loopback SMTP fixture for the test; not part of the launcher or its docs config."""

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
        connection.sendall(b"220 launcher-test-smtp\r\n")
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

    def close(self):
        try:
            self.server.close()
        except OSError:
            pass

    def wait_code(self, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            for message in self.messages:
                match = re.search(r"\b(\d{6})\b", message)
                if match:
                    return match.group(1)
            time.sleep(0.1)
        return None


def run(command, *, env, timeout=120, cwd=ROOT):
    return subprocess.run(command, cwd=str(cwd), env=env, capture_output=True, text=True,
                          timeout=timeout)


def http_json(url, *, method="GET", body=None, headers=None, timeout=15):
    request = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
        method=method, headers={"content-type": "application/json", **(headers or {})})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status, json.loads(response.read().decode("utf-8"))


def pid_start(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().split()[21]
    except (OSError, IndexError):
        return None


class LauncherProcessTest(unittest.TestCase):
    def test_certs_do_not_pass_model_or_mail_credentials(self):
        launcher = runpy.run_path(str(LAUNCHER))
        observed = []
        real_run = subprocess.run
        def inspect(command, **options):
            observed.append(options["env"])
            return real_run(command, **options)
        secrets = {"ANTHROPIC_AUTH_TOKEN": "synthetic", "OPEN_CINDY_SMTP_PASSWORD": "synthetic"}
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, secrets), patch.object(subprocess, "run", side_effect=inspect):
            launcher["certs"](Path(folder))
        self.assertEqual(len(observed), 3)
        self.assertTrue(all(not secrets.keys() & env.keys() for env in observed))

    def test_restart_renews_short_lived_certificates_and_reuses_current_ones(self):
        certs = runpy.run_path(str(LAUNCHER))["certs"]
        real_run = subprocess.run
        def old_duration(command, **options):
            command = list(command)
            if "-days" in command:
                command[command.index("-days") + 1] = "2"
            return real_run(command, **options)
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            with patch.object(subprocess, "run", side_effect=old_duration):
                ca, leaf, _ = certs(state)
            previous = (ca.read_bytes(), leaf.read_bytes())
            certs(state)
            renewed = (ca.read_bytes(), leaf.read_bytes())
            self.assertNotEqual(previous[0], renewed[0])
            self.assertNotEqual(previous[1], renewed[1])
            certs(state)
            self.assertEqual(renewed, (ca.read_bytes(), leaf.read_bytes()))

    def test_missing_or_stale_start_time_never_owns_a_pid(self):
        launcher = runpy.run_path(str(LAUNCHER))
        pid = os.getpid()
        self.assertTrue(launcher["pid_alive"](pid, launcher["process_start_time"](pid)))
        self.assertFalse(launcher["pid_alive"](pid, None))
        self.assertFalse(launcher["pid_alive"](pid, "obsolete"))


class OriginalWebLauncherTest(unittest.TestCase):
    def setUp(self):
        missing = []
        if not LAUNCHER.is_file():
            missing.append("selfhost/deploy/original-web.py")
        if not PREVIEW_LAUNCHER.is_file():
            missing.append("integrated preview CLI (CINDY_PREVIEW_LAUNCHER)")
        if not (BACKEND / "selfhost/chat/server.py").is_file():
            missing.append("integrated Chat Server")
        if not (ROOT / "apps/host/src/main.ts").is_file():
            missing.append("Host source")
        if not (ROOT / "apps/desktop/.vite/renderer/main_window/index.html").is_file():
            missing.append("built renderer")
        if not (ROOT / "node_modules/tsx").exists():
            missing.append("node_modules/tsx")
        if not Path(CLAUDE).is_file():
            missing.append("native Claude Code")
        if not MODEL_OK:
            missing.append("inherited ANTHROPIC_BASE_URL and token")
        if missing:
            self.skipTest("launcher prerequisites missing: " + ", ".join(missing))
        TMP.mkdir(parents=True, exist_ok=True)
        self.folder = tempfile.TemporaryDirectory(prefix="task-preview-launcher-", dir=str(TMP))
        self.addCleanup(self.folder.cleanup)
        self.profile = Path(self.folder.name) / "profile"
        self.email = "launcher-test@example.test"
        self.chat_port, self.ui_port = free_port(), free_port()
        while self.ui_port == self.chat_port:
            self.ui_port = free_port()
        self.smtp = SmtpSink().start()
        self.addCleanup(self.smtp.close)
        self.env = {**base_env(), "CINDY_PREVIEW_PYTHON": PYTHON}
        self.state = None

    def tearDown(self):
        if self.state is not None:
            run([PYTHON, str(LAUNCHER), "stop", "--profile", str(self.profile), "--json"],
                env=self.env, timeout=60)

    def init_profile(self):
        attempts = 0
        while True:
            attempts += 1
            process = run([PYTHON, str(PREVIEW_LAUNCHER), "init", "--data-dir", str(self.profile),
                           "--name", "Launcher owner", "--port", str(self.chat_port),
                           "--ui-port", str(self.ui_port), "--real", "--claude", CLAUDE,
                           "--partner", "Preview partner", "--project-name", "Launcher test project",
                           "--json"], env=base_env(), timeout=180)
            if process.returncode == 0:
                return json.loads(process.stdout)
            if "已被占用" not in (process.stdout + process.stderr) or attempts >= 5:
                self.fail(f"preview init failed:\n{process.stdout}\n{process.stderr}")
            self.ui_port = free_port()
            if f"端口 {self.chat_port}" in (process.stdout + process.stderr):
                self.chat_port = free_port()

    def launcher_env(self):
        smtp = {"OPEN_CINDY_SMTP_HOST": "127.0.0.1", "OPEN_CINDY_SMTP_PORT": str(self.smtp.port),
                "OPEN_CINDY_SMTP_MODE": "loopback", "OPEN_CINDY_SMTP_FROM": self.email}
        model = {"ANTHROPIC_BASE_URL": os.environ["ANTHROPIC_BASE_URL"]}
        key = next(key for key in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")
                   if (os.environ.get(key) or "").strip())
        model[key] = os.environ[key]
        return {**self.env, **smtp, **model}

    def test_start_status_pair_email_and_stop(self):
        created = self.init_profile()
        self.assertTrue(created.get("ok"), created)
        config = json.loads((self.profile / "config.json").read_text(encoding="utf-8"))
        account = json.loads((self.profile / "account.json").read_text(encoding="utf-8"))
        bind = run([PYTHON, str(BACKEND / "selfhost/chat/server.py"), "--db", config["database"],
                    "bind-email", account["actorId"], self.email], env=base_env())
        self.assertEqual(bind.returncode, 0, bind.stderr)

        started = run([PYTHON, str(LAUNCHER), "start", "--profile", str(self.profile),
                       "--repo", str(ROOT), "--backend-repo", str(BACKEND), "--link-harness",
                       "--json"], env=self.launcher_env(), timeout=420)
        self.assertEqual(started.returncode, 0, f"{started.stdout}\n{started.stderr}")
        payload = json.loads(started.stdout)
        self.assertTrue(payload.get("ok"), payload)
        self.assertIn("#/bots/groups/", payload["urls"]["room"])
        self.assertTrue((self.profile / "original-web" / "state.json").is_file())
        for record in payload["processes"]:
            self.assertIsNotNone(pid_start(record["pid"]), record)
            self.assertIsNotNone(record["startTime"], record)

        # The normal selfhost email path delivers a one-time code through operator SMTP.
        base = f"http://127.0.0.1:{self.chat_port}"
        status, providers = http_json(base + "/api/auth/providers")
        self.assertEqual(status, 200)
        self.assertTrue(providers.get("email"), providers)
        http_json(base + "/api/auth/discovery", method="POST", body={"email": self.email})
        http_json(base + "/api/auth/email/request-code", method="POST", body={"email": self.email})
        self.assertRegex(self.smtp.wait_code() or "", r"^\d{6}$")

        status = run([PYTHON, str(LAUNCHER), "status", "--profile", str(self.profile), "--json"],
                     env=self.env)
        status_payload = json.loads(status.stdout)
        self.assertTrue(status_payload["running"], status_payload)
        self.assertTrue(status_payload["ok"], status_payload)

        pair = run([PYTHON, str(LAUNCHER), "pair", "--profile", str(self.profile), "--json"],
                   env=self.env)
        pair_payload = json.loads(pair.stdout)
        self.assertIn("#pair=", pair_payload["pairUrl"])

        # The ordinary root URL serves the upstream connect page without a public port.
        with urllib.request.urlopen(payload["urls"]["root"], timeout=10) as response:
            self.assertEqual(response.status, 200)

        cert_dir = self.profile / "original-web" / "certs"
        cert_hashes = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                       for path in cert_dir.iterdir() if path.is_file()}
        self.assertIn("server.pem", cert_hashes)
        self.assertIn("ca.pem", cert_hashes)
        evidence = {"profile": str(self.profile), "room": payload["room"],
                    "urls": payload["urls"], "ports": payload["ports"],
                    "emailCodeReceived": True, "processes": payload["processes"],
                    "certificateHashes": cert_hashes,
                    "diagnostics": payload.get("diagnostics"), "passed": True}
        evidence_path = Path(self.folder.name) / "launcher.json"
        evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
        self.state = payload

        stopped = run([PYTHON, str(LAUNCHER), "stop", "--profile", str(self.profile), "--json"],
                      env=self.env, timeout=60)
        stop_payload = json.loads(stopped.stdout)
        self.assertTrue(stop_payload["ok"], stop_payload)
        self.state = None
        for record in payload["processes"]:
            self.assertFalse(Path(f"/proc/{record['pid']}").exists(), record)
        after = run([PYTHON, str(LAUNCHER), "status", "--profile", str(self.profile), "--json"],
                    env=self.env)
        self.assertEqual(after.returncode, 1)
        self.assertFalse(json.loads(after.stdout)["running"])

        # Restart with the existing profile: the same certificates must be reused.
        restarted = run([PYTHON, str(LAUNCHER), "start", "--profile", str(self.profile),
                         "--repo", str(ROOT), "--backend-repo", str(BACKEND), "--link-harness",
                         "--json"], env=self.launcher_env(), timeout=420)
        self.assertEqual(restarted.returncode, 0, f"{restarted.stdout}\n{restarted.stderr}")
        restart_payload = json.loads(restarted.stdout)
        self.assertTrue(restart_payload.get("ok"), restart_payload)
        restart_hashes = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                          for path in cert_dir.iterdir() if path.is_file()}
        self.assertEqual(restart_hashes, cert_hashes)
        self.assertEqual(restart_payload["urls"]["root"], payload["urls"]["root"])
        status_again = run([PYTHON, str(LAUNCHER), "status", "--profile", str(self.profile),
                            "--json"], env=self.env)
        self.assertTrue(json.loads(status_again.stdout)["running"])
        for record in restart_payload["processes"]:
            self.assertIsNotNone(pid_start(record["pid"]), record)
        evidence["restart"] = {"processes": restart_payload["processes"],
                               "certificateReuse": restart_hashes == cert_hashes,
                               "urls": restart_payload["urls"]}
        evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
        self.state = restart_payload
        stopped_again = run([PYTHON, str(LAUNCHER), "stop", "--profile", str(self.profile),
                             "--json"], env=self.env, timeout=60)
        self.assertTrue(json.loads(stopped_again.stdout)["ok"])
        self.state = None
        for record in restart_payload["processes"]:
            self.assertFalse(Path(f"/proc/{record['pid']}").exists(), record)
        final_status = run([PYTHON, str(LAUNCHER), "status", "--profile", str(self.profile),
                            "--json"], env=self.env)
        self.assertEqual(final_status.returncode, 1)
        self.assertFalse(json.loads(final_status.stdout)["running"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
