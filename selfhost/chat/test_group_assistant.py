"""§9: one public Cindy per group, its switch, dispatch and requester-only stop."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from server import build_app
from store import Store, uid


class AssistantFixture(unittest.IsolatedAsyncioTestCase):
    device_mode = False
    share_config = None

    async def asyncSetUp(self):
        # The deployment declares the assistant for all clients at once; without the flag the
        # old small-group dispatch stays in place.
        env = mock.patch.dict(os.environ, {
            "AINDY_GROUP_ASSISTANT": "1",
            "AINDY_GROUP_ASSISTANT_DEVICE": "1" if self.device_mode else ""})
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
        self.client = TestClient(TestServer(build_app(self.path, share_config=self.share_config)))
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

    async def request(self, method, path, data=None, *, user=None, bot=None, status=200,
                      desktop=False):
        headers = {"Authorization": "Bearer " + (user or self.owner)["token"]}
        if bot:
            headers["X-Chat-Actor"] = bot
        if desktop:
            # The desktop names itself on every call; a phone leaves this off.
            headers["X-Chat-Desktop"] = "1"
        kwargs = {"headers": headers}
        if data is not None:
            kwargs["json"] = data
        async with self.client.request(method, "/v1/" + path, **kwargs) as response:
            result = await response.json()
            self.assertEqual(response.status, status, result)
            return result

    async def post(self, path, data, **options):
        return await self.request("POST", path, data, **options)

    async def snapshot(self, user=None):
        return await self.request("GET", f"conversations/{self.room}/snapshot", user=user)

    async def executions(self):
        return await self.request("GET", f"conversations/{self.room}/executions")

    async def message(self, text, mentions=(), *, bot=None, user=None):
        return await self.post(f"conversations/{self.room}/messages",
                               {"operationId": uid(),
                                "content": [{"type": "text", "text": text}],
                                "mentions": list(mentions)}, bot=bot, user=user)

    def card(self, **data):
        view = {"taskId": "task-1", "deviceId": None, "title": "Ship the card",
                "state": "running", "requesterName": "Group owner", "botName": "Cindy"}
        view.update(data)
        return {"type": "card", "namespace": "cindy.task", "schemaRevision": 2,
                "fallback": f"[Task] {view['title']} · {view['state']}", "data": view}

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


class GroupAssistant(AssistantFixture):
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
        # Acting as Cindy is limited to executions and the cards she writes while running a
        # turn: with no turn of this member's under way, even a card is refused.
        refused = await self.post(f"conversations/{self.room}/messages",
                                  {"operationId": uid(), "content": [self.card()]},
                                  bot=assistant["id"], status=409)
        self.assertEqual(refused["error"]["code"], "NO_ACTIVE_EXECUTION")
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

    async def test_cindys_answer_names_the_member_it_spoke_for(self):
        await self.message("Who is this answer for?")
        work = await self.executions()
        await self.complete(await self.claim(work[0]["bot_id"]), "For you.")
        cindy = (await self.assistant())["id"]
        answer = [row for row in self.db.page(self.room, {}) if row["authorId"] == cindy][0]
        # §9: the reply records which request it answers; the author still shows as Cindy.
        self.assertEqual(answer["actingFor"],
                         {"actorId": self.owner["actorId"],
                          "name": self.db.actor(self.owner["actorId"])["name"]})
        self.assertEqual(answer["author"]["name"], "Cindy")
        # An ordinary companion's answer is its own and carries no request attribution.
        await self.message("Helper, take this one", [self.bots[0]])
        await self.complete(await self.claim(self.bots[0]), "Mine.")
        reply = [row for row in self.db.page(self.room, {}) if row["authorId"] == self.bots[0]][0]
        self.assertNotIn("actingFor", reply)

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

    async def test_a_card_reports_on_the_running_turn(self):
        assistant = await self.assistant()
        await self.message("Cindy, track this", [assistant["id"]])
        work = (await self.executions())[0]
        # Nothing runs yet, so there is nothing to report on.
        refused = await self.post(f"conversations/{self.room}/messages",
                                  {"operationId": uid(), "content": [self.card()]},
                                  bot=assistant["id"], status=409)
        self.assertEqual(refused["error"]["code"], "NO_ACTIVE_EXECUTION")
        await self.claim(assistant["id"])
        posted = await self.post(f"conversations/{self.room}/messages",
                                 {"operationId": uid(), "content": [self.card()], "mentions": []},
                                 bot=assistant["id"])
        self.assertEqual(posted["content"][0]["namespace"], "cindy.task")
        # The card names the member whose turn it reports, and opens no turn of its own.
        self.assertEqual(posted["actingFor"],
                         {"actorId": self.owner["actorId"],
                          "name": self.db.actor(self.owner["actorId"])["name"]})
        self.assertEqual([row["id"] for row in await self.executions()], [work["id"]])
        # Cindy writes cards while she runs a turn, not ordinary chat in her own name.
        await self.post(f"conversations/{self.room}/messages",
                        {"operationId": uid(), "content": [{"type": "text", "text": "Mine"}]},
                        bot=assistant["id"], status=400)
        # Another member's turn is not this member's to report on.
        await self.message("Other, hold on", [assistant["id"]], user=self.other)
        await self.post(f"conversations/{self.room}/messages",
                        {"operationId": uid(), "content": [self.card()]},
                        bot=assistant["id"], status=409)

    async def test_a_card_is_edited_at_the_revision_last_seen(self):
        assistant = await self.assistant()
        await self.message("Cindy, track this", [assistant["id"]])
        await self.claim(assistant["id"])
        posted = await self.post(f"conversations/{self.room}/messages",
                                 {"operationId": uid(), "content": [self.card()]},
                                 bot=assistant["id"])
        path = f"conversations/{self.room}/messages/{posted['id']}"
        next_card = self.card(state="idle", summary="Done and waiting")
        # The card moves only from the revision its writer last saw.
        stale = await self.request("PATCH", path,
                                   {"operationId": uid(), "expectedRevision": 7,
                                    "content": [next_card]},
                                   bot=assistant["id"], status=409)
        self.assertEqual(stale["error"]["code"], "EDIT_CONFLICT")
        self.assertEqual(stale["error"]["details"], {"revision": 1})
        edited = await self.request("PATCH", path,
                                    {"operationId": uid(), "expectedRevision": 1,
                                     "content": [next_card]},
                                    bot=assistant["id"])
        self.assertEqual(edited, {"revision": 2})
        stored = self.db.message(self.room, posted["id"])
        self.assertEqual((stored["revision"], stored["content"][0]["data"]["state"]), (2, "idle"))
        # Only the card's author edits it, and the card keeps speaking for the same member.
        self.assertEqual(stored["actingFor"]["actorId"], self.owner["actorId"])
        await self.request("PATCH", path,
                           {"operationId": uid(), "expectedRevision": 2,
                            "content": [next_card]}, status=403)
        # Another member cannot maintain a card that reports on this member's turn, even
        # while acting as Cindy.
        await self.request("PATCH", path,
                           {"operationId": uid(), "expectedRevision": 2,
                            "content": [next_card]},
                           bot=assistant["id"], user=self.other, status=403)

    async def test_a_plain_members_turn_keeps_its_card(self):
        assistant = await self.assistant()
        await self.message("Cindy, track this", [assistant["id"]], user=self.other)
        await self.claim(assistant["id"], user=self.other)
        posted = await self.post(f"conversations/{self.room}/messages",
                                 {"operationId": uid(), "content": [self.card()]},
                                 bot=assistant["id"], user=self.other)
        self.assertEqual(posted["actingFor"]["actorId"], self.other["actorId"])
        # A plain member is no manager, but their turn's card is theirs to keep current.
        path = f"conversations/{self.room}/messages/{posted['id']}"
        edited = await self.request("PATCH", path,
                                    {"operationId": uid(), "expectedRevision": 1,
                                     "content": [self.card(state="idle")]},
                                    bot=assistant["id"], user=self.other)
        self.assertEqual(edited, {"revision": 2})

    async def test_assistant_identity_cannot_read_group_messages(self):
        assistant = await self.assistant()
        # A member reads the group as themselves.
        page = await self.request("GET", f"conversations/{self.room}/messages")
        self.assertIsInstance(page, list)
        # Acting as Cindy is not a member's own read: the ordinary human membership check
        # applies to every read route.
        refused = await self.request("GET", f"conversations/{self.room}/messages",
                                     bot=assistant["id"], status=403)
        self.assertEqual(refused["error"]["code"], "ACTOR_NOT_OWNED")
        # A non-member reads neither as themselves nor as Cindy.
        stranger = self.db.create_user("Stranger")
        refused = await self.request("GET", f"conversations/{self.room}/messages",
                                     user=stranger, status=403)
        self.assertEqual(refused["error"]["code"], "NOT_MEMBER")
        refused = await self.request("GET", f"conversations/{self.room}/messages",
                                     user=stranger, bot=assistant["id"], status=403)
        self.assertEqual(refused["error"]["code"], "ACTOR_NOT_OWNED")

    async def test_ordinary_message_replay_keeps_idempotency(self):
        body = {"operationId": "plain-message-1",
                "content": [{"type": "text", "text": "Hello"}], "mentions": []}
        first = await self.post(f"conversations/{self.room}/messages", body)
        again = await self.post(f"conversations/{self.room}/messages", body)
        self.assertEqual(again["id"], first["id"])
        self.assertEqual(len([row for row in (await self.snapshot())["messages"]
                              if row["content"][0].get("text") == "Hello"]), 1)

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


class GroupAssistantDevice(AssistantFixture):
    """§9 device binding: a member's own computers run the group Cindy they asked."""

    device_mode = True
    share_config = (b"k" * 32, {"global": "https://chat.example.test"})

    async def asyncSetUp(self):
        await super().asyncSetUp()
        owner, other = self.owner["actorId"], self.other["actorId"]
        self.owner = self.session(owner, "device-a")
        self.owner_alt = self.session(owner, "device-b")
        self.other = self.session(other, "device-c")

    def session(self, actor, device):
        # A signed-in account has an email identity; `create_user` makes only the chat actor.
        if not self.db.db.execute("SELECT 1 FROM login_emails WHERE actor=?", (actor,)).fetchone():
            self.db.auth.enroll(actor + "@example.test", actor=actor)
        stamp = int(time.time())
        return {"actorId": actor,
                "token": self.db.auth.issue(uid(), actor, device, stamp, stamp + 3600)["accessToken"]}

    async def test_desktop_offers_only_this_accounts_computers(self):
        me = await self.request("GET", "me")
        self.assertEqual(me["capabilities"].get("groupAssistantDevice"), 1)
        self.assertEqual(me["deviceId"], "device-a")
        page = await self.snapshot()
        # Nothing bound yet: each member sees their own computers, not the group's others'.
        self.assertIsNone(page["room"]["assistant_device_id"])
        self.assertEqual({row["id"] for row in page["assistantComputers"]},
                         {"device-a", "device-b"})
        joined = await self.snapshot(user=self.other)
        self.assertEqual({row["id"] for row in joined["assistantComputers"]}, {"device-c"})

    async def test_turn_waits_for_the_requester_to_name_a_computer(self):
        assistant = await self.assistant()
        await self.message("What is the status?")
        # No computer is bound, so the turn is held rather than run on some machine.
        self.assertIsNone(await self.claim(assistant["id"]))
        self.assertEqual([row["status"] for row in await self.executions()], ["needs_input"])
        page = await self.snapshot()
        cards = [block for row in page["messages"] if row["authorId"] == assistant["id"]
                 for block in row["content"]
                 if block.get("namespace") == "cindy.group-assistant"]
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["data"], {"type": "executor_unavailable",
                                            "requesterId": self.owner["actorId"],
                                            "reason": "unbound"})
        # §9: the notice speaks for the member whose turn is waiting, like any Cindy reply.
        notice = [row for row in page["messages"] if row["authorId"] == assistant["id"]][0]
        self.assertEqual(notice["actingFor"], {"actorId": self.owner["actorId"],
                                               "name": self.db.actor(self.owner["actorId"])["name"]})
        # Another member choosing a computer does not stand in for the person who asked.
        await self.post(f"conversations/{self.room}/assistant-device",
                        {"operationId": uid(), "deviceId": "device-c"}, user=self.other)
        self.assertEqual([row["status"] for row in await self.executions()], ["needs_input"])
        # The requester names their own computer; the held turn becomes runnable there.
        bound = await self.post(f"conversations/{self.room}/assistant-device",
                                {"operationId": uid(), "deviceId": "device-a"})
        self.assertEqual(bound, {"assistantDeviceId": "device-a"})
        self.assertEqual([row["status"] for row in await self.executions()], ["queued"])
        self.assertEqual((await self.snapshot())["room"]["assistant_device_id"], "device-a")
        # The same account's other computer is not the one chosen for this group.
        self.assertIsNone(await self.claim(assistant["id"], user=self.owner_alt))
        claimed = await self.claim(assistant["id"])
        self.assertEqual(claimed["executor"], {"deviceId": "device-a"})
        await self.complete(claimed, "All good.")

    async def test_a_quiet_computer_is_reported_offline_once(self):
        assistant = await self.assistant()
        await self.post(f"conversations/{self.room}/assistant-device",
                        {"operationId": uid(), "deviceId": "device-a"})
        await self.message("Is my computer awake?")
        # The chosen computer has not probed, so the account's other one sees it as away.
        self.assertIsNone(await self.claim(assistant["id"], user=self.owner_alt))
        notices = [block for row in (await self.snapshot())["messages"]
                   for block in row["content"]
                   if block.get("namespace") == "cindy.group-assistant"
                   and block.get("data", {}).get("reason") == "offline"]
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0]["data"]["requesterId"], self.owner["actorId"])
        # The turn waits for that computer rather than becoming a computer choice.
        self.assertEqual([row["status"] for row in await self.executions()], ["queued"])
        # Looking again does not repeat the notice.
        self.assertIsNone(await self.claim(assistant["id"], user=self.owner_alt))
        self.assertEqual(len([block for row in (await self.snapshot())["messages"]
                              for block in row["content"]
                              if block.get("data", {}).get("reason") == "offline"]), 1)
        # The chosen computer answers a probe, then runs its turn as usual.
        probe = await self.post("executions/availability", {"botIds": [assistant["id"]]})
        self.assertEqual(probe["items"],
                         [{"botId": assistant["id"], "pending": True, "enabled": True}])
        claimed = await self.claim(assistant["id"])
        self.assertEqual(claimed["executor"], {"deviceId": "device-a"})
        await self.complete(claimed, "Awake.")

    async def test_only_the_computer_running_the_turn_writes_its_card(self):
        assistant = await self.assistant()
        await self.post(f"conversations/{self.room}/assistant-device",
                        {"operationId": uid(), "deviceId": "device-a"})
        await self.message("Cindy, track this", [assistant["id"]])
        claimed = await self.claim(assistant["id"])
        self.assertEqual(claimed["executor"], {"deviceId": "device-a"})
        # The same account's other computer does not report on a turn it does not hold.
        refused = await self.post(f"conversations/{self.room}/messages",
                                  {"operationId": uid(), "content": [self.card()]},
                                  bot=assistant["id"], user=self.owner_alt, status=403)
        self.assertEqual(refused["error"]["code"], "DEVICE_NOT_ASSIGNED")
        posted = await self.post(f"conversations/{self.room}/messages",
                                 {"operationId": uid(), "content": [self.card()]},
                                 bot=assistant["id"])
        self.assertEqual(posted["actingFor"]["actorId"], self.owner["actorId"])
        # Another member's computer reports on its own member's turn, not this one's.
        await self.message("Other, hold on", [assistant["id"]], user=self.other)
        await self.post(f"conversations/{self.room}/messages",
                        {"operationId": uid(), "content": [self.card()]},
                        bot=assistant["id"], user=self.other, status=409)

    async def test_only_the_bound_computer_keeps_the_card_current(self):
        assistant = await self.assistant()
        await self.post(f"conversations/{self.room}/assistant-device",
                        {"operationId": uid(), "deviceId": "device-a"})
        await self.message("Cindy, track this", [assistant["id"]])
        claimed = await self.claim(assistant["id"])
        self.assertEqual(claimed["executor"], {"deviceId": "device-a"})
        posted = await self.post(f"conversations/{self.room}/messages",
                                 {"operationId": uid(), "content": [self.card()]},
                                 bot=assistant["id"])
        path = f"conversations/{self.room}/messages/{posted['id']}"
        idle = self.card(state="idle", summary="Waiting for review")
        # Matching actingFor is not enough: the same account's other computer does not hold
        # the lease, so it cannot keep the bound executor's card current.
        refused = await self.request("PATCH", path,
                                     {"operationId": uid(), "expectedRevision": 1,
                                      "content": [idle]},
                                     bot=assistant["id"], user=self.owner_alt, status=403)
        self.assertEqual(refused["error"]["code"], "DEVICE_NOT_ASSIGNED")
        # A different account cannot either, even while acting as Cindy.
        refused = await self.request("PATCH", path,
                                     {"operationId": uid(), "expectedRevision": 1,
                                      "content": [idle]},
                                     bot=assistant["id"], user=self.other, status=403)
        self.assertEqual(refused["error"]["code"], "FORBIDDEN")
        # The bound computer finishes the turn and records the documented terminal state.
        await self.complete(claimed, "Done.")
        edit = {"operationId": "task-card:" + posted["id"] + ":1",
                "expectedRevision": 1, "content": [idle]}
        self.assertEqual(await self.request("PATCH", path, edit, bot=assistant["id"]),
                         {"revision": 2})
        # Replaying the same operation returns the stored result without another revision.
        self.assertEqual(await self.request("PATCH", path, edit, bot=assistant["id"]),
                         {"revision": 2})
        stored = self.db.message(self.room, posted["id"])
        self.assertEqual((stored["revision"], stored["content"][0]["data"]["state"]),
                         (2, "idle"))
        # A stale revision is refused with the actual revision for the writer to discard.
        stale = await self.request("PATCH", path,
                                   {"operationId": uid(), "expectedRevision": 1,
                                    "content": [self.card(state="failed")]},
                                   bot=assistant["id"], status=409)
        self.assertEqual(stale["error"]["code"], "EDIT_CONFLICT")
        self.assertEqual(stale["error"]["details"], {"revision": 2})
        # A different body under the already-applied operation is a conflict, not a new edit.
        conflict = await self.request("PATCH", path,
                                      {"operationId": edit["operationId"],
                                       "expectedRevision": 2,
                                       "content": [self.card(state="failed")]},
                                      bot=assistant["id"], status=409)
        self.assertEqual(conflict["error"]["code"], "OPERATION_CONFLICT")
        # The same computer can still record the documented terminal failure.
        failed = await self.request("PATCH", path,
                                    {"operationId": uid(), "expectedRevision": 2,
                                     "content": [self.card(state="failed")]},
                                    bot=assistant["id"])
        self.assertEqual(failed, {"revision": 3})

    async def test_card_receipt_requires_the_bound_device(self):
        assistant = await self.assistant()
        await self.post(f"conversations/{self.room}/assistant-device",
                        {"operationId": uid(), "deviceId": "device-a"})
        await self.message("Cindy, track this", [assistant["id"]])
        claimed = await self.claim(assistant["id"])
        create = {"operationId": "task-card:" + claimed["id"] + ":task-1",
                  "content": [self.card()], "mentions": []}
        posted = await self.post(f"conversations/{self.room}/messages", create,
                                 bot=assistant["id"])
        await self.complete(claimed, "Done.")
        # A stored create receipt is not public: the other computer of the same account is
        # refused before the card message is disclosed.
        refused = await self.post(f"conversations/{self.room}/messages", create,
                                  bot=assistant["id"], user=self.owner_alt, status=403)
        self.assertEqual(refused["error"]["code"], "DEVICE_NOT_ASSIGNED")
        # The bound computer recovers the same card after the turn completed.
        self.assertEqual((await self.post(f"conversations/{self.room}/messages", create,
                                          bot=assistant["id"]))["id"], posted["id"])
        # The same holds for an edit receipt at its expected revision.
        path = f"conversations/{self.room}/messages/{posted['id']}"
        edit = {"operationId": "task-card:" + posted["id"] + ":1", "expectedRevision": 1,
                "content": [self.card(state="idle")]}
        self.assertEqual(await self.request("PATCH", path, edit, bot=assistant["id"]),
                         {"revision": 2})
        refused = await self.request("PATCH", path, edit, bot=assistant["id"],
                                     user=self.owner_alt, status=403)
        self.assertEqual(refused["error"]["code"], "DEVICE_NOT_ASSIGNED")
        self.assertEqual(await self.request("PATCH", path, edit, bot=assistant["id"]),
                         {"revision": 2})
        # A different member cannot recover it either.
        refused = await self.request("PATCH", path, edit, bot=assistant["id"],
                                     user=self.other, status=403)
        self.assertEqual(refused["error"]["code"], "FORBIDDEN")
        # Nor can a human who is not in the group.
        stranger = self.db.create_user("Stranger")
        stranger_login = self.session(stranger["actorId"], "device-x")
        refused = await self.request("PATCH", path, edit, bot=assistant["id"],
                                     user=stranger_login, status=403)
        self.assertEqual(refused["error"]["code"], "NOT_MEMBER")

    async def test_execution_receipt_replay_from_another_device_is_refused(self):
        assistant = await self.assistant()
        await self.post(f"conversations/{self.room}/assistant-device",
                        {"operationId": uid(), "deviceId": "device-a"})
        await self.message("Cindy, track this", [assistant["id"]])
        claimed = await self.claim(assistant["id"])
        complete = {"operationId": "execution-complete-1", "executorId": "worker",
                    "epoch": claimed["epoch"], "action": "complete",
                    "content": [{"type": "text", "text": "Done."}]}
        route = f"conversations/{self.room}/executions/{claimed['id']}"
        self.assertEqual(await self.post(route, complete, bot=claimed["bot_id"]), {})
        refused = await self.post(route, complete, bot=claimed["bot_id"],
                                  user=self.owner_alt, status=403)
        self.assertEqual(refused["error"]["code"], "DEVICE_NOT_ASSIGNED")
        self.assertEqual(await self.post(route, complete, bot=claimed["bot_id"]), {})

    async def test_binding_refuses_a_computer_the_account_does_not_have(self):
        await self.post(f"conversations/{self.room}/assistant-device",
                        {"operationId": uid(), "deviceId": "device-x"},
                        status=403)

    async def test_switching_off_cancels_a_request_waiting_for_a_computer(self):
        assistant = await self.assistant()
        await self.message("Wait for me")
        self.assertIsNone(await self.claim(assistant["id"]))
        self.assertEqual([row["status"] for row in await self.executions()], ["needs_input"])
        room = (await self.snapshot())["room"]
        await self.request("PATCH", f"conversations/{self.room}",
                           {"operationId": uid(), "expectedRevision": room["revision"],
                            "assistant": False})
        self.assertEqual([row["status"] for row in await self.executions()], ["cancelled"])
        self.assertNotIn(assistant["id"],
                         {member["id"] for member in (await self.snapshot())["members"]})

    async def test_desktop_group_starts_bound_to_this_computer(self):
        room = (await self.post("conversations",
                                {"kind": "group", "operationId": uid(),
                                 "name": "Desk room", "participants": [self.bots[0]]},
                                desktop=True))["id"]
        page = await self.request("GET", f"conversations/{room}/snapshot")
        self.assertIs(page["room"]["assistant"], True)
        self.assertEqual(page["room"]["assistant_device_id"], "device-a")

    async def test_joining_from_the_desktop_binds_that_computer(self):
        host = self.db.create_user("Host")
        host_login = self.session(host["actorId"], "device-host")
        bot = self.db.register_bot(host["actorId"], {"kind": "bot", "name": "Host helper",
                                                    "externalId": "host-helper"})["id"]
        room = self.db.create_room(host["actorId"], {"kind": "group", "name": "Host room",
                                                    "participants": [bot]})["id"]
        invite = await self.post(f"conversations/{room}/invite-links",
                                 {"operationId": uid()}, user=host_login)
        joiner = self.db.create_user("Joiner")
        join_login = self.session(joiner["actorId"], "device-j")
        await self.post("invite-links/accept",
                        {"token": invite["token"], "operationId": uid()},
                        user=join_login, desktop=True)
        page = await self.request("GET", f"conversations/{room}/snapshot", user=join_login)
        self.assertEqual(page["room"]["assistant_device_id"], "device-j")
