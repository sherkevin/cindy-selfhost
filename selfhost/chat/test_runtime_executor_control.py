"""S03 executor control: a real text runner pauses, takes a live interjection,
resumes, stops and survives a runner restart with the paid output persisted.

The native CLI is synthetic and sleeps so the operator action arrives while the
turn is running; the queue, HTTP service, runner loop and SQLite state are real.
"""

import asyncio
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from aiohttp.test_utils import TestClient, TestServer

from runner_api import RunnerAPI
from server import build_app
from store import Store, uid
from supervisor import Supervisor

HARNESS = Path(__file__).resolve().parents[1] / "tests" / "harness"
RUNNER = Path(__file__).resolve().parents[1] / "runner" / "text_runner.py"


class ExecutorControl(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root_env = os.environ.get("CINDY_TEST_ROOT")
        if root_env:
            Path(root_env).mkdir(parents=True, exist_ok=True)
        self.folder = tempfile.TemporaryDirectory(prefix="executor-control-", dir=root_env or None)
        self.addCleanup(self.folder.cleanup)
        root = Path(self.folder.name)
        self.path = root / "control.sqlite"
        self.store = Store(self.path)
        self.addCleanup(self.store.db.close)
        self.ctl = Supervisor(self.store)
        self.api = RunnerAPI(self.store)
        owner = self.store.create_user("Executor owner")
        self.owner = owner
        with self.store.transaction(True):
            self.bot = self.store.register_bot(
                owner["actorId"], {"kind": "bot", "externalId": "control-worker", "name": "Control worker"}
            )["id"]
            self.peer = self.store.register_bot(
                owner["actorId"], {"kind": "bot", "externalId": "control-peer", "name": "Control peer"}
            )["id"]
            self.project = self.ctl.create_project(owner["actorId"], "Control", [self.bot, self.peer])["projectId"]
            self.room = self.ctl.create_room(
                self.ctl.project(self.project),
                {"name": "Control room", "leaderId": self.bot, "memberIds": [self.bot, self.peer]},
            )["roomId"]
            _, self.manager = self.ctl.grant(self.project, "Control lead", "manager", 1)
            _, runner_token = self.api.grant(self.project, self.bot, 1)
        self.settings = root / "model.json"
        self.settings.write_text(json.dumps({
            "model": "synthetic-control",
            "env": {"ANTHROPIC_BASE_URL": "https://control.invalid",
                    "ANTHROPIC_API_KEY": "synthetic-no-real-credential"},
        }), encoding="utf-8")
        self.settings.chmod(0o600)
        self.binary = root / "fake-control"
        subprocess.run(
            ["cc", "-O2", "-o", str(self.binary), str(HARNESS / "fake_control_claude.c")],
            check=True,
        )
        self.binary.chmod(0o700)
        self.token = root / "runner.grant"
        self.token.write_text(runner_token, encoding="ascii")
        self.token.chmod(0o600)
        self.config = root / "runner.json"
        self.config.write_text(json.dumps({
            "base_url": "",
            "actor_id": self.bot,
            "members": {"peer": self.peer},
            "harness": "claude",
            "model": "synthetic-control",
            "binary": str(self.binary),
            "settings_file": str(self.settings),
            "role": "Control worker",
            "instructions": "Answer the operator's bounded task directly.",
            "project_files": False,
        }), encoding="utf-8")
        self.config.chmod(0o600)
        self.state = root / "runner-state"
        self.state.mkdir(mode=0o700)
        self.client = TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.origin = str(self.client.make_url("")).rstrip("/")
        config = json.loads(self.config.read_text(encoding="utf-8"))
        config["base_url"] = self.origin
        self.config.write_text(json.dumps(config), encoding="utf-8")
        self.config.chmod(0o600)
        self.log_path = root / "runner.log"
        self.runner_log = self.log_path.open("ab")
        self.extra_env = {}
        self.addCleanup(self.runner_log.close)
        self.runner = self.start_runner()
        self.addAsyncCleanup(self.stop_runner)

    def start_runner(self):
        return subprocess.Popen(
            [sys.executable, str(RUNNER), "--config", str(self.config), "--state", str(self.state),
             "--token-file", str(self.token)],
            stdout=self.runner_log, stderr=subprocess.STDOUT,
            env={**os.environ, **self.extra_env, "PYTHONUNBUFFERED": "1"},
            start_new_session=True,
        )

    async def stop_runner(self):
        if self.runner.poll() is None:
            os.killpg(os.getpgid(self.runner.pid), 9)
        self.runner.wait(timeout=10)

    async def call(self, method, path, body=None, *, status=200):
        async with self.client.request(
            method, "/v1" + path, json=body,
            headers={"Authorization": "Bearer " + self.owner["token"]},
        ) as response:
            data = await response.json()
            self.assertEqual(response.status, status, data)
            return data

    async def say(self, text, mentions=()):
        return await self.call("POST", f"/conversations/{self.room}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": text}],
            "mentions": list(mentions)})

    async def executions(self):
        return await self.call("GET", f"/conversations/{self.room}/executions")

    async def messages(self):
        return await self.call("GET", f"/conversations/{self.room}/messages?limit=100")

    async def wait(self, predicate, timeout=45, what="condition"):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            value = predicate()
            if asyncio.iscoroutine(value):
                value = await value
            if value:
                return value
            await asyncio.sleep(0.2)
        raise AssertionError("timed out waiting for " + what)

    def status_of(self, work_id):
        return self.store.db.execute("SELECT status FROM group_work WHERE id=?", (work_id,)).fetchone()[0]

    def paused_of(self, work_id):
        return self.store.db.execute("SELECT paused FROM group_work WHERE id=?", (work_id,)).fetchone()[0]

    def epoch_of(self, work_id):
        return self.store.db.execute("SELECT epoch FROM group_work WHERE id=?", (work_id,)).fetchone()[0]

    async def running(self, source):
        async def check():
            for row in await self.executions():
                if row["source_message_id"] == source["id"] and row["status"] == "running":
                    return row
            return None
        return await self.wait(check, what="running execution")

    async def wait_status(self, work_id, status):
        return await self.wait(
            lambda: asyncio.sleep(0, result=self.status_of(work_id) == status),
            what="execution " + status)

    async def control(self, work, action, status=200):
        return await self.call(
            "POST", f"/conversations/{self.room}/executions/{work['id']}/control?runEpoch={work['epoch']}",
            {"operationId": uid(), "action": action}, status=status)

    def paused_count(self):
        return self.log_path.read_text(encoding="utf-8", errors="replace").count('"status": "paused"')

    async def wait_paused(self, count):
        try:
            return await self.wait(lambda: self.paused_count() >= count, what="runner pause")
        except AssertionError:
            print("RUNNER LOG:\n" + self.log_path.read_text(encoding="utf-8", errors="replace"))
            print("WORK:", [dict(row) for row in self.store.db.execute(
                "SELECT id,status,paused,epoch,expires FROM group_work")])
            raise

    async def bot_outputs(self, marker):
        found = []
        for message in await self.messages():
            text = "".join(part.get("text", "") for part in message.get("content", [])
                           if part.get("type") == "text")
            if marker in text and message.get("authorId") == self.bot:
                found.append(message)
        return found

    async def wait_outputs(self, marker, count):
        return await self.wait(
            lambda: self._output_count_ready(marker, count), what=marker)

    async def _output_count_ready(self, marker, count):
        return len(await self.bot_outputs(marker)) >= count

    def fake_calls(self):
        logs = list((self.state / "sessions").glob("*/home/control-calls.log"))
        if not logs:
            return 0
        return sum(len(path.read_text().splitlines()) for path in logs)

    async def test_pause_interject_resume_stop_and_restart(self):
        first = await self.say("Take the first task", [self.bot])
        work = await self.running(first)
        await self.control(work, "pause")
        await self.wait_paused(1)
        # The paid answer is held: nothing is posted while paused.
        self.assertEqual(await self.bot_outputs("EXEC_OUTPUT"), [])
        await self.control(work, "resume")
        await self.wait_status(work["id"], "completed")
        await self.wait_outputs("EXEC_OUTPUT BASE", 1)
        self.assertEqual(len(await self.bot_outputs("EXEC_OUTPUT BASE")), 1)
        # A live interjection reaches the running executor: the same turn makes a
        # second native call and returns the updated answer, not a later claim.
        held = await self.call("POST", f"/conversations/{self.room}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "Plan it"}],
            "mentions": [], "deferExecution": True})
        plan = await self.call("POST", f"/conversations/{self.room}/plans", {
            "operationId": uid(), "sourceMessageId": held["id"], "organizerId": self.bot,
            "request": "Plan", "steps": [{"botId": self.bot, "task": "Build"}]})
        await self.call("POST", f"/conversations/{self.room}/plans/{plan['id']}", {
            "operationId": uid(), "expectedRevision": plan["revision"], "action": "start"})
        plan_work = await self.running(held)
        await self.call("POST", f"/conversations/{self.room}/plans/{plan['id']}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "Add the restart note"}],
            "mentions": [], "deferExecution": False})
        await self.wait_status(plan_work["id"], "completed")
        await self.wait_outputs("INTERJECTION_SEEN", 1)
        plan_after = (await self.call("GET", f"/conversations/{self.room}/plans?ids={plan['id']}"))[0]
        self.assertIn(plan_after["status"], ("waiting", "done"))
        self.assertEqual(len(plan_after["note_message_ids"]), 1)
        self.assertEqual(len(await self.bot_outputs("EXEC_OUTPUT BASE")), 1)
        # A stop while paused leaves no answer and settles the run.
        stopped = await self.say("Stop this one", [self.bot])
        paused_work = await self.running(stopped)
        await self.control(paused_work, "pause")
        await self.wait_paused(2)
        await self.control(paused_work, "stop")
        await self.wait_status(paused_work["id"], "cancelled")
        self.assertEqual(len(await self.bot_outputs("EXEC_OUTPUT BASE")), 1)
        # A new requirement after the stop reopens work normally.
        await self.say("After the stop", [self.bot])
        await self.wait_outputs("EXEC_OUTPUT BASE", 2)
        # Restart: the paused paid answer is persisted in the runner job row and
        # posted after the same work is reclaimed; the native CLI is not called again.
        restart_source = await self.say("Restart me", [self.bot])
        restart_work = await self.running(restart_source)
        await self.control(restart_work, "pause")
        await self.wait_paused(3)
        before = self.fake_calls()
        await self.stop_runner()
        self.store.db.execute("UPDATE group_work SET expires=0 WHERE id=?", (restart_work["id"],))
        self.runner = self.start_runner()
        # The reclaim keeps the pause: the new executor may not publish the held answer
        # until the owner explicitly resumes it.
        await self.wait(
            lambda: self.epoch_of(restart_work["id"]) >= 2
            and self.status_of(restart_work["id"]) == "running", what="lease reclaim")
        await asyncio.sleep(1.5)
        self.assertEqual(self.paused_of(restart_work["id"]), 1)
        self.assertEqual(len(await self.bot_outputs("EXEC_OUTPUT BASE")), 2)
        self.assertEqual(self.fake_calls(), before)
        current = next(row for row in await self.executions() if row["id"] == restart_work["id"])
        await self.control(current, "resume")
        await self.wait_status(restart_work["id"], "completed")
        await self.wait_outputs("EXEC_OUTPUT BASE", 3)
        self.assertEqual(self.fake_calls(), before)


    async def test_paused_plan_interjection_is_processed_and_published_once(self):
        held = await self.call("POST", f"/conversations/{self.room}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "Paused interjection task"}],
            "mentions": [], "deferExecution": True})
        plan = await self.call("POST", f"/conversations/{self.room}/plans", {
            "operationId": uid(), "sourceMessageId": held["id"], "organizerId": self.bot,
            "request": "Paused interjection plan", "steps": [{"botId": self.bot, "task": "Build"}]})
        await self.call("POST", f"/conversations/{self.room}/plans/{plan['id']}", {
            "operationId": uid(), "expectedRevision": plan["revision"], "action": "start"})
        work = await self.running(held)
        await self.control(work, "pause")
        await self.wait_paused(1)
        note = await self.call("POST", f"/conversations/{self.room}/plans/{plan['id']}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "arrived while paused"}],
            "mentions": [], "deferExecution": False})
        self.assertTrue(note["id"])
        self.assertEqual(len(await self.bot_outputs("EXEC_OUTPUT")), 0)
        await self.control(work, "resume")
        await self.wait_status(work["id"], "completed")
        await self.wait_outputs("EXEC_OUTPUT INTERJECTION_SEEN", 1)
        self.assertEqual(len(await self.bot_outputs("EXEC_OUTPUT BASE")), 0)
        self.assertEqual(len(await self.bot_outputs("EXEC_OUTPUT INTERJECTION_SEEN")), 1)
        self.assertEqual(self.fake_calls(), 2)
        handled = self.store.db.execute(
            "SELECT handled FROM group_plan_notes WHERE plan=?", (plan["id"],)).fetchone()[0]
        self.assertEqual(handled, 1)
        plan_after = (await self.call("GET", f"/conversations/{self.room}/plans?ids={plan['id']}"))[0]
        self.assertEqual(plan_after["status"], "done")

    async def test_paused_reclaim_interjection_is_processed_and_published_once(self):
        held = await self.call("POST", f"/conversations/{self.room}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "Paused reclaim task"}],
            "mentions": [], "deferExecution": True})
        plan = await self.call("POST", f"/conversations/{self.room}/plans", {
            "operationId": uid(), "sourceMessageId": held["id"], "organizerId": self.bot,
            "request": "Paused reclaim plan", "steps": [{"botId": self.bot, "task": "Build"}]})
        await self.call("POST", f"/conversations/{self.room}/plans/{plan['id']}", {
            "operationId": uid(), "expectedRevision": plan["revision"], "action": "start"})
        work = await self.running(held)
        await self.control(work, "pause")
        await self.wait_paused(1)
        await self.stop_runner()
        self.store.db.execute("UPDATE group_work SET expires=0 WHERE id=?", (work["id"],))
        self.runner = self.start_runner()
        await self.wait(
            lambda: self.epoch_of(work["id"]) >= 2 and self.status_of(work["id"]) == "running",
            what="lease reclaim after pause")
        await self.wait_paused(2)
        note = await self.call("POST", f"/conversations/{self.room}/plans/{plan['id']}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "arrived after reclaim"}],
            "mentions": [], "deferExecution": False})
        self.assertTrue(note["id"])
        self.assertEqual(len(await self.bot_outputs("EXEC_OUTPUT")), 0)
        current = next(row for row in await self.executions() if row["id"] == work["id"])
        await self.control(current, "resume")
        await self.wait_status(work["id"], "completed")
        await self.wait_outputs("EXEC_OUTPUT INTERJECTION_SEEN", 1)
        self.assertEqual(len(await self.bot_outputs("EXEC_OUTPUT BASE")), 0)
        self.assertEqual(len(await self.bot_outputs("EXEC_OUTPUT INTERJECTION_SEEN")), 1)
        self.assertEqual(self.fake_calls(), 2)
        handled = self.store.db.execute(
            "SELECT handled FROM group_plan_notes WHERE plan=?", (plan["id"],)).fetchone()[0]
        self.assertEqual(handled, 1)
        plan_after = (await self.call("GET", f"/conversations/{self.room}/plans?ids={plan['id']}"))[0]
        self.assertEqual(plan_after["status"], "done")

    async def test_second_pause_during_completion_keeps_second_interjection(self):
        held = await self.call("POST", f"/conversations/{self.room}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "Completion window task"}],
            "mentions": [], "deferExecution": True})
        plan = await self.call("POST", f"/conversations/{self.room}/plans", {
            "operationId": uid(), "sourceMessageId": held["id"], "organizerId": self.bot,
            "request": "Completion window plan", "steps": [{"botId": self.bot, "task": "Build"}]})
        await self.call("POST", f"/conversations/{self.room}/plans/{plan['id']}", {
            "operationId": uid(), "expectedRevision": plan["revision"], "action": "start"})
        work = await self.running(held)
        await self.control(work, "pause")
        await self.wait_paused(1)
        first = await self.call("POST", f"/conversations/{self.room}/plans/{plan['id']}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "first note"}],
            "mentions": [], "deferExecution": False})
        self.assertTrue(first["id"])
        await self.control(work, "resume")
        # Let the first interjection start a native turn, then pause while it is running.
        await self.wait(lambda: self.fake_calls() >= 2, what="first interjection native turn")
        await self.control(work, "pause")
        await self.wait_paused(2)
        second = await self.call("POST", f"/conversations/{self.room}/plans/{plan['id']}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "second note"}],
            "mentions": [], "deferExecution": False})
        self.assertTrue(second["id"])
        current = next(row for row in await self.executions() if row["id"] == work["id"])
        await self.control(current, "resume")
        await self.wait_status(work["id"], "completed")
        await self.wait_outputs("EXEC_OUTPUT INTERJECTION_SEEN", 1)
        self.assertEqual(len(await self.bot_outputs("EXEC_OUTPUT BASE")), 0)
        self.assertEqual(len(await self.bot_outputs("EXEC_OUTPUT INTERJECTION_SEEN")), 1)
        self.assertEqual(self.fake_calls(), 3)
        handled = [row[0] for row in self.store.db.execute(
            "SELECT handled FROM group_plan_notes WHERE plan=? ORDER BY rowid", (plan["id"],))]
        self.assertEqual(handled, [1, 1])
        plan_after = (await self.call("GET", f"/conversations/{self.room}/plans?ids={plan['id']}"))[0]
        self.assertEqual(plan_after["status"], "done")

    async def test_reclaim_then_late_pause_completion_interjection(self):
        held = await self.call("POST", f"/conversations/{self.room}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "Reclaim late pause task"}],
            "mentions": [], "deferExecution": True})
        plan = await self.call("POST", f"/conversations/{self.room}/plans", {
            "operationId": uid(), "sourceMessageId": held["id"], "organizerId": self.bot,
            "request": "Reclaim late pause plan", "steps": [{"botId": self.bot, "task": "Build"}]})
        await self.call("POST", f"/conversations/{self.room}/plans/{plan['id']}", {
            "operationId": uid(), "expectedRevision": plan["revision"], "action": "start"})
        work = await self.running(held)
        await self.control(work, "pause")
        await self.wait_paused(1)
        await self.stop_runner()
        self.store.db.execute("UPDATE group_work SET expires=0 WHERE id=?", (work["id"],))
        self.runner = self.start_runner()
        await self.wait(
            lambda: self.epoch_of(work["id"]) >= 2 and self.status_of(work["id"]) == "running",
            what="lease reclaim after pause")
        await self.wait_paused(2)
        current = next(row for row in await self.executions() if row["id"] == work["id"])
        await self.control(current, "resume")
        # Re-pause in the completion window, after the reclaimed runner has no claim note.
        current = next(row for row in await self.executions() if row["id"] == work["id"])
        await self.control(current, "pause")
        await self.wait_paused(3)
        note = await self.call("POST", f"/conversations/{self.room}/plans/{plan['id']}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "late after reclaim"}],
            "mentions": [], "deferExecution": False})
        self.assertTrue(note["id"])
        current = next(row for row in await self.executions() if row["id"] == work["id"])
        await self.control(current, "resume")
        await self.wait_status(work["id"], "completed")
        await self.wait_outputs("EXEC_OUTPUT INTERJECTION_SEEN", 1)
        self.assertEqual(len(await self.bot_outputs("EXEC_OUTPUT BASE")), 0)
        self.assertEqual(len(await self.bot_outputs("EXEC_OUTPUT INTERJECTION_SEEN")), 1)
        self.assertEqual(self.fake_calls(), 2)
        handled = self.store.db.execute(
            "SELECT handled FROM group_plan_notes WHERE plan=?", (plan["id"],)).fetchone()[0]
        self.assertEqual(handled, 1)
        plan_after = (await self.call("GET", f"/conversations/{self.room}/plans?ids={plan['id']}"))[0]
        self.assertEqual(plan_after["status"], "done")

    async def test_reclaim_held_answer_preserves_actor_mentions(self):
        custom = self.binary.parent / "fake-mention"
        subprocess.run(
            ["cc", "-O2", r'-DFAKE_MENTION="[\\\"peer\\\"]"', "-o", str(custom),
             str(HARNESS / "fake_control_claude.c")], check=True)
        custom.chmod(0o700)
        config = json.loads(self.config.read_text(encoding="utf-8"))
        config["binary"] = str(custom)
        self.config.write_text(json.dumps(config), encoding="utf-8")
        self.config.chmod(0o600)
        await self.stop_runner()
        self.runner = self.start_runner()
        held = await self.call("POST", f"/conversations/{self.room}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "Mentioned restart task"}],
            "mentions": [], "deferExecution": True})
        plan = await self.call("POST", f"/conversations/{self.room}/plans", {
            "operationId": uid(), "sourceMessageId": held["id"], "organizerId": self.bot,
            "request": "Mentioned restart plan", "steps": [{"botId": self.bot, "task": "Build"}]})
        await self.call("POST", f"/conversations/{self.room}/plans/{plan['id']}", {
            "operationId": uid(), "expectedRevision": plan["revision"], "action": "start"})
        work = await self.running(held)
        await self.control(work, "pause")
        await self.wait_paused(1)
        await self.stop_runner()
        self.store.db.execute("UPDATE group_work SET expires=0 WHERE id=?", (work["id"],))
        self.runner = self.start_runner()
        await self.wait(
            lambda: self.epoch_of(work["id"]) >= 2 and self.status_of(work["id"]) == "running",
            what="lease reclaim after pause")
        current = next(row for row in await self.executions() if row["id"] == work["id"])
        await self.control(current, "resume")
        await self.wait_status(work["id"], "completed")
        await self.wait_outputs("EXEC_OUTPUT BASE", 1)
        local = sqlite3.connect(self.state / "worker.sqlite")
        saved = local.execute("SELECT mentions,status FROM jobs WHERE id=?", (work["id"],)).fetchone()
        local.close()
        self.assertEqual(json.loads(saved[0]), [self.peer])
        self.assertIn(saved[1], ("ready", "completed"))
        plan_after = (await self.call("GET", f"/conversations/{self.room}/plans?ids={plan['id']}"))[0]
        self.assertEqual(plan_after["status"], "done")
        self.assertEqual(self.fake_calls(), 1)


if __name__ == "__main__":
    unittest.main()
