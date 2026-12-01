"""§9: one public Cindy per group, its switch, dispatch and requester-only stop."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from server import build_app
from store import Store, uid


class GroupAssistant(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # The deployment declares the assistant for all clients at once; without the flag the
        # old small-group dispatch stays in place.
        env = mock.patch.dict(os.environ, {"AINDY_GROUP_ASSISTANT": "1"})
        env.start()
        self.addCleanup(env.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "assistant.sqlite"
        self.db = Store(self.path)
        self.addCleanup(self.db.db.close)
        self.owner = self.db.create_user("Group owner")
        self.other = self.db.create_user("Other member")
        self.bots = [self.db.register_bot(self.owner["actorId"],
                                          {"kind": "bot", "name": f"Helper {index}",
                                           "externalId": f"helper-{index}"})["id"]
                     for index in range(2)]
        self.room = self.db.create_room(self.owner["actorId"],
                                        {"kind": "group", "name": "Assistant room",
                                         "participants": self.bots})["id"]
        self.join(self.other)
        self.client = TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def join(self, user, role="member"):
        other = Store(self.path)
        try:
            with other.transaction(True):
                other.db.execute("INSERT OR IGNORE INTO members VALUES(?,?,?)",
                                 (self.room, user["actorId"], role))
        finally:
            other.db.close()

    async def request(self, method, path, data=None, *, user=None, bot=None, status=200):
        headers = {"Authorization": "Bearer " + (user or self.owner)["token"]}
        if bot:
            headers["X-Chat-Actor"] = bot
        kwargs = {"headers": headers}
        if data is not None:
            kwargs["json"] = data
        async with self.client.request(method, "/v1/" + path, **kwargs) as response:
            result = await response.json()
            self.assertEqual(response.status, status, result)
            return result

    async def post(self, path, data, **options):
        return await self.request("POST", path, data, **options)

    async def snapshot(self):
        return await self.request("GET", f"conversations/{self.room}/snapshot")

    async def executions(self):
        return await self.request("GET", f"conversations/{self.room}/executions")

    async def message(self, text, mentions=(), *, bot=None):
        return await self.post(f"conversations/{self.room}/messages",
                               {"operationId": uid(),
                                "content": [{"type": "text", "text": text}],
                                "mentions": list(mentions)}, bot=bot)

    async def claim(self, bot, *, user=None):
        return (await self.post("executions/claim",
                                {"operationId": uid(), "executorId": "worker"},
                                bot=bot, user=user))["execution"]

    async def complete(self, work, text):
        await self.post(f"conversations/{self.room}/executions/{work['id']}",
                        {"operationId": uid(), "executorId": "worker", "epoch": work["epoch"],
                         "action": "complete", "content": [{"type": "text", "text": text}]},
                        bot=work["bot_id"])

    async def assistant(self):
        members = (await self.snapshot())["members"]
        found = [member for member in members if member.get("assistant")]
        self.assertEqual(len(found), 1)
        return found[0]

    async def test_group_starts_with_one_public_cindy(self):
        assistant = await self.assistant()
        self.assertEqual((assistant["name"], assistant["displayName"], assistant["kind"]),
                         ("Cindy", "Cindy", "bot"))
        room = (await self.snapshot())["room"]
        self.assertIs(room["assistant"], True)
        me = await self.request("GET", "me")
        self.assertEqual(me["capabilities"].get("groupAssistant"), 1)
        # Both clients gate the feature on this actor id, and it is the member above.
        self.assertEqual(me["groupAssistantActorId"], assistant["id"])
        # The assistant is not one of the account's companions.
        actors = await self.request("GET", "actors")
        self.assertNotIn(assistant["id"], {row["id"] for row in actors})
        # Acting as Cindy is limited to executions: nobody writes messages in her name.
        await self.post(f"conversations/{self.room}/messages",
                        {"operationId": uid(), "content": [{"type": "text", "text": "Impostor"}]},
                        bot=assistant["id"], status=403)
        # Naming an ordinary companion still reaches that companion, not Cindy.
        await self.message("Helper, please look", [self.bots[0]])
        work = await self.executions()
        self.assertEqual([row["bot_id"] for row in work], [self.bots[0]])
        await self.complete(await self.claim(self.bots[0]), "On it.")

    async def test_unaddressed_all_message_is_answered_by_cindy_alone(self):
        sent = await self.message("What is the status?")
        work = await self.executions()
        self.assertEqual([row["bot_id"] for row in work], [(await self.assistant())["id"]])
        assistant = await self.claim(work[0]["bot_id"])
        await self.complete(assistant, "All good.")
        page = self.db.page(self.room, {})
        answer = [row for row in page if row["authorId"] == (await self.assistant())["id"]]
        self.assertEqual(len(answer), 1)
        self.assertEqual(answer[0]["author"]["name"], "Cindy")
        # An unaddressed message is answered at the room root, like any companion reply.
        self.assertIsNone(answer[0]["threadRootId"])
        self.assertIn(sent["id"], {row["id"] for row in page})

    async def test_mentioning_cindy_creates_one_turn_for_the_requester(self):
        assistant = await self.assistant()
        await self.message("Cindy, take this", [assistant["id"]])
        work = await self.executions()
        self.assertEqual([row["bot_id"] for row in work], [assistant["id"]])
        # Cindy has no owner account, so only the member whose request opened the turn
        # can claim and drive it; another member is offered nothing.
        self.assertIsNone(await self.claim(assistant["id"], user=self.other))
        claimed = await self.claim(assistant["id"])
        # Only the person whose request opened this turn may stop it.
        path = f"conversations/{self.room}/executions/{claimed['id']}/control?runEpoch=1"
        await self.post(path, {"operationId": uid(), "action": "stop"}, user=self.other, status=403)
        stopped = await self.post(path, {"operationId": uid(), "action": "stop"})
        self.assertEqual(stopped["execution"]["status"], "stopping")

    async def test_turning_the_switch_off_restores_companion_dispatch(self):
        assistant = await self.assistant()
        # Work still waiting for Cindy is cancelled by the switch, not left unclaimable.
        await self.message("Before the switch goes off")
        self.assertTrue(await self.executions())
        room = (await self.snapshot())["room"]
        await self.request("PATCH", f"conversations/{self.room}",
                           {"operationId": uid(), "expectedRevision": room["revision"],
                            "assistant": False})
        page = await self.snapshot()
        self.assertNotIn(assistant["id"], {member["id"] for member in page["members"]})
        self.assertIs(page["room"]["assistant"], False)
        cancelled = await self.executions()
        self.assertTrue(cancelled)
        self.assertTrue(all(row["status"] == "cancelled" for row in cancelled))
        self.assertIsNone(await self.claim(assistant["id"]))
        await self.message("Who answers now?")
        bots = {row["bot_id"] for row in await self.executions() if row["status"] == "queued"}
        self.assertEqual(bots, set(self.bots))
        # Turning it back on returns the same member identity, not a second Cindy.
        page = await self.snapshot()
        await self.request("PATCH", f"conversations/{self.room}",
                           {"operationId": uid(), "expectedRevision": page["room"]["revision"],
                            "assistant": True})
        self.assertEqual((await self.assistant())["id"], assistant["id"])

    async def test_group_that_predates_the_upgrade_stays_off(self):
        # §9: groups that already existed when the server learned the feature keep their old
        # dispatch until a manager turns Cindy on; only groups created afterwards start on.
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "legacy.sqlite"
        with mock.patch.dict(os.environ, {"AINDY_GROUP_ASSISTANT": ""}):
            legacy = Store(path)
            try:
                user = legacy.create_user("Legacy owner")
                bot = legacy.register_bot(user["actorId"], {"kind": "bot", "name": "Old helper",
                                                           "externalId": "legacy-helper"})["id"]
                room = legacy.create_room(user["actorId"], {"kind": "group", "name": "Legacy room",
                                                           "participants": [bot]})["id"]
            finally:
                legacy.db.close()
        upgraded = Store(path)
        self.addCleanup(upgraded.db.close)
        page = upgraded.snapshot(room, user["actorId"])
        self.assertIs(page["room"]["assistant"], False)
        self.assertEqual({member["id"] for member in page["members"]}, {user["actorId"], bot})
        self.assertIsNone(upgraded.assistant_for(room))
        ask = {"mentions": [], "authorId": user["actorId"]}
        self.assertEqual(upgraded.response_targets(room, ask), [bot])
        upgraded.update_room(room, user["actorId"], "owner",
                             {"operationId": uid(), "expectedRevision": page["room"]["revision"],
                              "assistant": True})
        page = upgraded.snapshot(room, user["actorId"])
        self.assertIs(page["room"]["assistant"], True)
        assistant = upgraded.assistant_for(room)
        self.assertIn(assistant["id"], {member["id"] for member in page["members"]})
        self.assertEqual(upgraded.response_targets(room, ask), [assistant["id"]])
        # A group created after the upgrade starts with Cindy on.
        fresh = upgraded.create_room(user["actorId"], {"kind": "group", "name": "Fresh room",
                                                       "participants": [bot]})["id"]
        self.assertIs(upgraded.room_view(
            upgraded.db.execute("SELECT * FROM rooms WHERE id=?", (fresh,)).fetchone())["assistant"], True)
        self.assertIn(upgraded.assistant_actor_id,
                      {member["id"] for member in upgraded.members(fresh)})

    async def test_assistant_cannot_be_removed_like_a_member(self):
        assistant = await self.assistant()
        room = (await self.snapshot())["room"]
        await self.post(f"conversations/{self.room}/members",
                        {"operationId": uid(), "action": "remove", "actorId": assistant["id"]},
                        status=403)
        self.assertIn(assistant["id"],
                      {member["id"] for member in (await self.snapshot())["members"]})
        self.assertGreaterEqual(room["revision"], 1)
