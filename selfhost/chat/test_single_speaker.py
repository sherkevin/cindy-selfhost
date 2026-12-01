"""The §4.0 turn-taking queue: one companion speaks, the server advances the first five."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from server import build_app
from store import Store, uid


class SingleSpeaker(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # A deployment declares the capability for every client at once; the queue replaces the
        # discussion rounds only on such a server (bot-group-chat.md §4.0).
        env = mock.patch.dict(os.environ, {"AINDY_SINGLE_SPEAKER": "1"})
        env.start()
        self.addCleanup(env.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "queue.sqlite"
        self.db = Store(self.path)
        self.addCleanup(self.db.db.close)
        self.owner = self.db.create_user("Queue owner")
        self.bots = [self.db.register_bot(self.owner["actorId"],
                                          {"kind": "bot", "name": f"Speaker {index}",
                                           "externalId": f"speaker-{index}"})["id"]
                     for index in range(6)]
        self.room = self.db.create_room(self.owner["actorId"],
                                        {"kind": "group", "name": "Queue room",
                                         "participants": self.bots})["id"]
        self.client = TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def request(self, method, path, data=None, *, bot=None, status=200, token=None):
        headers = {"Authorization": "Bearer " + (token or self.owner["token"])}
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

    async def post_message(self, text, mentions):
        return await self.post(f"conversations/{self.room}/messages",
                               {"operationId": uid(),
                                "content": [{"type": "text", "text": text}],
                                "mentions": list(mentions)})

    async def plans(self):
        return await self.request("GET", f"conversations/{self.room}/plans")

    async def executions(self):
        return await self.request("GET", f"conversations/{self.room}/executions")

    async def claim(self, bot):
        result = await self.post("executions/claim",
                                 {"operationId": uid(), "executorId": "worker"}, bot=bot)
        return result["execution"]

    async def complete(self, work, text):
        return await self.post(f"conversations/{self.room}/executions/{work['id']}",
                               {"operationId": uid(), "executorId": "worker",
                                "epoch": work["epoch"], "action": "complete",
                                "content": [{"type": "text", "text": text}]},
                               bot=work["bot_id"])

    async def act(self, plan, action, revision, *, status=200, token=None):
        return await self.post(f"conversations/{self.room}/plans/{plan['id']}",
                               {"operationId": uid(), "expectedRevision": revision,
                                "action": action}, status=status, token=token)

    async def test_me_declares_the_capability(self):
        me = await self.request("GET", "me")
        self.assertEqual(me["capabilities"]["groupSingleSpeaker"], 1)

    async def test_a_named_group_takes_turns_behind_one_queue(self):
        sent = await self.post_message("Talk this over", [self.bots[0], self.bots[1], self.bots[2]])
        plan, = await self.plans()
        self.assertEqual((plan["kind"], plan["status"], plan["current_step"]), ("talk", "running", 0))
        self.assertEqual([step["botId"] for step in plan["steps"]],
                         [self.bots[0], self.bots[1], self.bots[2]])
        self.assertEqual(plan["activeExecution"]["status"], "queued")
        first = await self.claim(self.bots[0])
        self.assertEqual(first["context_seq"], sent["seq"])
        self.assertEqual(first["plan_id"], plan["id"])
        await self.complete(first, "First answer")
        plan, = await self.plans()
        self.assertEqual((plan["status"], plan["current_step"]), ("running", 1))
        self.assertEqual(plan["steps"][0]["status"], "done")
        self.assertIsNotNone(plan["steps"][0]["resultMessageId"])
        second = await self.claim(self.bots[1])
        self.assertGreater(int(second["context_seq"]), int(first["context_seq"]))
        await self.complete(second, "Second answer")
        third = await self.claim(self.bots[2])
        await self.complete(third, "Third answer")
        plan, = await self.plans()
        self.assertEqual(plan["status"], "done")
        self.assertEqual([step["status"] for step in plan["steps"]], ["done"] * 3)
        messages = await self.request("GET", f"conversations/{self.room}/messages")
        posted = [message for message in messages if message["author"]["kind"] == "bot"]
        self.assertEqual(len(posted), 3)

    async def test_a_new_question_cancels_an_older_held_request(self):
        # A request held for an arrangement is older than this question; its two-minute
        # fallback must not answer beside the queue.
        held = await self.post(f"conversations/{self.room}/messages",
                               {"operationId": uid(),
                                "content": [{"type": "text", "text": "Arrange this"}],
                                "deferExecution": True})
        await self.post_message("Never mind, this one", [])
        row = self.db.db.execute("SELECT released FROM message_deferrals WHERE message=?",
                                 (held["id"],)).fetchone()
        self.assertIsNotNone(row["released"])
        plan, = await self.plans()
        self.assertEqual(plan["request_text"], "Never mind, this one")
        self.assertEqual([step["botId"] for step in plan["steps"]], self.bots)
        executions = await self.executions()
        self.assertEqual([work["source_message_id"] for work in executions],
                         [plan["source_message_id"]])

    async def test_only_the_first_five_turns_run_by_themselves(self):
        await self.post_message("Six of you", self.bots)
        for index in range(5):
            work = await self.claim(self.bots[index])
            await self.complete(work, f"Answer {index}")
        plan, = await self.plans()
        # The fifth answer closes the automatic run; the sixth waits for the person.
        self.assertEqual((plan["status"], plan["current_step"]), ("waiting", 4))
        self.assertEqual(plan["steps"][5]["status"], "pending")
        self.assertEqual([row["status"] for row in await self.executions()].count("queued"), 0)
        await self.act(plan, "continue", plan["revision"])
        plan, = await self.plans()
        self.assertEqual((plan["status"], plan["current_step"]), ("running", 5))
        work = await self.claim(self.bots[5])
        await self.complete(work, "Answer 5")
        plan, = await self.plans()
        self.assertEqual(plan["status"], "done")

    async def test_a_single_companion_answers_without_a_queue(self):
        bot = self.bots[0]
        room = self.db.create_room(self.owner["actorId"],
                                   {"kind": "group", "name": "Solo room",
                                    "participants": [bot]})["id"]
        await self.post(f"conversations/{room}/messages",
                        {"operationId": uid(), "content": [{"type": "text", "text": "Alone"}],
                         "mentions": [bot]})
        self.assertEqual(await self.request("GET", f"conversations/{room}/plans"), [])
        rows = await self.request("GET", f"conversations/{room}/executions")
        self.assertEqual([row["status"] for row in rows], ["queued"])

    async def test_a_mentioned_only_group_stays_quiet(self):
        revision = self.db.db.execute("SELECT revision FROM rooms WHERE id=?",
                                      (self.room,)).fetchone()[0]
        await self.request("PATCH", f"conversations/{self.room}",
                           {"operationId": uid(), "expectedRevision": revision,
                            "responseMode": "mentioned"})
        await self.post(f"conversations/{self.room}/messages",
                        {"operationId": uid(), "content": [{"type": "text", "text": "Nobody"}]})
        self.assertEqual(await self.plans(), [])
        self.assertEqual(await self.executions(), [])

    async def test_a_waiting_queue_yields_to_a_new_request(self):
        await self.post_message("First question", self.bots)
        for index in range(5):
            work = await self.claim(self.bots[index])
            await self.complete(work, f"Answer {index}")
        old, = await self.plans()
        self.assertEqual(old["status"], "waiting")
        await self.post_message("Second question", [self.bots[0], self.bots[1]])
        plans = await self.plans()
        stopped = next(plan for plan in plans if plan["id"] == old["id"])
        self.assertEqual(stopped["status"], "stopped")
        current, = [plan for plan in plans if plan["id"] != old["id"]]
        self.assertEqual((current["kind"], current["status"], current["current_step"]),
                         ("talk", "running", 0))
        self.assertEqual([step["botId"] for step in current["steps"]],
                         [self.bots[0], self.bots[1]])
        queued = [row for row in await self.executions()
                  if row["source_message_id"] == current["source_message_id"]]
        self.assertEqual([row["bot_id"] for row in queued], [self.bots[0]])

    async def test_a_topic_answers_names_in_order_without_a_queue(self):
        root = self.db.post(self.room, self.owner["actorId"],
                            {"content": [{"type": "text", "text": "Root"}]}, quiet=True)
        reply = await self.post(f"conversations/{self.room}/messages",
                                {"operationId": uid(),
                                 "content": [{"type": "text", "text": "In the topic"}],
                                 "threadRootId": root["id"],
                                 "mentions": [self.bots[2], self.bots[0]]})
        self.assertEqual(await self.plans(), [])

        def queued_for(message):
            return [row[0] for row in self.db.db.execute(
                "SELECT bot FROM group_work WHERE source=? ORDER BY rowid", (message["id"],))]

        self.assertEqual(queued_for(reply), [self.bots[2], self.bots[0]])
        quiet = await self.post(f"conversations/{self.room}/messages",
                                {"operationId": uid(),
                                 "content": [{"type": "text", "text": "Nobody named"}]})
        self.assertEqual(queued_for(quiet), [self.bots[0]])

    async def test_a_message_during_a_turn_wakes_companions_without_another_card(self):
        await self.post_message("Question", [self.bots[0], self.bots[1], self.bots[2]])
        plan, = await self.plans()
        await self.claim(self.bots[0])
        extra = await self.post_message("Meanwhile", [self.bots[2]])
        plans = await self.plans()
        self.assertEqual(len(plans), 1)
        self.assertEqual((plans[0]["id"], plans[0]["status"]), (plan["id"], "running"))
        rows = [row for row in await self.executions()
                if row["source_message_id"] == extra["id"]]
        self.assertEqual([(row["bot_id"], row["status"]) for row in rows],
                         [(self.bots[2], "queued")])
        self.assertIsNone(rows[0].get("plan_id"))

    async def test_the_organizers_words_join_the_turn_that_is_answering(self):
        await self.post_message("Question", [self.bots[0], self.bots[1]])
        plan, = await self.plans()
        work = await self.claim(self.bots[0])
        note = await self.post_message("Also consider this", [])
        plans = await self.plans()
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0]["status"], "running")
        self.assertEqual(plans[0]["note_message_ids"], [note["id"]])
        self.assertEqual([row for row in await self.executions()
                          if row["source_message_id"] == note["id"]], [])
        await self.complete(work, "Answer with the note")
        plan, = await self.plans()
        self.assertEqual((plan["status"], plan["current_step"]), ("running", 1))

    async def test_a_waiting_queue_also_yields_to_a_single_name(self):
        await self.post_message("First question", self.bots)
        for index in range(5):
            work = await self.claim(self.bots[index])
            await self.complete(work, f"Answer {index}")
        old, = await self.plans()
        self.assertEqual(old["status"], "waiting")
        later = await self.post_message("Only you", [self.bots[3]])
        plans = await self.plans()
        self.assertEqual([(plan["id"], plan["status"]) for plan in plans],
                         [(old["id"], "stopped")])
        queued = [row for row in await self.executions()
                  if row["source_message_id"] == later["id"]]
        self.assertEqual([(row["bot_id"], row["status"]) for row in queued],
                         [(self.bots[3], "queued")])

    async def test_a_released_request_opens_the_queue_not_a_round(self):
        held = await self.post(f"conversations/{self.room}/messages",
                               {"operationId": uid(), "deferExecution": True,
                                "content": [{"type": "text", "text": "After planning"}],
                                "mentions": [self.bots[0], self.bots[1]]})
        self.assertEqual(await self.plans(), [])
        await self.post(f"conversations/{self.room}/messages/{held['id']}/continue",
                        {"operationId": uid()})
        plan, = await self.plans()
        self.assertEqual((plan["kind"], plan["status"], len(plan["steps"])),
                         ("talk", "running", 2))
        self.assertEqual([step["botId"] for step in plan["steps"]],
                         [self.bots[0], self.bots[1]])

    async def test_an_old_continue_asks_one_more_turn_without_a_queue(self):
        sent = await self.post_message("One more", [self.bots[2]])
        await self.post(f"conversations/{self.room}/messages/{sent['id']}/continue",
                        {"operationId": uid()})
        self.assertEqual(await self.plans(), [])
        rows = self.db.db.execute("SELECT bot FROM group_work WHERE source=? ORDER BY rowid",
                                  (sent["id"],)).fetchall()
        self.assertEqual([row[0] for row in rows], [self.bots[2], self.bots[2]])

    async def test_stopping_the_queue_stops_the_turn_it_is_answering(self):
        await self.post_message("Stop this", [self.bots[0], self.bots[1]])
        plan, = await self.plans()
        work = await self.claim(self.bots[0])
        await self.act(plan, "stop", plan["revision"])
        plan, = await self.plans()
        self.assertEqual(plan["status"], "stopped")
        rows = await self.executions()
        self.assertEqual(next(row for row in rows if row["bot_id"] == self.bots[0])["status"],
                         "stopping")
        await self.post(f"conversations/{self.room}/executions/{work['id']}",
                        {"operationId": uid(), "executorId": "worker", "epoch": work["epoch"],
                         "action": "complete",
                         "content": [{"type": "text", "text": "late"}]},
                        bot=self.bots[0], status=409)

    async def test_a_turn_that_says_nothing_is_reported_as_skipped(self):
        await self.post_message("Speak if you can", [self.bots[0], self.bots[1]])
        work = await self.claim(self.bots[0])
        # NO_REPLY settles the turn without a companion message.
        await self.post(f"conversations/{self.room}/executions/{work['id']}",
                        {"operationId": uid(), "executorId": "worker", "epoch": work["epoch"],
                         "action": "complete"}, bot=self.bots[0])
        plan, = await self.plans()
        self.assertEqual(plan["steps"][0]["status"], "done")
        self.assertIn("resultMessageId", plan["steps"][0])
        self.assertIsNone(plan["steps"][0]["resultMessageId"])
        self.assertEqual((plan["status"], plan["current_step"]), ("running", 1))
        messages = await self.request("GET", f"conversations/{self.room}/messages")
        self.assertEqual([message for message in messages
                          if message["author"]["kind"] == "bot"], [])

    async def test_only_the_companions_owner_may_stop_through_the_card(self):
        second = self.db.create_user("Second person")
        self.db.db.execute("INSERT INTO members VALUES(?,?,'member')",
                           (self.room, second["actorId"]))
        await self.post(f"conversations/{self.room}/messages",
                        {"operationId": uid(),
                         "content": [{"type": "text", "text": "Two of you"}],
                         "mentions": [self.bots[0], self.bots[1]]},
                        token=second["token"])
        plan, = await self.plans()
        # The group owner did not ask for this queue.
        await self.act(plan, "stop", plan["revision"], status=403)
        # Its creator may not end another person's companions through the card either.
        await self.act(plan, "stop", plan["revision"], status=403,
                       token=second["token"])
        plan, = await self.plans()
        self.assertEqual((plan["status"], plan["current_step"]), ("running", 0))


if __name__ == "__main__":
    unittest.main()
