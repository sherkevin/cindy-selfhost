"""Reply modes: who answers a group message that names nobody."""
import sqlite3
import unittest
from pathlib import Path

import test_contract as contract
from store import Store, uid


class ResponseModes(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = contract.ChatContract.asyncSetUp
    request = contract.ChatContract.request
    bot = contract.ChatContract.bot
    room = contract.ChatContract.room

    @staticmethod
    def text(op, text, *, mentions=(), **options):
        return dict(operationId=op, content=[{"type": "text", "text": text}],
                    mentions=list(mentions), **options)

    async def second_bot(self):
        return (await self.request("POST", "/actors", {
            "operationId": "register-2", "kind": "bot",
            "externalId": "example-reviewer", "name": "Example reviewer"}))["id"]

    async def executions(self, room):
        return await self.request("GET", f"/conversations/{room}/executions")

    async def mode(self, room, value, *, status=200):
        state = await self.request("GET", f"/conversations/{room}/snapshot")
        return await self.request("PATCH", f"/conversations/{room}", {
            "operationId": uid(), "responseMode": value,
            "expectedRevision": state["room"]["revision"]}, status=status)

    async def test_a_new_group_lets_everyone_answer(self):
        first, second = await self.bot(), await self.second_bot()
        room = await self.room("Open", [first, second])
        state = await self.request("GET", f"/conversations/{room}/snapshot")
        self.assertEqual(state["room"]["response_mode"], "all")
        self.assertEqual(state["room"]["speaking_mode"], "auto")
        sent = await self.request("POST", f"/conversations/{room}/messages",
                                  self.text(uid(), "Anyone?"))
        rows = await self.executions(room)
        self.assertEqual({row["bot_id"] for row in rows}, {first, second})
        self.assertEqual({row["source_message_id"] for row in rows}, {sent["id"]})

    async def test_mentioned_keeps_an_unaddressed_message_quiet(self):
        first = await self.bot()
        room = await self.room("Quiet", [first])
        await self.mode(room, "mentioned")
        state = await self.request("GET", f"/conversations/{room}/snapshot")
        self.assertEqual(state["room"]["response_mode"], "mentioned")
        await self.request("POST", f"/conversations/{room}/messages",
                           self.text(uid(), "Just thinking out loud"))
        self.assertEqual(await self.executions(room), [])

    async def test_an_unexpanded_all_broadcast_still_reaches_everyone(self):
        first, second = await self.bot(), await self.second_bot()
        room = await self.room("Broadcast", [first, second])
        # The desktop expands @all companions into mentions; a hand-written request may only
        # carry the marker, which must address the same members.
        await self.request("POST", f"/conversations/{room}/messages",
                           self.text(uid(), "All companions", mentionsAll=True))
        self.assertEqual({row["bot_id"] for row in await self.executions(room)},
                         {first, second})

    async def test_an_explicit_mention_answers_only_its_target(self):
        first, second = await self.bot(), await self.second_bot()
        room = await self.room("Named", [first, second])
        await self.request("POST", f"/conversations/{room}/messages",
                           self.text(uid(), "Only you", mentions=[second]))
        self.assertEqual({row["bot_id"] for row in await self.executions(room)}, {second})
        await self.mode(room, "mentioned")
        await self.request("POST", f"/conversations/{room}/messages",
                           self.text(uid(), "Also only you", mentions=[first]))
        rows = await self.executions(room)
        self.assertEqual(len(rows), 2)
        self.assertEqual({row["bot_id"] for row in rows}, {first, second})

    async def test_a_companion_reply_does_not_wake_the_room(self):
        first, second = await self.bot(), await self.second_bot()
        room = await self.room("Replies", [first, second])
        await self.request("POST", f"/conversations/{room}/messages",
                           self.text(uid(), "Start", mentions=[first]))
        claim = await self.request("POST", "/executions/claim",
                                   {"operationId": uid(), "executorId": "worker"}, actor=first)
        work = claim["execution"]
        # An answer that names nobody is written by a companion, not a person: it must not
        # fan out into a fresh round for the other members.
        await self.request("POST", f"/conversations/{room}/executions/{work['id']}", {
            "operationId": uid(), "action": "complete", "executorId": "worker",
            "epoch": work["epoch"], "content": [{"type": "text", "text": "Done"}]}, actor=first)
        self.assertEqual([row["bot_id"] for row in await self.executions(room)], [first])
        # A companion naming another one is an explicit mention and still hands work on.
        await self.request("POST", f"/conversations/{room}/messages",
                           self.text(uid(), "Start again", mentions=[first]))
        claim = await self.request("POST", "/executions/claim",
                                   {"operationId": uid(), "executorId": "worker"}, actor=first)
        work = claim["execution"]
        await self.request("POST", f"/conversations/{room}/executions/{work['id']}", {
            "operationId": uid(), "action": "complete", "executorId": "worker",
            "epoch": work["epoch"], "content": [{"type": "text", "text": "Please review"}],
            "mentions": [second]}, actor=first)
        self.assertIn(second, [row["bot_id"] for row in await self.executions(room)])

    async def test_releasing_a_held_request_follows_the_reply_mode(self):
        first, second = await self.bot(), await self.second_bot()
        room = await self.room("Held", [first, second])
        state = await self.request("GET", f"/conversations/{room}/snapshot")
        held = await self.request("POST", f"/conversations/{room}/messages",
                                  self.text(uid(), "Arrange this", deferExecution=True))
        self.assertEqual(await self.executions(room), [])
        await self.request("POST", f"/conversations/{room}/messages/{held['id']}/continue",
                           {"operationId": uid(), "automatic": True})
        self.assertEqual({row["bot_id"] for row in await self.executions(room)}, {first, second})
        await self.mode(room, "mentioned")
        quiet = await self.request("POST", f"/conversations/{room}/messages",
                                   self.text(uid(), "Arrange quietly", deferExecution=True))
        await self.request("POST", f"/conversations/{room}/messages/{quiet['id']}/continue",
                           {"operationId": uid()})
        self.assertEqual(len(await self.executions(room)), 2)

    async def test_an_unaddressed_topic_reply_reaches_every_companion(self):
        first, second = await self.bot(), await self.second_bot()
        room = await self.room("Topics", [first, second])
        root = await self.request("POST", f"/conversations/{room}/messages",
                                  self.text(uid(), "Root"))
        reply = await self.request("POST", f"/conversations/{room}/messages",
                                   self.text(uid(), "In the topic",
                                             threadRootId=root["id"]))
        # This server does not declare groupSingleSpeaker, so it follows §4.1: a topic is
        # not a reason to pick one companion. The §4.0 queue's first-companion rule does
        # not apply here.
        rows = [row for row in await self.executions(room)
                if row["source_message_id"] == reply["id"]]
        self.assertEqual({row["bot_id"] for row in rows}, {first, second})
        # Naming one companion in a topic still reaches exactly that one.
        named = await self.request("POST", f"/conversations/{room}/messages",
                                   self.text(uid(), "Only you here", mentions=[second],
                                             threadRootId=root["id"]))
        rows = [row for row in await self.executions(room)
                if row["source_message_id"] == named["id"]]
        self.assertEqual([row["bot_id"] for row in rows], [second])

    async def test_a_plan_note_stays_with_its_step(self):
        first = await self.bot()
        room = await self.room("Notes", [first])
        source = await self.request("POST", f"/conversations/{room}/messages",
                                    self.text(uid(), "Plan this", mentions=[first],
                                              deferExecution=True))
        plan = await self.request("POST", f"/conversations/{room}/plans", {
            "operationId": uid(), "sourceMessageId": source["id"], "organizerId": first,
            "request": "Plan this", "steps": [{"botId": first, "task": "Build"}]})
        await self.request("POST", f"/conversations/{room}/plans/{plan['id']}",
                           {"operationId": uid(), "expectedRevision": plan["revision"],
                            "action": "start"})
        before = await self.executions(room)
        await self.request("POST", f"/conversations/{room}/plans/{plan['id']}/messages",
                           self.text(uid(), "One more thing"))
        # A note belongs to the running step; the all-mode fan-out must not double it.
        self.assertEqual(await self.executions(room), before)

    async def test_the_mode_is_validated_and_manager_only(self):
        first = await self.bot()
        room = await self.room("Settings", [first])
        await self.mode(room, "everyone", status=400)
        state = await self.request("GET", f"/conversations/{room}/snapshot")
        await self.request("PATCH", f"/conversations/{room}", {
            "operationId": uid(), "speakingMode": "sequential",
            "expectedRevision": state["room"]["revision"]}, status=400)
        direct = (await self.request("POST", "/conversations", {
            "operationId": uid(), "kind": "direct", "name": "Direct",
            "participants": [first], "sourceId": first}))["id"]
        state = await self.request("GET", f"/conversations/{direct}/snapshot")
        await self.request("PATCH", f"/conversations/{direct}", {
            "operationId": uid(), "responseMode": "all",
            "expectedRevision": state["room"]["revision"]}, status=403)

    async def test_an_older_database_gains_the_reply_mode(self):
        path = Path(self.directory.name)/"older.sqlite"
        raw = sqlite3.connect(path)
        raw.executescript("""CREATE TABLE room_settings (
            room TEXT PRIMARY KEY, topic TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1)));""")
        raw.close()
        store = Store(path)
        try:
            owner = store.create_user("Old owner")
            bot = store.register_bot(owner["actorId"], {
                "kind": "bot", "name": "Old companion", "externalId": "old"})["id"]
            room = store.create_room(owner["actorId"], {
                "kind": "group", "name": "Old group", "participants": [bot]})["id"]
            row = store.db.execute("SELECT * FROM rooms WHERE id=?", (room,)).fetchone()
            view = store.room_view(row)
            self.assertEqual((view["response_mode"], view["speaking_mode"]), ("all", "auto"))
        finally:
            store.db.close()


if __name__ == "__main__":
    unittest.main()
