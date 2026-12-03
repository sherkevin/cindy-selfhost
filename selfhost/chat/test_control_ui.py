"""G2: the feature-specific control adapter is operated by a real headless
browser against the real HTTP service: pause, interject, resume, stop and reopen
with the status/result shown by the buttons."""

import asyncio
import functools
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request

from aiohttp.test_utils import TestClient, TestServer

from runner_api import RunnerAPI
from server import build_app
from store import Store, uid
from supervisor import Supervisor

HARNESS = Path(__file__).resolve().parents[1] / "tests" / "harness"
RUNNER = Path(__file__).resolve().parents[1] / "runner" / "text_runner.py"
CHROME = Path("/media/data3/dengkw/projects/interaction-aware-agent-memory/env/playwright/"
              "chromium-1117/chrome-linux/chrome")


class ControlUI(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root_env = os.environ.get("CINDY_TEST_ROOT")
        if root_env:
            Path(root_env).mkdir(parents=True, exist_ok=True)
        self.folder = tempfile.TemporaryDirectory(prefix="control-ui-", dir=root_env or None)
        self.addCleanup(self.folder.cleanup)
        root = Path(self.folder.name)
        self.path = root / "ui.sqlite"
        self.store = Store(self.path)
        self.addCleanup(self.store.db.close)
        self.ctl = Supervisor(self.store)
        self.api = RunnerAPI(self.store)
        owner = self.store.create_user("UI owner")
        self.owner = owner
        with self.store.transaction(True):
            self.bot = self.store.register_bot(
                owner["actorId"], {"kind": "bot", "externalId": "ui-worker", "name": "UI worker"}
            )["id"]
            self.project = self.ctl.create_project(owner["actorId"], "UI", [self.bot])["projectId"]
            self.room = self.ctl.create_room(
                self.ctl.project(self.project),
                {"name": "UI room", "leaderId": self.bot, "memberIds": [self.bot]},
            )["roomId"]
            _, self.manager = self.ctl.grant(self.project, "UI lead", "manager", 1)
            _, runner_token = self.api.grant(self.project, self.bot, 1)
        settings = root / "model.json"
        settings.write_text(json.dumps({
            "model": "synthetic-control",
            "env": {"ANTHROPIC_BASE_URL": "https://control.invalid",
                    "ANTHROPIC_API_KEY": "synthetic-no-real-credential"},
        }), encoding="utf-8")
        settings.chmod(0o600)
        binary = root / "fake-control"
        subprocess.run(["cc", "-O2", "-DSLEEP_SECONDS=6", "-o", str(binary),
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
            "settings_file": str(settings), "role": "UI worker",
            "instructions": "Answer the operator task directly.", "project_files": False,
        }), encoding="utf-8")
        config.chmod(0o600)
        state = root / "runner-state"
        state.mkdir(mode=0o700)
        self.runner_log = (root / "runner.log").open("ab")
        self.addCleanup(self.runner_log.close)
        # A plan step gives the UI a real interjection target.
        deferred = await self.call("POST", f"/conversations/{self.room}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "Plan from the UI"}],
            "mentions": [], "deferExecution": True})
        self.plan = await self.call("POST", f"/conversations/{self.room}/plans", {
            "operationId": uid(), "sourceMessageId": deferred["id"], "organizerId": self.bot,
            "request": "UI plan", "steps": [{"botId": self.bot, "task": "Build"}]})
        await self.call("POST", f"/conversations/{self.room}/plans/{self.plan['id']}", {
            "operationId": uid(), "expectedRevision": self.plan["revision"], "action": "start"})
        # Serve the adapter page; the browser is allowed cross-origin for this isolated test.
        handler = functools.partial(SimpleHTTPRequestHandler, directory=str(HARNESS))
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        ui_port = self.httpd.server_address[1]
        query = "?" + "&".join([
            "chat=" + self.origin, "token=" + self.owner["token"], "room=" + self.room,
            "plan=" + self.plan["id"], "bot=" + self.bot])
        self.ui_url = f"http://127.0.0.1:{ui_port}/control-ui.html{query}"
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.debug_port = sock.getsockname()[1]
        sock.close()
        chrome_root = root / "chrome"
        chrome_root.mkdir(mode=0o700)
        self.chrome = subprocess.Popen(
            [str(CHROME), "--headless=new", "--no-sandbox", "--disable-gpu",
             "--disable-dev-shm-usage", "--disable-web-security", "--remote-allow-origins=*",
             "--remote-debugging-port=" + str(self.debug_port),
             "--user-data-dir=" + str(chrome_root / "profile"), "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            # Keep Chromium's Unix socket path short even under a deeply nested test root.
            cwd=chrome_root, env={**os.environ, "TMPDIR": "."})
        self.addCleanup(self.stop_chrome)
        deadline = asyncio.get_running_loop().time() + 20
        while asyncio.get_running_loop().time() < deadline:
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{self.debug_port}/json/version", timeout=1) as response:
                    response.read()
                break
            except OSError:
                await asyncio.sleep(0.2)
        else:
            self.fail("Chromium DevTools did not start")
        self.runner = subprocess.Popen(
            [sys.executable, str(RUNNER), "--config", str(config), "--state", str(state),
             "--token-file", str(token)],
            stdout=self.runner_log, stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONUNBUFFERED": "1"}, start_new_session=True)
        self.addAsyncCleanup(self.stop_runner)
        await self.wait_running()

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
        self.fail("runner did not claim the UI task")

    def stop_runner(self):
        if self.runner.poll() is None:
            os.killpg(os.getpgid(self.runner.pid), 9)
        self.runner.wait(timeout=10)

    def stop_chrome(self):
        if self.chrome.poll() is None:
            self.chrome.kill()
        self.chrome.wait(timeout=10)

    async def test_browser_buttons_pause_interject_resume_stop_reopen(self):
        try:
            result = await asyncio.to_thread(subprocess.run, [
                "node", str(HARNESS / "control_ui_drive.mjs"),
                "--cdp", f"http://127.0.0.1:{self.debug_port}", "--url", self.ui_url,
            ], capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired as error:
            self.fail("driver timeout stdout=%r stderr=%r" % (error.stdout, error.stderr))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertTrue(payload.get("ok"), payload)
        self.assertEqual(payload["paused"], "running")
        self.assertIn("INTERJECTION_SEEN", payload["answer"])
        self.assertEqual(payload["stopped"], "cancelled")


if __name__ == "__main__":
    unittest.main()
