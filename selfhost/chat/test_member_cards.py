"""A person's own name and picture in one group, and what the roster then shows."""
import json
import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from server import build_app
from store import Store, uid


class MemberCards(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "cards.sqlite"
        self.db = Store(self.path)
        self.addCleanup(self.db.db.close)
        self.owner = self.db.create_user("Group owner")
        self.person = self.db.create_user("Person working")
        self.outsider = self.db.create_user("Elsewhere")
        self.owner_bot = self.db.register_bot(self.owner["actorId"], {"kind": "bot", "name": "Helper",
                                                                     "externalId": "helper"})["id"]
        self.room = self.db.create_room(self.owner["actorId"], {"kind": "group", "name": "Cards",
                                                                "participants": [self.owner_bot]})["id"]
        self.other = self.db.create_room(self.owner["actorId"], {"kind": "group", "name": "Elsewhere",
                                                                 "participants": []})["id"]
        for room in (self.room, self.other):
            self.db.db.execute("INSERT INTO members VALUES(?,?,'member')", (room, self.person["actorId"]))
            self.db.notify_members_changed(room, [self.person["actorId"]], [self.owner["actorId"]])
        self.client = TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def call(self, method, path, data=None, *, user=None, actor=None, status=200):
        user = self.owner if user is None else user
        headers = {"Authorization": "Bearer " + user["token"]}
        if actor:
            headers["X-Chat-Actor"] = actor
        async with self.client.request(method, "/v1/" + path, json=data, headers=headers) as response:
            result = await response.json()
            self.assertEqual(response.status, status, result)
            if status != 200:
                self.assertIsInstance(result["error"]["code"], str)
            return result

    async def card(self, room=None, *, user=None, op=None, status=200, **fields):
        return await self.call("POST", f"conversations/{room or self.room}/nickname",
                               {"operationId": op or uid(), **fields},
                               user=self.person if user is None else user, status=status)

    async def member(self, ident=None, room=None):
        snapshot = await self.call("GET", f"conversations/{room or self.room}/snapshot")
        return next(m for m in snapshot["members"] if m["id"] == (ident or self.person["actorId"]))

    async def test_a_member_sets_a_group_name_without_renaming_the_account(self):
        await self.card(actorId=self.person["actorId"], nickname="  Nana  ")
        seen = await self.member()
        self.assertEqual((seen["name"], seen["nickname"], seen["displayName"]), ("Nana", "Nana", "Person working"))
        # The account and every other group keep the account name.
        self.assertEqual((await self.call("GET", "me", user=self.person))["actor"]["name"], "Person working")
        self.assertEqual((await self.member(room=self.other))["name"], "Person working")
        self.assertEqual((await self.call("GET", "actors", user=self.person))[0]["name"], "Person working")
        # The roster change reaches the people reading this group.
        changes = await self.call("GET", f"changes?scope=conversation:{self.room}&limit=50")
        self.assertIn("membership.changed", [change["type"] for change in changes["changes"]])

    async def test_the_name_and_picture_belong_to_one_group(self):
        await self.card(actorId=self.person["actorId"], nickname="Nana", avatar="cindy://avatar/preset/dash")
        here = await self.member()
        self.assertEqual((here["nickname"], here["groupAvatar"]), ("Nana", "cindy://avatar/preset/dash"))
        there = await self.member(room=self.other)
        self.assertEqual((there["nickname"], there["groupAvatar"], there["name"]), (None, None, "Person working"))

    async def test_resetting_both_returns_the_account_identity(self):
        await self.card(actorId=self.person["actorId"], nickname="Nana", avatar="cindy://avatar/preset/dash")
        await self.card(actorId=self.person["actorId"], nickname="   ")
        seen = await self.member()
        self.assertEqual((seen["name"], seen["nickname"], seen["groupAvatar"]), ("Person working", None,
                                                                                 "cindy://avatar/preset/dash"))
        await self.card(actorId=self.person["actorId"], avatar=None)
        seen = await self.member()
        self.assertEqual((seen["name"], seen["nickname"], seen["groupAvatar"]), ("Person working", None, None))
        # Nothing is left behind for a later rejoin to inherit by accident.
        self.assertFalse(self.db.db.execute("SELECT 1 FROM member_cards WHERE room=? AND actor=?",
                                            (self.room, self.person["actorId"])).fetchone())

    async def test_only_the_person_or_the_owner_of_their_companion_may_write(self):
        # The group owner is a member, yet this is somebody else's card.
        await self.card(user=self.owner, actorId=self.person["actorId"], nickname="Somebody else", status=403)
        # A non-member cannot reach the group's cards at all.
        await self.card(user=self.outsider, actorId=self.outsider["actorId"], nickname="Elsewhere", status=403)
        # A person may name their own companion in this group.
        await self.card(user=self.owner, actorId=self.owner_bot, nickname="Helper 本群")
        self.assertEqual((await self.member(self.owner_bot))["name"], "Helper 本群")
        # A companion cannot be given a card in a group it has not joined.
        await self.card(user=self.owner, room=self.other, actorId=self.owner_bot, nickname="Not here", status=403)

    async def test_a_direct_conversation_keeps_the_account_name(self):
        direct = self.db.create_room(self.owner["actorId"], {"kind": "direct", "operationId": uid(),
                                                             "name": "Helper", "participants": [self.owner_bot],
                                                             "sourceId": self.owner_bot})["id"]
        await self.card(room=direct, user=self.owner, actorId=self.owner["actorId"], nickname="Nana", status=403)
        self.assertEqual((await self.member(self.owner["actorId"], room=direct))["name"], "Group owner")

    async def test_the_write_shape_and_replay_are_enforced(self):
        person = self.person["actorId"]
        for broken in ({"nickname": "x" * 41}, {"nickname": 7}, {"nickname": "bad\ud800"},
                       {"nickname": "Nana", "avatar": "https://elsewhere.invalid/a.png"}, {"other": 1}, {}):
            await self.call("POST", f"conversations/{self.room}/nickname",
                            {"operationId": uid(), "actorId": person, **broken}, user=self.person, status=400)
        first = await self.card(user=self.person, actorId=person, nickname="Nana", op="one-operation")
        self.assertEqual(await self.card(user=self.person, actorId=person, nickname="Nana", op="one-operation"), first)
        await self.call("POST", f"conversations/{self.room}/nickname",
                        {"operationId": "one-operation", "actorId": person, "nickname": "Other"},
                        user=self.person, status=409)
        # An archived group takes no new names; a retired companion writes nothing.
        await self.card(actorId=person, avatar="cindy://avatar/preset/lizi")
        # Name the columns: the table also carries the reply and speaking modes.
        self.db.db.execute("INSERT INTO room_settings(room,topic,description,archived) VALUES(?,?,?,1) ON CONFLICT(room) DO UPDATE SET archived=1",
                           (self.room, "", ""))
        await self.card(user=self.person, actorId=person, nickname="Later", status=409)

    async def test_a_name_change_leaves_written_messages_and_answers_alone(self):
        said = await self.call("POST", f"conversations/{self.room}/messages",
                               {"operationId": uid(), "content": [{"type": "text", "text": "Before the rename"}]},
                               user=self.person)
        self.assertEqual(said["author"]["name"], "Person working")
        await self.card(user=self.person, actorId=self.person["actorId"], nickname="Nana")
        page = await self.call("GET", f"conversations/{self.room}/messages")
        self.assertEqual(page[0]["author"]["name"], "Person working")
        # The roster is what displays the current name; the stored message keeps its own.
        self.assertEqual((await self.member())["name"], "Nana")


if __name__ == "__main__":
    unittest.main()
