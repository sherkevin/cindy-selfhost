"""Optional room restriction on manually issued project bot runner grants.

The fixtures use two own local rooms for the same partner, distinct tasks, a
project-wide grant, revocation, an old database without the column, and the
recruitment slot room. Only self-hosted loopback SQLite/HTTP is used.
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from aiohttp.test_utils import TestClient, TestServer

from runner_api import RUNNER_ROUTE, RunnerAPI
from server import build_app
from store import Store, uid
from supervisor import Supervisor


class ScopedRunnerGrants(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "scoped.sqlite"
        self.store = Store(self.path)
        self.addCleanup(self.store.db.close)
        self.control = Supervisor(self.store)
        self.runners = RunnerAPI(self.store)
        self.owner = self.store.create_user("Owner")
        owner = self.owner["actorId"]
        with self.store.transaction(True):
            self.bot = self.store.register_bot(
                owner, {"kind": "bot", "externalId": "engineer", "name": "Engineer"}
            )["id"]
            self.peer = self.store.register_bot(
                owner, {"kind": "bot", "externalId": "reviewer", "name": "Reviewer"}
            )["id"]
            self.stranger = self.store.register_bot(
                owner, {"kind": "bot", "externalId": "stranger", "name": "Stranger"}
            )["id"]
            self.project = self.control.create_project(
                owner, "Scoped", [self.bot, self.peer, self.stranger]
            )["projectId"]
            self.other_project = self.control.create_project(
                owner, "Other", [self.bot]
            )["projectId"]
            self.room_a = self.create_room(self.project, "Room A", [self.bot, self.peer])
            self.room_b = self.create_room(self.project, "Room B", [self.bot, self.peer])
            # The peer leads the lifecycle room, so the target bot can be banned there.
            self.lifecycle_room = self.create_room(
                self.project, "Lifecycle", [self.bot, self.peer], leader=self.peer
            )
            self.other_room = self.create_room(self.other_project, "Other room", [self.bot])
            self.scoped, self.token_scoped = self.runners.grant(
                self.project, self.bot, room=self.room_a
            )
            self.scoped_b, self.token_scoped_b = self.runners.grant(
                self.project, self.bot, room=self.room_b
            )
            self.lifecycle, self.token_lifecycle = self.runners.grant(
                self.project, self.bot, room=self.lifecycle_room
            )
            self.wide, self.token_wide = self.runners.grant(self.project, self.bot)
        self.client = await self.open_service()

    def create_room(self, project, name, members, leader=None):
        return self.control.create_room(
            self.control.project(project),
            {"name": name, "leaderId": leader or self.bot, "memberIds": members},
        )["roomId"]

    async def open_service(self):
        client = TestClient(TestServer(build_app(self.path)))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    def post(self, room, text, mentions=(), thread=None):
        with self.store.transaction(True):
            return self.store.post(
                room,
                self.owner["actorId"],
                {
                    "content": [{"type": "text", "text": text}],
                    "mentions": list(mentions),
                    "threadRootId": thread,
                },
            )

    async def call(self, method, path, token, expected=200, body=None, query=None, headers=None):
        auth = {"Authorization": "Bearer " + token, **(headers or {})}
        async with self.client.request(
            method, path, headers=auth, json=body, params=query
        ) as response:
            value = await response.json()
            self.assertEqual(response.status, expected, value)
            return value

    async def claim(self, token, op="claim", worker="worker", status=200):
        response = await self.call(
            "POST",
            RUNNER_ROUTE + "/claim",
            token,
            status,
            {"executorId": worker, "operationId": op},
        )
        return response.get("execution")

    async def context(self, task, token, status=200, worker="worker"):
        return await self.call(
            "GET",
            RUNNER_ROUTE + "/executions/" + task["id"] + "/context",
            token,
            status,
            query={"executorId": worker, "epoch": str(task["epoch"])},
        )

    async def update(self, task, action, token, op, status=200, worker="worker", **params):
        return await self.call(
            "POST",
            RUNNER_ROUTE + "/executions/" + task["id"],
            token,
            status,
            {"executorId": worker, "epoch": task["epoch"], "operationId": op, "action": action, **params},
        )

    async def test_selected_room_grant_claims_only_that_room(self):
        task_a = self.post(self.room_a, "Room A work", [self.bot])
        task_b = self.post(self.room_b, "Room B work", [self.bot])
        first = await self.claim(self.token_scoped)
        self.assertEqual(first["source_message_id"], task_a["id"])
        self.assertEqual(first["conversation_id"], self.room_a)
        # The other room stays out of the selected-room claim.
        self.assertIsNone(await self.claim(self.token_scoped, op="scoped-empty"))
        wide = await self.claim(self.token_wide, op="wide-claim")
        self.assertEqual(wide["source_message_id"], task_b["id"])
        self.assertEqual(wide["conversation_id"], self.room_b)
        # A selected-room grant cannot read or settle the other room's execution.
        await self.context(wide, self.token_scoped, 404)
        await self.update(wide, "complete", self.token_scoped, "scoped-foreign", 404)
        data = await self.context(first, self.token_scoped)
        self.assertEqual(data["room"]["id"], self.room_a)
        await self.update(first, "complete", self.token_scoped, "scoped-complete")
        await self.update(wide, "complete", self.token_wide, "wide-complete")

    async def test_selected_room_grant_history_and_results(self):
        root = self.post(self.room_a, "Room A root")
        self.post(self.room_b, "Room B only")
        trigger = self.post(self.room_a, "Room A work", [self.bot], thread=root["id"])
        task = await self.claim(self.token_scoped)
        self.assertEqual(task["source_message_id"], trigger["id"])
        data = await self.context(task, self.token_scoped)
        texts = [block["text"] for message in data["history"] for block in message["content"]]
        self.assertIn("Room A root", texts)
        self.assertNotIn("Room B only", texts)
        self.assertTrue(all(message["threadRootId"] == root["id"] for message in data["history"][1:]))
        await self.update(task, "complete", self.token_scoped, "scoped-thread")
        # A main-room result stays in the selected room.
        main = self.post(self.room_a, "Room A main", [self.bot])
        task = await self.claim(self.token_scoped, op="main")
        self.assertEqual(task["source_message_id"], main["id"])
        before_b = len(self.store.page(self.room_b, {}))
        await self.update(
            task, "complete", self.token_scoped, "scoped-reply",
            content=[{"type": "text", "text": "Room A result"}],
        )
        self.assertEqual(len(self.store.page(self.room_b, {})), before_b)
        room_a_texts = [
            block["text"]
            for message in self.store.page(self.room_a, {})
            for block in message["content"]
        ]
        self.assertIn("Room A result", room_a_texts)

    async def test_revocation_and_expiry(self):
        self.post(self.room_a, "Work", [self.bot])
        self.runners.revoke(self.project, self.scoped["grantId"])
        await self.claim(self.token_scoped, status=401)
        self.assertIsNotNone(await self.claim(self.token_wide, op="wide-after-revoke"))
        with self.store.transaction(True):
            _, expired = self.runners.grant(self.project, self.bot, room=self.room_a)
        self.store.db.execute(
            "UPDATE runner_grants SET expires=? WHERE id=?",
            (int(time.time()) - 1, self.runners.identify(expired)["id"]),
        )
        await self.claim(expired, status=401)

    async def test_member_removal_blocks_use_and_idempotent_paths(self):
        task = self.post(self.room_a, "Removable", [self.bot])
        claimed = await self.claim(self.token_scoped)
        self.assertEqual(claimed["source_message_id"], task["id"])
        await self.update(claimed, "complete", self.token_scoped, "member-complete")
        # Replaying the same completion before removal is idempotent.
        self.assertEqual(
            await self.update(claimed, "complete", self.token_scoped, "member-complete"), {}
        )
        queued = self.post(self.room_a, "Queued before removal", [self.bot])
        with self.store.transaction(True):
            self.store.db.execute(
                "DELETE FROM members WHERE room=? AND actor=?", (self.room_a, self.bot)
            )
        # The gate refuses every action, including the stored receipt.
        refused = await self.update(claimed, "complete", self.token_scoped, "member-complete", 403)
        self.assertEqual(refused["error"]["code"], "ROOM_NOT_AUTHORIZED")
        refused = await self.context(claimed, self.token_scoped, 403)
        self.assertEqual(refused["error"]["code"], "ROOM_NOT_AUTHORIZED")
        refused = await self.call(
            "POST", RUNNER_ROUTE + "/claim", self.token_scoped, 403,
            {"executorId": "worker", "operationId": "after-removal"},
        )
        self.assertEqual(refused["error"]["code"], "ROOM_NOT_AUTHORIZED")
        # No queued turn in the selected room is claimable after removal.
        self.assertEqual(
            self.store.work.list_room(self.room_a)[0]["source_message_id"], queued["id"]
        )
        # Another authorized room still operates for the same bot.
        self.post(self.room_b, "Other room work", [self.bot])
        self.assertEqual(
            (await self.claim(self.token_scoped_b, op="other-room"))["conversation_id"], self.room_b
        )

    async def test_public_leave_and_ban_deny_room_grant_while_another_room_operates(self):
        token = self.token_lifecycle
        task = self.post(self.lifecycle_room, "Lifecycle work", [self.bot])
        claimed = await self.claim(token)
        self.assertEqual(claimed["source_message_id"], task["id"])
        # Leave through the normal group membership API (owner acts as the bot).
        await self.call(
            "POST", f"/v1/conversations/{self.lifecycle_room}/members", self.owner["token"], 200,
            {"operationId": uid(), "action": "leave", "actorId": self.bot},
            headers={"X-Chat-Actor": self.bot},
        )
        await self.assert_room_grant_denied(token, claimed)
        # Another room with its own grant still operates for the same bot.
        other = self.post(self.room_b, "Room B work", [self.bot])
        claimed_b = await self.claim(self.token_scoped_b, op="room-b")
        self.assertEqual(claimed_b["source_message_id"], other["id"])
        await self.update(claimed_b, "complete", self.token_scoped_b, "room-b-complete")
        # Rejoin, then ban through the same public API.
        await self.call(
            "POST", f"/v1/conversations/{self.lifecycle_room}/members", self.owner["token"], 200,
            {"operationId": uid(), "action": "invite", "actorId": self.bot},
        )
        rejoined = self.post(self.lifecycle_room, "After rejoin", [self.bot])
        reclaimed = await self.claim(token, op="rejoined")
        self.assertEqual(reclaimed["source_message_id"], rejoined["id"])
        await self.call(
            "POST", f"/v1/conversations/{self.lifecycle_room}/members", self.owner["token"], 200,
            {"operationId": uid(), "action": "ban", "actorId": self.bot},
        )
        await self.assert_room_grant_denied(token, reclaimed)
        # The other room still operates.
        still = self.post(self.room_b, "Room B still", [self.bot])
        self.assertEqual(
            (await self.claim(self.token_scoped_b, op="room-b-2"))["source_message_id"], still["id"]
        )

    async def assert_room_grant_denied(self, token, task):
        refused = await self.call(
            "POST", RUNNER_ROUTE + "/claim", token, 403,
            {"executorId": "worker", "operationId": "denied-claim"},
        )
        self.assertEqual(refused["error"]["code"], "ROOM_NOT_AUTHORIZED")
        refused = await self.call(
            "GET", RUNNER_ROUTE + "/executions/" + task["id"] + "/context", token, 403,
            query={"executorId": "worker", "epoch": str(task["epoch"])},
        )
        self.assertEqual(refused["error"]["code"], "ROOM_NOT_AUTHORIZED")
        refused = await self.call(
            "POST", RUNNER_ROUTE + "/executions/" + task["id"], token, 403,
            {"executorId": "worker", "epoch": task["epoch"],
             "operationId": "denied-complete", "action": "complete"},
        )
        self.assertEqual(refused["error"]["code"], "ROOM_NOT_AUTHORIZED")

    def test_old_database_gains_room_column_and_keeps_projectwide(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "old.sqlite"
            store = Store(path)
            try:
                control = Supervisor(store)
                api = RunnerAPI(store)
                owner = store.create_user("Owner")["actorId"]
                with store.transaction(True):
                    bot = store.register_bot(
                        owner, {"kind": "bot", "externalId": "legacy", "name": "Legacy"}
                    )["id"]
                    project = control.create_project(owner, "Legacy", [bot])["projectId"]
                    room = control.create_room(
                        control.project(project),
                        {"name": "Legacy room", "leaderId": bot, "memberIds": [bot]},
                    )["roomId"]
                    _, wide = api.grant(project, bot)
                store.db.execute("ALTER TABLE runner_grants DROP COLUMN room")
            finally:
                store.db.close()
            upgraded = Store(path)
            try:
                api = RunnerAPI(upgraded)
                columns = {row[1] for row in upgraded.db.execute("PRAGMA table_info(runner_grants)")}
                self.assertIn("room", columns)
                self.assertIsNone(api.identify(wide)["room"])
                with upgraded.transaction(True):
                    _, scoped = api.grant(project, bot, room=room)
                self.assertEqual(api.identify(scoped)["room"], room)
            finally:
                upgraded.db.close()

    async def test_cli_grant_room_validation(self):
        cli = [sys.executable, str(Path(__file__).with_name("runner_api.py")), "--db", str(self.path)]
        target = self.path.with_name("scoped.token")
        missing = subprocess.run(
            cli + ["grant", self.project, self.bot, "--room", "missing-room", "--token-file", str(target)],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("ROOM_NOT_FOUND", missing.stderr)
        self.assertFalse(target.exists())
        foreign = subprocess.run(
            cli + ["grant", self.project, self.bot, "--room", self.other_room, "--token-file", str(target)],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(foreign.returncode, 0)
        self.assertIn("ROOM_NOT_FOUND", foreign.stderr)
        not_member = subprocess.run(
            cli + ["grant", self.project, self.stranger, "--room", self.room_a, "--token-file", str(target)],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(not_member.returncode, 0)
        self.assertIn("BOT_NOT_IN_ROOM", not_member.stderr)
        self.assertFalse(target.exists())
        granted = subprocess.run(
            cli + ["grant", self.project, self.bot, "--room", self.room_a, "--token-file", str(target)],
            capture_output=True,
            text=True,
            check=True,
        )
        receipt = json.loads(granted.stdout)
        self.assertEqual(receipt["roomId"], self.room_a)
        self.assertEqual(self.runners.identify(target.read_text("ascii").strip())["room"], self.room_a)


if __name__ == "__main__":
    unittest.main()
