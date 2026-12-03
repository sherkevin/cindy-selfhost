"""First-run fallback-Web onboarding acceptance on an installed preview package.

Synthetic accounts, groups, messages and tasks only. The browser receipt never
contains the pairing code; the Python test reads it only to pass it through the
child process environment.
"""
import hashlib
import http.cookiejar
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "selfhost" / "deploy" / "preview_package.py"
BROWSER = ROOT / "selfhost" / "tests" / "preview_onboarding_browser.mjs"
PYTHON = os.environ.get("CINDY_PREVIEW_PYTHON") or sys.executable
CHROME = os.environ.get("CINDY_CHROME") or (
    "/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/"
    "task-ui-build/dl/chrome-headless-shell-linux64/chrome-headless-shell")
PLAYWRIGHT = os.environ.get("CINDY_PLAYWRIGHT") or (
    "/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/"
    "worktrees/task-ui/node_modules/playwright-core/index.mjs")


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class PreviewOnboardingTest(unittest.TestCase):
    evidence = []

    def setUp(self):
        parent = os.environ.get("CINDY_PREVIEW_BACKUP_TMP") or tempfile.gettempdir()
        self.folder = tempfile.TemporaryDirectory(prefix="cindy-onboarding-", dir=parent)
        self.addCleanup(self.folder.cleanup)
        self.base = Path(self.folder.name)
        self.root = self.base / "package root"
        self.profile = self.base / "profile"
        self.port = free_port()
        self.ui_port = free_port()
        while self.ui_port == self.port:
            self.ui_port = free_port()
        self.env = {**os.environ, "CINDY_PREVIEW_PYTHON": PYTHON,
                    "TMPDIR": str(self.base), "CINDY_PREVIEW_BACKUP_TMP": str(self.base)}
        self.started = False
        if not BROWSER.is_file() or not Path(CHROME).is_file() or not Path(PLAYWRIGHT).is_file():
            self.skipTest("fallback browser prerequisites unavailable")

    def tearDown(self):
        if self.started:
            self.preview("stop", expect=(0, 3))
            self.started = False

    def package(self, *arguments, expect=0):
        process = subprocess.run([PYTHON, str(PACKAGE), *arguments, "--json"],
                                 capture_output=True, text=True, timeout=420, env=self.env)
        try:
            body = json.loads(process.stdout)
        except ValueError:
            body = None
        self.assertEqual(process.returncode, expect,
                         f"{arguments} exit {process.returncode}\n{process.stdout}\n{process.stderr}")
        return body

    def preview(self, command, *arguments, expect=(0,)):
        script = self.root / "current" / "selfhost" / "deploy" / "preview-release.py"
        process = subprocess.run(
            [PYTHON, str(script), command, "--data-dir", str(self.profile),
             *arguments, "--json"],
            capture_output=True, text=True, timeout=420, env=self.env)
        try:
            body = json.loads(process.stdout)
        except ValueError:
            body = None
        self.assertIn(process.returncode, expect,
                      f"{command} exit {process.returncode}\n{process.stdout}\n{process.stderr}")
        return process.returncode, body

    def build_install(self):
        existing = os.environ.get("CINDY_PREVIEW_ARCHIVE")
        if existing:
            archive = Path(existing)
        else:
            archive = self.base / "aindy-browser-preview-0.1.0-preview.2.tar.gz"
            built = self.package("build", "--version", "0.1.0-preview.2",
                                 "--output", str(archive), "--source", str(ROOT))
            self.assertTrue(built["ok"], built)
        installed = self.package("install", "--archive", str(archive),
                                 "--root", str(self.root))
        self.assertTrue(installed["ok"], installed)

    def start(self, profile=None, port=None, ui_port=None):
        profile = profile or self.profile
        port = port or self.port
        ui_port = ui_port or self.ui_port
        if not (profile / "config.json").exists():
            _, body = self.preview_for(profile, "init", "--name", "合成第一次用户",
                                       "--port", str(port), "--ui-port", str(ui_port))
            self.assertTrue(body["ok"], body)
        _, body = self.preview_for(profile, "start")
        self.started = True
        self.assertTrue(body["ok"], body)
        return ui_port

    def preview_for(self, profile, command, *arguments, expect=(0,)):
        script = self.root / "current" / "selfhost" / "deploy" / "preview-release.py"
        process = subprocess.run(
            [PYTHON, str(script), command, "--data-dir", str(profile),
             *arguments, "--json"],
            capture_output=True, text=True, timeout=420, env=self.env)
        try:
            body = json.loads(process.stdout)
        except ValueError:
            body = None
        self.assertIn(process.returncode, expect,
                      f"{command} exit {process.returncode}\n{process.stdout}\n{process.stderr}")
        return process.returncode, body

    def stop(self, profile=None):
        _, body = self.preview_for(profile or self.profile, "stop", expect=(0, 3))
        self.started = False
        self.assertTrue(body["ok"], body)

    def browser(self, mode, ui_port, profile=None, name="onboarding", real=False,
                task_text=None):
        profile = profile or self.profile
        code = (profile / "ui-code").read_text().strip()
        artifacts = Path(os.environ.get("CINDY_ONBOARDING_ARTIFACTS") or self.base)
        artifacts.mkdir(mode=0o700, parents=True, exist_ok=True)
        output = artifacts / f"{name}-{mode}.json"
        env = {**self.env,
               "CINDY_ONBOARDING_URL": f"http://127.0.0.1:{ui_port}",
               "CINDY_ONBOARDING_CODE": code,
               "CINDY_ONBOARDING_MODE": mode,
               "CINDY_ONBOARDING_OUTPUT": str(output),
               "CINDY_CHROME": CHROME,
               "CINDY_PLAYWRIGHT": PLAYWRIGHT}
        if real:
            env["CINDY_ONBOARDING_REAL"] = "1"
        if task_text:
            env["CINDY_ONBOARDING_TASK_TEXT"] = task_text
        process = subprocess.run(["node", str(BROWSER)], capture_output=True,
                                 text=True, timeout=180, env=env)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        receipt = json.loads(output.read_text())
        self.assertEqual(receipt["result"], "PASS", receipt)
        self.assertNotIn(code, json.dumps(receipt))
        return receipt, output

    def test_first_run_browser_and_restart(self):
        self.build_install()
        self.start()
        setup, setup_path = self.browser("setup", self.ui_port)
        self.assertTrue(setup["steps"]["login"])
        self.assertTrue(setup["steps"]["partner"])
        self.assertTrue(setup["steps"]["group"])
        self.assertTrue(setup["steps"]["task"])
        self.assertEqual(setup["group"], "首个合成群")
        self.assertEqual(setup["task"], "completed")
        account = json.loads((self.profile / "account.json").read_text())
        connection = sqlite3.connect(self.profile / "data" / "preview.sqlite")
        try:
            counts = {
                "partners": connection.execute("SELECT count(*) FROM actors WHERE kind='bot'").fetchone()[0],
                "rooms": connection.execute("SELECT count(*) FROM rooms").fetchone()[0],
                "messages": connection.execute("SELECT count(*) FROM messages").fetchone()[0],
                "completed": connection.execute(
                    "SELECT count(*) FROM group_work WHERE status='completed'").fetchone()[0],
            }
        finally:
            connection.close()
        self.assertGreaterEqual(counts["partners"], 1)
        self.assertGreaterEqual(counts["rooms"], 1)
        self.assertGreaterEqual(counts["completed"], 1)
        self.stop()
        before = sha256(self.profile / "data" / "preview.sqlite")
        self.start()
        verify, verify_path = self.browser("verify", self.ui_port)
        self.assertEqual(verify["group"], "首个合成群")
        self.assertGreaterEqual(verify["messages"], 2)
        disconnect, disconnect_path = self.browser("disconnect", self.ui_port)
        self.assertTrue(disconnect["disconnectObserved"])
        self.assertTrue(disconnect["recovered"])
        self.stop()
        self.assertEqual(sha256(self.profile / "data" / "preview.sqlite"), before)
        self.assertEqual(json.loads((self.profile / "account.json").read_text())["actorId"],
                         account["actorId"])
        # A second init on an existing profile must not reset it.
        code, _ = self.preview_for(self.profile, "init", "--name", "不应重置",
                                   "--port", str(self.port), "--ui-port", str(self.ui_port),
                                   expect=(2,))
        self.assertEqual(code, 2)
        self.assertEqual(sha256(self.profile / "data" / "preview.sqlite"), before)
        self.evidence.append({
            "name": "first-run-browser-and-restart", "result": "PASS",
            "setup": setup, "restartMessages": verify["messages"],
            "counts": counts, "repeatedInitRefused": True,
            "accountPreserved": True,
            "receipts": [str(setup_path), str(verify_path), str(disconnect_path)],
        })

    def test_wrong_code_account_isolation_and_permission_denial(self):
        self.build_install()
        self.start()
        # Wrong pairing code is rejected and does not create a session.
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.ui_port}/api/login",
            data=json.dumps({"code": "wrong-code"}).encode(),
            headers={"Content-Type": "application/json",
                     "Origin": f"http://127.0.0.1:{self.ui_port}"}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            opener.open(request, timeout=10)
        self.assertIn(caught.exception.code, (401, 403))
        # A second profile has its own account and cannot see the first group.
        second = self.base / "second profile"
        second_port, second_ui = free_port(), free_port()
        while second_ui == second_port:
            second_ui = free_port()
        _, body = self.preview_for(second, "init", "--name", "第二合成用户",
                                   "--port", str(second_port), "--ui-port", str(second_ui))
        self.assertTrue(body["ok"], body)
        _, body = self.preview_for(second, "start")
        self.assertTrue(body["ok"], body)
        session = self.login_http(second_ui, (second / "ui-code").read_text().strip())
        status, groups = self.rpc_http(session, second_ui, "groups", [])
        self.assertEqual(status, 200)
        self.assertEqual(groups["groups"], [])
        # Unknown participant is refused by the local fallback API.
        request = urllib.request.Request(
            f"http://127.0.0.1:{second_ui}/api/preview/groups",
            data=json.dumps({"name": "越权群", "participants": [str(uuid.uuid4())]}).encode(),
            headers={"Content-Type": "application/json",
                     "Origin": f"http://127.0.0.1:{second_ui}"}, method="POST")
        try:
            with session.open(request, timeout=10) as response:
                self.fail(f"unexpected permission success: {response.status}")
        except urllib.error.HTTPError as error:
            self.assertIn(error.code, (400, 403, 404))
        self.preview_for(second, "stop", expect=(0, 3))
        self.stop()
        self.evidence.append({
            "name": "wrong-code-isolation-denial", "result": "PASS",
            "wrongCodeRejected": True, "secondAccountGroups": 0,
            "permissionDenied": True,
        })

    def login_http(self, ui_port, code):
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        request = urllib.request.Request(
            f"http://127.0.0.1:{ui_port}/api/login",
            data=json.dumps({"code": code}).encode(),
            headers={"Content-Type": "application/json",
                     "Origin": f"http://127.0.0.1:{ui_port}"}, method="POST")
        with opener.open(request, timeout=10) as response:
            self.assertEqual(response.status, 200)
        return opener

    def rpc_http(self, opener, ui_port, action, args):
        request = urllib.request.Request(
            f"http://127.0.0.1:{ui_port}/api/rpc",
            data=json.dumps({"action": action, "args": args}).encode(),
            headers={"Content-Type": "application/json",
                     "Origin": f"http://127.0.0.1:{ui_port}"}, method="POST")
        try:
            with opener.open(request, timeout=10) as response:
                return response.status, json.loads(response.read().decode())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read().decode())

    def test_real_mode_first_run_with_deepseek_reply(self):
        if not os.environ.get("ANTHROPIC_BASE_URL") or not (
                os.environ.get("ANTHROPIC_AUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY")):
            self.skipTest("operator-approved model gateway unavailable")
        if not Path(os.environ.get("CINDY_PREVIEW_CLAUDE") or
                    "/media/data3/dengkw/ai-stack/bin/claude").is_file():
            self.skipTest("native Claude Code unavailable")
        self.build_install()
        marker = "REAL_FIRST_RUN_" + uuid.uuid4().hex[:10].upper()
        code, body = self.preview_for(
            self.profile, "init", "--name", "真实首次用户",
            "--port", str(self.port), "--ui-port", str(self.ui_port),
            "--real", "--claude", os.environ.get("CINDY_PREVIEW_CLAUDE") or
            "/media/data3/dengkw/ai-stack/bin/claude",
            "--partner", "DeepSeek 伙伴", expect=(0,))
        self.assertEqual(code, 0, body)
        self.assertTrue(body["ok"], body)
        _, started = self.preview_for(self.profile, "start")
        self.started = True
        self.assertTrue(started["ok"], started)
        self.assertEqual(started["real"]["model"],
                         "tencent-cloud/deepseek-v4.1-flash-1017[1m]")
        self.assertEqual(len(started["real"]["partners"]), 1)
        setup, setup_path = self.browser(
            "setup", self.ui_port, name="real-onboarding", real=True,
            task_text=marker)
        self.assertIn("真实模式", setup.get("modeBadge", ""))
        self.assertTrue(setup.get("realReply"), setup)
        self.assertIn(marker, setup.get("realReplyText", ""), setup)
        self.assertEqual(setup.get("task"), "real-reply")
        self.assertTrue(setup["steps"]["task"])
        deadline = time.monotonic() + 30
        receipt_rows = []
        receipt_paths = []
        while time.monotonic() < deadline:
            receipt_paths = sorted((self.profile / "logs").glob("runner-*-receipt.jsonl"))
            receipt_rows = []
            for path in receipt_paths:
                receipt_rows.extend(json.loads(line) for line in path.read_text().splitlines()
                                    if line.strip())
            if any(row.get("status") == "completed" and row.get("model") ==
                   "tencent-cloud/deepseek-v4.1-flash-1017[1m]" for row in receipt_rows):
                break
            time.sleep(0.5)
        self.assertTrue(any(row.get("status") == "completed" and row.get("model") ==
                            "tencent-cloud/deepseek-v4.1-flash-1017[1m]"
                            for row in receipt_rows), receipt_rows)
        artifacts = Path(os.environ.get("CINDY_ONBOARDING_ARTIFACTS") or self.base)
        artifacts.mkdir(mode=0o700, parents=True, exist_ok=True)
        kept_receipt = artifacts / "real-runner-receipt.jsonl"
        kept_receipt.write_bytes(b"".join(path.read_bytes() for path in receipt_paths))
        self.stop()
        self.start()
        _, started2 = self.preview_for(self.profile, "status")
        self.assertTrue(started2["ok"], started2)
        verify, verify_path = self.browser(
            "verify", self.ui_port, name="real-onboarding", real=True,
            task_text=marker)
        self.assertIn("真实模式", verify.get("modeBadge", ""))
        self.assertEqual(verify.get("group"), setup.get("group"))
        self.assertGreaterEqual(verify.get("messages", 0), 2)
        self.assertEqual(verify.get("task"), "restored")
        self.stop()
        self.evidence.append({
            "name": "real-mode-deepseek-browser-first-run",
            "result": "PASS",
            "model": "tencent-cloud/deepseek-v4.1-flash-1017[1m]",
            "group": setup.get("group"),
            "realReply": setup.get("realReply"),
            "restartVerified": True,
            "runnerReceipt": str(kept_receipt),
            "receipts": [str(setup_path), str(verify_path)],
        })

    @classmethod
    def tearDownClass(cls):
        target = os.environ.get("CINDY_ONBOARDING_EVIDENCE")
        if target and cls.evidence:
            path = Path(target)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_text(json.dumps(cls.evidence, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")


if __name__ == "__main__":
    unittest.main(verbosity=2)
