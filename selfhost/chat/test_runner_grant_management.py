"""Operator journey for manageable group-level runner grants.

Two rooms, two partners, a project-wide grant and a second project are set up
with the existing supervisor/runner APIs. The normal CLI grants, lists,
inspects and revokes one grant at a time; a service restart keeps the scope;
access changes and leaving deny the selected-room token while another room
keeps operating. Synthetic loopback SQLite/HTTP only.
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from aiohttp.test_utils import TestClient, TestServer

from recruitment import Recruitment
from runner_api import RUNNER_ROUTE, RunnerAPI
from server import build_app
from store import ApiError, Store, uid
from supervisor import Supervisor


class GrantManagement(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "grants.sqlite"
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
            self.project = self.control.create_project(
                owner, "Managed", [self.bot, self.peer]
            )["projectId"]
            self.other_project = self.control.create_project(
                owner, "Other project", [self.bot]
            )["projectId"]
            self.room_a = self.create_room(self.project, "Room A", [self.bot, self.peer])
            self.room_b = self.create_room(self.project, "Room B", [self.bot, self.peer])
            self.lifecycle_room = self.create_room(
                self.project, "Lifecycle", [self.bot, self.peer], leader=self.peer
            )
            self.other_room = self.create_room(
                self.other_project, "Other room", [self.bot]
            )
            self.grant_a, self.token_a = self.runners.grant(
                self.project, self.bot, room=self.room_a
            )
            self.grant_b, self.token_b = self.runners.grant(
                self.project, self.peer, room=self.room_b
            )
            self.grant_bot_b, self.token_bot_b = self.runners.grant(
                self.project, self.bot, room=self.room_b
            )
            self.wide, self.token_wide = self.runners.grant(self.project, self.bot)
            self.lifecycle, self.token_lifecycle = self.runners.grant(
                self.project, self.bot, room=self.lifecycle_room
            )
            self.other_grant, self.token_other = self.runners.grant(
                self.other_project, self.bot, room=self.other_room
            )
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

    async def claim(self, token, op="claim", status=200):
        response = await self.call(
            "POST", RUNNER_ROUTE + "/claim", token, status,
            {"executorId": "worker", "operationId": op},
        )
        return response.get("execution")

    async def context(self, task, token, status=200):
        return await self.call(
            "GET", RUNNER_ROUTE + "/executions/" + task["id"] + "/context", token, status,
            query={"executorId": "worker", "epoch": str(task["epoch"])},
        )

    async def update(self, task, action, token, op, status=200, **params):
        return await self.call(
            "POST", RUNNER_ROUTE + "/executions/" + task["id"], token, status,
            {"executorId": "worker", "epoch": task["epoch"],
             "operationId": op, "action": action, **params},
        )

    async def assert_grant_denied(self, token, task):
        refused = await self.call(
            "POST", RUNNER_ROUTE + "/claim", token, 403,
            {"executorId": "worker", "operationId": "denied-claim"},
        )
        self.assertEqual(refused["error"]["code"], "ROOM_NOT_AUTHORIZED")
        refused = await self.context(task, token, 403)
        self.assertEqual(refused["error"]["code"], "ROOM_NOT_AUTHORIZED")
        refused = await self.update(task, "complete", token, "denied-complete", 403)
        self.assertEqual(refused["error"]["code"], "ROOM_NOT_AUTHORIZED")

    def test_list_and_show_effective_scope(self):
        items = self.runners.list_grants(self.project)["items"]
        by_id = {item["grantId"]: item for item in items}
        self.assertEqual(
            set(by_id),
            {self.grant_a["grantId"], self.grant_b["grantId"], self.grant_bot_b["grantId"],
             self.wide["grantId"], self.lifecycle["grantId"]},
        )
        selected = by_id[self.grant_a["grantId"]]
        self.assertEqual(
            (selected["scope"], selected["roomId"], selected["roomName"], selected["botName"]),
            ("room", self.room_a, "Room A", "Engineer"),
        )
        self.assertEqual((selected["status"], selected["authorized"]), ("active", True))
        wide = by_id[self.wide["grantId"]]
        self.assertEqual((wide["scope"], wide["roomId"]), ("project", None))
        self.assertTrue(wide["authorized"])
        # Sanitized: never the token secret or a token-hash field.
        serialized = json.dumps(items)
        self.assertNotIn(self.token_a, serialized)
        self.assertNotIn("token_hash", serialized)
        self.assertNotIn("tokenHash", serialized)
        # Filters and a single-grant view.
        self.assertEqual(
            {item["grantId"] for item in self.runners.list_grants(self.project, bot=self.bot)["items"]},
            {self.grant_a["grantId"], self.grant_bot_b["grantId"], self.wide["grantId"],
             self.lifecycle["grantId"]},
        )
        self.assertEqual(
            [item["grantId"] for item in self.runners.list_grants(self.project, room=self.room_a)["items"]],
            [self.grant_a["grantId"]],
        )
        self.assertEqual(self.runners.show_grant(self.project, self.grant_b["grantId"])["botName"], "Reviewer")
        with self.assertRaises(ApiError) as missing:
            self.runners.show_grant(self.project, "missing-grant")
        self.assertEqual(missing.exception.status, 404)

    async def test_cli_rotation_revokes_old_grants_one_by_one(self):
        cli = [sys.executable, str(Path(__file__).with_name("runner_api.py")), "--db", str(self.path)]
        target = self.path.with_name("rotation.token")
        granted = subprocess.run(
            cli + ["grant", self.project, self.bot, "--room", self.room_a, "--token-file", str(target)],
            capture_output=True, text=True, check=True,
        )
        receipt = json.loads(granted.stdout)
        new_token = target.read_text("ascii").strip()
        self.assertTrue(new_token.startswith("rnr_"))
        self.assertNotIn(new_token, granted.stdout)
        listed = json.loads(
            subprocess.run(cli + ["list", self.project, "--room", self.room_a],
                           capture_output=True, text=True, check=True).stdout
        )["items"]
        self.assertEqual({item["grantId"] for item in listed}, {self.grant_a["grantId"], receipt["grantId"]})
        self.assertNotIn(new_token, json.dumps(listed))
        shown = json.loads(
            subprocess.run(cli + ["show", self.project, receipt["grantId"]],
                           capture_output=True, text=True, check=True).stdout
        )
        self.assertEqual((shown["scope"], shown["roomId"]), ("room", self.room_a))
        # Revoke the old grant and keep the rotated one.
        revoked = json.loads(
            subprocess.run(cli + ["revoke", self.project, self.grant_a["grantId"]],
                           capture_output=True, text=True, check=True).stdout
        )
        self.assertEqual(revoked["revokedGrantId"], self.grant_a["grantId"])
        remaining = json.loads(
            subprocess.run(cli + ["list", self.project, "--room", self.room_a],
                           capture_output=True, text=True, check=True).stdout
        )["items"]
        self.assertEqual({item["grantId"] for item in remaining}, {receipt["grantId"]})
        audit = json.loads(
            subprocess.run(cli + ["list", self.project, "--room", self.room_a, "--include-revoked"],
                           capture_output=True, text=True, check=True).stdout
        )["items"]
        old = next(item for item in audit if item["grantId"] == self.grant_a["grantId"])
        self.assertEqual((old["status"], old["authorized"]), ("revoked", False))
        # The rotated token claims; the old token is refused; another project is unaffected.
        task = self.post(self.room_a, "Rotation work", [self.bot])
        self.assertEqual((await self.claim(new_token))["source_message_id"], task["id"])
        await self.call(
            "POST", RUNNER_ROUTE + "/claim", self.token_a, 401,
            {"executorId": "worker", "operationId": "old-token"},
        )
        other = self.post(self.other_room, "Other project work", [self.bot])
        self.assertEqual((await self.claim(self.token_other))["source_message_id"], other["id"])

    async def test_room_scope_survives_service_restart(self):
        first = self.post(self.room_a, "First", [self.bot])
        claimed = await self.claim(self.token_a)
        self.assertEqual(claimed["source_message_id"], first["id"])
        await self.update(claimed, "complete", self.token_a, "first-done")
        await self.client.close()
        self.client = await self.open_service()
        restarted = Store(self.path)
        try:
            api = RunnerAPI(restarted)
            self.assertEqual(api.identify(self.token_a)["room"], self.room_a)
            self.assertEqual(api.show_grant(self.project, self.grant_a["grantId"])["scope"], "room")
        finally:
            restarted.db.close()
        second = self.post(self.room_a, "Second", [self.bot])
        self.assertEqual((await self.claim(self.token_a, op="second"))["source_message_id"], second["id"])
        self.assertIsNone(await self.claim(self.token_a, op="second-empty"))
        # The peer's room-B grant claims only the peer's room-B turn; the bot's room-A grant
        # cannot read that execution.
        room_b = self.post(self.room_b, "Room B second", [self.peer])
        claimed_b = await self.claim(self.token_b, op="room-b")
        self.assertEqual(claimed_b["source_message_id"], room_b["id"])
        await self.context(claimed_b, self.token_a, 404)

    async def test_access_change_and_leave_deny_room_grant_while_other_room_operates(self):
        task = self.post(self.lifecycle_room, "Lifecycle work", [self.bot])
        claimed = await self.claim(self.token_lifecycle)
        self.assertEqual(claimed["source_message_id"], task["id"])
        # Restrict the bot's access through the public group API.
        await self.call(
            "POST", f"/v1/conversations/{self.lifecycle_room}/bot-access", self.owner["token"], 200,
            {"operationId": uid(), "actorId": self.bot, "access": "none", "expectedRevision": 1},
        )
        await self.assert_grant_denied(self.token_lifecycle, claimed)
        self.assertFalse(self.runners.show_grant(self.project, self.lifecycle["grantId"])["authorized"])
        # Another room grant for the same bot still works.
        other = self.post(self.room_b, "Room B work", [self.bot])
        claimed_b = await self.claim(self.token_bot_b, op="room-b")
        self.assertEqual(claimed_b["source_message_id"], other["id"])
        await self.update(claimed_b, "complete", self.token_bot_b, "room-b-done")
        # Restore access: the selected-room grant works again.
        await self.call(
            "POST", f"/v1/conversations/{self.lifecycle_room}/bot-access", self.owner["token"], 200,
            {"operationId": uid(), "actorId": self.bot, "access": "chat", "expectedRevision": 2},
        )
        again = self.post(self.lifecycle_room, "Lifecycle again", [self.bot])
        self.assertEqual((await self.claim(self.token_lifecycle, op="again"))["source_message_id"], again["id"])
        self.assertTrue(self.runners.show_grant(self.project, self.lifecycle["grantId"])["authorized"])
        # Leave through the public membership API; the selected-room token is denied again.
        await self.call(
            "POST", f"/v1/conversations/{self.lifecycle_room}/members", self.owner["token"], 200,
            {"operationId": uid(), "action": "leave", "actorId": self.bot},
            headers={"X-Chat-Actor": self.bot},
        )
        refused = await self.call(
            "POST", RUNNER_ROUTE + "/claim", self.token_lifecycle, 403,
            {"executorId": "worker", "operationId": "after-leave"},
        )
        self.assertEqual(refused["error"]["code"], "ROOM_NOT_AUTHORIZED")
        self.assertFalse(self.runners.show_grant(self.project, self.lifecycle["grantId"])["authorized"])
        # The other room still operates for the same bot.
        still = self.post(self.room_b, "Room B still", [self.bot])
        self.assertEqual((await self.claim(self.token_bot_b, op="room-b-2"))["source_message_id"], still["id"])

    async def test_project_wide_legacy_lists_and_claims_both_rooms(self):
        shown = self.runners.show_grant(self.project, self.wide["grantId"])
        self.assertEqual((shown["scope"], shown["roomId"], shown["authorized"]), ("project", None, True))
        first = self.post(self.room_a, "Wide A", [self.bot])
        second = self.post(self.room_b, "Wide B", [self.bot])
        claimed = await self.claim(self.token_wide, op="wide-a")
        self.assertEqual(claimed["source_message_id"], first["id"])
        await self.update(claimed, "complete", self.token_wide, "wide-a-done")
        claimed_b = await self.claim(self.token_wide, op="wide-b")
        self.assertEqual(claimed_b["source_message_id"], second["id"])
        await self.update(claimed_b, "complete", self.token_wide, "wide-b-done")
        # The selected-room grants keep their narrower boundaries alongside it.
        self.assertEqual(self.runners.list_grants(self.project, room=self.room_a)["items"][0]["scope"], "room")

    async def test_recruited_slot_grant_reports_its_room(self):
        # Normal public recruitment: the leader opens a turn, recruits the template, the
        # host acquires the slot, and the recruited runner receives a room-scoped grant.
        recruit = Recruitment(self.store, self.runners, initialize=False)
        with self.store.transaction(True):
            recruit.limit(self.project, 2)
            host_id, host_token = recruit.add_host(self.project, "Recruit host", 2)
            recruit.add_template(self.project, "recruit", "Recruited engineer", host_id, "claude")
        trigger = self.post(self.room_a, "Recruit here", [self.bot])
        leader_job = await self.claim(self.token_a)
        self.assertEqual(leader_job["source_message_id"], trigger["id"])
        await self.call(
            "POST", RUNNER_ROUTE + "/executions/" + leader_job["id"] + "/recruit", self.token_a, 200,
            {"operationId": uid(), "executorId": "worker", "epoch": leader_job["epoch"],
             "templateKeys": ["recruit"], "text": "Please implement the sample"},
        )
        assignment = (await self.call(
            "POST", "/selfhost/v1/hosts/acquire", host_token, 200,
            {"operationId": uid(), "workerId": "host-process", "templateKeys": ["recruit"]},
        ))["assignment"]
        self.assertEqual(assignment["roomId"], self.room_a)
        runner_token = assignment["runnerToken"]
        grant = self.runners.identify(runner_token)
        self.assertEqual(grant["room"], self.room_a)
        # show, list --bot and list --room all use the effective slot room.
        shown = self.runners.show_grant(self.project, grant["id"])
        self.assertEqual(
            (shown["scope"], shown["roomId"], shown["roomName"], shown["botName"]),
            ("room", self.room_a, "Room A", "Recruited engineer"),
        )
        self.assertTrue(shown["authorized"])
        by_bot = self.runners.list_grants(self.project, bot=assignment["actorId"])["items"]
        self.assertEqual([(item["grantId"], item["roomId"]) for item in by_bot], [(grant["id"], self.room_a)])
        self.assertIn(
            grant["id"],
            {item["grantId"] for item in self.runners.list_grants(self.project, room=self.room_a)["items"]},
        )
        self.assertNotIn(
            grant["id"],
            {item["grantId"] for item in self.runners.list_grants(self.project, room=self.room_b)["items"]},
        )
        # The recruited runner claims only that room's turn and reads only its room.
        recruited_job = await self.claim(runner_token)
        self.assertEqual(recruited_job["conversation_id"], self.room_a)
        self.assertEqual((await self.context(recruited_job, runner_token))["room"]["id"], self.room_a)
        # A service restart keeps the effective room; revocation ends the slot credential.
        await self.client.close()
        self.client = await self.open_service()
        restarted = Store(self.path)
        try:
            api = RunnerAPI(restarted)
            self.assertEqual(api.show_grant(self.project, grant["id"])["roomId"], self.room_a)
            self.assertEqual(api.identify(runner_token)["room"], self.room_a)
        finally:
            restarted.db.close()
        self.runners.revoke(self.project, grant["id"])
        refused = await self.call(
            "POST", RUNNER_ROUTE + "/claim", runner_token, 401,
            {"executorId": "worker", "operationId": "revoked-slot"},
        )
        self.assertEqual(refused["error"]["code"], "INVALID_RUNNER_TOKEN")
        audit = self.runners.show_grant(self.project, grant["id"])
        self.assertEqual((audit["status"], audit["authorized"]), ("revoked", False))
        # A legacy project-wide grant still reports the whole project.
        legacy = self.runners.show_grant(self.project, self.wide["grantId"])
        self.assertEqual((legacy["scope"], legacy["roomId"]), ("project", None))
        self.assertTrue(legacy["authorized"])


if __name__ == "__main__":
    unittest.main()
