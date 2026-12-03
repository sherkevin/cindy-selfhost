"""G2: the S03 controls are served by the real preview Host, not a tests-only page.

The preview Host (selfhost/deploy/preview-ui-server.mjs) serves the feature
module; real headless Chromium logs in with the pairing code and clicks pause,
interject, resume, reopen, pause and stop against the real HTTP chat service.
"""

import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
import uuid
import urllib.request

from aiohttp.test_utils import TestClient, TestServer

from runner_api import RunnerAPI
from server import build_app
from store import Store, uid
from supervisor import Supervisor

HERE = Path(__file__).resolve()
HARNESS = HERE.parents[1] / "tests" / "harness"
RUNNER = HERE.parents[1] / "runner" / "text_runner.py"
PREVIEW = HERE.parents[1] / "deploy" / "preview-ui-server.mjs"
CHROME = Path("/media/data3/dengkw/projects/interaction-aware-agent-memory/env/playwright/"
              "chromium-1117/chrome-linux/chrome")


class RuntimeControlProduct(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory(dir="/media/data3/dengkw")
        self.addCleanup(self.folder.cleanup)
        root = Path(self.folder.name)
        self.path = root / "product.sqlite"
        self.store = Store(self.path)
        self.addCleanup(self.store.db.close)
        self.ctl = Supervisor(self.store)
        self.api = RunnerAPI(self.store)
        owner = self.store.create_user("Product owner")
        self.owner = owner
        with self.store.transaction(True):
            self.bot = self.store.register_bot(
                owner["actorId"], {"kind": "bot", "externalId": "product-worker", "name": "Product worker"}
            )["id"]
            self.project = self.ctl.create_project(owner["actorId"], "Product", [self.bot])["projectId"]
            self.room = self.ctl.create_room(
                self.ctl.project(self.project),
                {"name": "Product room", "leaderId": self.bot, "memberIds": [self.bot]},
            )["roomId"]
            _, self.manager = self.ctl.grant(self.project, "Product lead", "manager", 1)
            _, runner_token = self.api.grant(self.project, self.bot, 1)
        settings = root / "model.json"
        settings.write_text(json.dumps({
            "model": "synthetic-control",
            "env": {"ANTHROPIC_BASE_URL": "https://control.invalid",
                    "ANTHROPIC_API_KEY": "synthetic-no-real-credential"},
        }), encoding="utf-8")
        settings.chmod(0o600)
        binary = root / "fake-control"
        subprocess.run(["cc", "-O2", "-DSLEEP_SECONDS=15", "-o", str(binary),
                        str(HARNESS / "fake_control_claude.c")], check=True)
        binary.chmod(0o700)
        token = root / "runner.grant"
        token.write_text(runner_token, encoding="ascii")
        token.chmod(0o600)
        self.client = TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.origin = str(self.client.make_url("")).rstrip("/")
        config = root / "runner.json"
        config.write_text(json.dumps({
            "base_url": self.origin, "actor_id": self.bot, "members": {},
            "harness": "claude", "model": "synthetic-control", "binary": str(binary),
            "settings_file": str(settings), "role": "Product worker",
            "instructions": "Answer the operator task directly.", "project_files": False,
        }), encoding="utf-8")
        config.chmod(0o600)
        state = root / "runner-state"
        state.mkdir(mode=0o700)
        self.runner_log = (root / "runner.log").open("ab")
        self.addCleanup(self.runner_log.close)
        self.runner = subprocess.Popen(
            [sys.executable, str(RUNNER), "--config", str(config), "--state", str(state),
             "--token-file", str(token)],
            stdout=self.runner_log, stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONUNBUFFERED": "1"}, start_new_session=True)
        self.addAsyncCleanup(self.stop_runner)
        deferred = await self.call("POST", f"/conversations/{self.room}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "Plan from the product UI"}],
            "mentions": [], "deferExecution": True})
        self.plan = await self.call("POST", f"/conversations/{self.room}/plans", {
            "operationId": uid(), "sourceMessageId": deferred["id"], "organizerId": self.bot,
            "request": "Product plan", "steps": [{"botId": self.bot, "task": "Build"}]})
        await self.call("POST", f"/conversations/{self.room}/plans/{self.plan['id']}", {
            "operationId": uid(), "expectedRevision": self.plan["revision"], "action": "start"})
        await self.wait_running()
        code = "product-control-" + uid()[:8]
        account = root / "account.json"
        account.write_text(json.dumps({
            "token": self.owner["token"], "actorId": self.owner["actorId"], "name": "Product owner",
        }), encoding="utf-8")
        code_file = root / "code.txt"
        code_file.write_text(code, encoding="ascii")
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        ui_port = sock.getsockname()[1]
        sock.close()
        self.preview_log = (root / "preview.log").open("ab")
        self.addCleanup(self.preview_log.close)
        self.preview = subprocess.Popen(
            ["node", str(PREVIEW), "--base", self.origin, "--port", str(ui_port),
             "--account-file", str(account), "--code-file", str(code_file)],
            stdout=self.preview_log, stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONUNBUFFERED": "1"}, start_new_session=True)
        self.addAsyncCleanup(self.stop_preview)
        deadline = asyncio.get_running_loop().time() + 30
        while asyncio.get_running_loop().time() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{ui_port}/api/health", timeout=1) as response:
                    response.read()
                break
            except OSError:
                await asyncio.sleep(0.2)
        else:
            self.fail("preview Host did not start")
        self.ui_url = f"http://127.0.0.1:{ui_port}/"
        self.code = code
        self.shots = Path(os.environ.get("CINDY_TEST_TMP", self.folder.name)) / "shots"
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.debug_port = sock.getsockname()[1]
        sock.close()
        chrome_root = Path("/media/data3/dengkw") / ("t24ui-" + uuid.uuid4().hex[:8])
        chrome_root.mkdir(parents=True, exist_ok=True)
        self.addCleanup(lambda: __import__("shutil").rmtree(chrome_root, ignore_errors=True))
        chrome_log = (root / "chrome.log").open("ab")
        self.addCleanup(chrome_log.close)
        self.chrome = subprocess.Popen(
            [str(CHROME), "--headless=new", "--no-sandbox", "--disable-gpu",
             "--disable-dev-shm-usage", "--remote-debugging-port=" + str(self.debug_port),
             "--user-data-dir=" + str(chrome_root / "profile"), "about:blank"],
            stdout=chrome_log, stderr=subprocess.STDOUT,
            env={**os.environ, "TMPDIR": str(chrome_root)})
        self.addCleanup(self.stop_chrome)
        deadline = asyncio.get_running_loop().time() + 40
        while asyncio.get_running_loop().time() < deadline:
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{self.debug_port}/json/version", timeout=1) as response:
                    response.read()
                break
            except OSError:
                await asyncio.sleep(0.2)
        else:
            self.fail("Chromium DevTools did not start: " + (root / "chrome.log").read_text(errors="replace")[-2000:])

    async def call(self, method, path, body=None):
        async with self.client.request(
            method, "/v1" + path, json=body,
            headers={"Authorization": "Bearer " + self.owner["token"]},
        ) as response:
            data = await response.json()
            self.assertEqual(response.status, 200, data)
            return data

    async def wait_running(self):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 30
        while loop.time() < deadline:
            rows = await self.call("GET", f"/conversations/{self.room}/executions")
            if any(row["status"] == "running" for row in rows):
                return
            await asyncio.sleep(0.2)
        self.fail("runner did not claim the product task")

    def stop_runner(self):
        if self.runner.poll() is None:
            os.killpg(os.getpgid(self.runner.pid), 9)
        self.runner.wait(timeout=10)

    def stop_preview(self):
        if self.preview.poll() is None:
            os.killpg(os.getpgid(self.preview.pid), 9)
        self.preview.wait(timeout=10)

    def stop_chrome(self):
        if self.chrome.poll() is None:
            self.chrome.kill()
        self.chrome.wait(timeout=10)

    async def test_product_host_buttons_pause_interject_resume_stop_reopen(self):
        try:
            result = await asyncio.to_thread(subprocess.run, [
                "node", str(HARNESS / "preview_ui_control_drive.mjs"),
                "--cdp", f"http://127.0.0.1:{self.debug_port}", "--url", self.ui_url,
                "--code", self.code, "--room", self.room,
                "--shots", str(self.shots),
            ], capture_output=True, text=True, timeout=300)
        except subprocess.TimeoutExpired as error:
            self.fail("driver timeout stdout=%r stderr=%r" % (error.stdout, error.stderr))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertTrue(payload.get("ok"), payload)
        self.assertIn("(paused)", payload["paused"])
        self.assertTrue(payload["interjectionSeen"])
        self.assertIn("cancelled", payload["stopped"])
        shots = self.shots
        for name in ("paused", "completed", "stopped"):
            self.assertTrue((shots / (name + ".png")).is_file())
            self.assertGreater((shots / (name + ".png")).stat().st_size, 0)


if __name__ == "__main__":
    unittest.main()
