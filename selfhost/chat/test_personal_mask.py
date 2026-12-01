"""One person's companion answers for them, and what their mention inbox then shows."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from server import build_app
from store import Store, uid


def clock_of(moment):
    return moment.strftime("%H:%M")


def settings(**overrides):
    return {"companionId": None, "enabled": True, "trigger": "always", "start": "00:00", "end": "23:59",
            "timeZone": "UTC", "resumeMinutes": 30, "collectTodos": False, "digest": "manual", **overrides}


class PersonalMask(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "mask.sqlite"
        self.db = Store(self.path)
        self.addCleanup(self.db.db.close)
        self.owner = self.db.create_user("Group owner")
        self.person = self.db.create_user("Person asked")
        self.outsider = self.db.create_user("Elsewhere")
        self.owner_bot = self.db.register_bot(self.owner["actorId"], {"kind": "bot", "name": "Owner helper",
                                                                     "externalId": "owner-helper"})["id"]
        self.companion = self.db.register_bot(self.person["actorId"], {"kind": "bot", "name": "Stand-in",
                                                                      "externalId": "stand-in"})["id"]
        self.room = self.db.create_room(self.owner["actorId"], {"kind": "group", "name": "Proxy",
                                                                "participants": [self.owner_bot]})["id"]
        self.db.db.execute("INSERT INTO members VALUES(?,?,'member')", (self.room, self.person["actorId"]))
        self.db.notify_members_changed(self.room, [self.person["actorId"]], [self.owner["actorId"]])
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

    async def save(self, user, expected=1, op=None, status=200, **overrides):
        return await self.call("POST", f"conversations/{self.room}/mask",
                               {"operationId": op or uid(), "type": "save", "expectedRevision": expected,
                                "settings": settings(**overrides)}, user=user, status=status)

    async def act(self, user, kind, status=200):
        return await self.call("POST", f"conversations/{self.room}/mask",
                               {"operationId": uid(), "type": kind}, user=user, status=status)

    async def say(self, text, mentions=(), *, user=None, actor=None, status=200, **extra):
        return await self.call("POST", f"conversations/{self.room}/messages",
                               {"operationId": uid(), "content": [{"type": "text", "text": text}],
                                "mentions": list(mentions), **extra}, user=user, actor=actor, status=status)

    async def claim(self):
        return (await self.call("POST", "executions/claim", {"operationId": uid(), "executorId": "stand-in-worker"},
                                user=self.person, actor=self.companion))["execution"]

    async def answer(self, work, text="Answered for you"):
        return await self.call("POST", f"conversations/{self.room}/executions/{work['id']}",
                               {"operationId": uid(), "action": "complete", "executorId": "stand-in-worker",
                                "epoch": work["epoch"], "content": [{"type": "text", "text": text}]},
                               user=self.person, actor=self.companion)

    async def inbox(self, user=None, scope="personal-unread", **params):
        query = "&".join(f"{k}={v}" for k, v in {"scope": scope, "limit": 100, **params}.items())
        return await self.call("GET", f"conversations/{self.room}/mentions?{query}", user=user)

    def state_of(self, user, status=200):
        return self.call("GET", f"conversations/{self.room}/mask", user=user, status=status)

    async def test_a_person_binds_their_own_companion_and_reads_it_back(self):
        before = await self.state_of(self.person)
        self.assertEqual((before["status"], before["revision"]), ("unbound", 1))
        self.assertEqual([c["id"] for c in before["companions"]], [self.companion])
        self.assertEqual(before["defaultCompanionId"], self.companion)
        self.assertIsNone(before["settings"]["companionId"])
        saved = await self.save(self.person, companionId=self.companion)
        self.assertEqual((saved["status"], saved["revision"]), ("enabled", 2))
        self.assertEqual(saved["settings"]["companionId"], self.companion)
        self.assertEqual(saved["self"]["id"], self.person["actorId"])
        self.assertEqual([c["id"] for c in saved["companions"]], [self.companion])
        # Turning it off keeps the binding and reports the setting rather than a live stand-in.
        off = await self.save(self.person, expected=2, companionId=self.companion, enabled=False)
        self.assertEqual((off["status"], off["revision"]), ("off", 3))

    async def test_a_mention_of_the_person_is_answered_by_their_companion(self):
        await self.save(self.person, companionId=self.companion)
        question = await self.say("Could you check this?", [self.person["actorId"]])
        work = await self.claim()
        self.assertEqual((work["mask_owner_id"], work["mask_kind"]), (self.person["actorId"], "reply"))
        self.assertEqual((work["access_mode"], work["access_revision"]), ("owner", 1))
        self.assertEqual(work["requester_id"], self.person["actorId"])
        self.assertEqual(work["source_message_id"], question["id"])
        await self.answer(work, "Checked, the answer is 42")
        page = await self.call("GET", f"conversations/{self.room}/messages?limit=10")
        reply = next(m for m in page if m["id"] != question["id"])
        self.assertEqual(reply["authorId"], self.companion)
        self.assertEqual(reply["author"]["name"], "Stand-in")
        self.assertEqual(reply["maskAttribution"]["self"], {"id": self.person["actorId"], "name": "Person asked", "avatarUrl": None})
        self.assertEqual(reply["maskAttribution"]["companion"]["id"], self.companion)
        # The companion answers in the group without becoming one of its members.
        members = await self.call("GET", f"conversations/{self.room}/members")
        self.assertNotIn(self.companion, [m["id"] for m in members])
        # The inbox pairs the question with the stand-in's answer; nobody else's inbox sees it.
        seen = await self.inbox(self.person)
        self.assertEqual([m["id"] for m in seen["messages"]], [question["id"]])
        self.assertEqual(seen["messages"][0]["reply"]["maskAttribution"]["companion"]["name"], "Stand-in")
        self.assertEqual(seen["messages"][0]["reply"]["content"], [{"type": "text", "text": "Checked, the answer is 42"}])
        self.assertEqual((await self.inbox(self.owner))["messages"], [])

    async def test_a_companion_asked_as_itself_is_not_answered_twice(self):
        await self.save(self.person, companionId=self.companion)
        await self.say("Both of you", [self.person["actorId"]])
        self.assertIsNotNone(await self.claim())
        # The companion is not a member, so a mention of it alone cannot be posted at all.
        await self.say("Only the stand-in", [self.companion], status=403)

    async def test_the_person_writing_for_themselves_stops_a_manual_stand_in(self):
        await self.save(self.person, companionId=self.companion, trigger="manual")
        self.assertEqual((await self.state_of(self.person))["status"], "enabled")
        await self.say("I am here", user=self.person)
        paused = await self.state_of(self.person)
        self.assertEqual((paused["status"], paused["manualRunning"]), ("paused", False))
        await self.say("Are you there?", [self.person["actorId"]])
        self.assertIsNone(await self.claim())
        # Resuming is the person's own decision, and the next mention is answered again.
        self.assertEqual((await self.act(self.person, "resume"))["status"], "enabled")
        await self.say("Are you back?", [self.person["actorId"]])
        self.assertIsNotNone(await self.claim())

    async def test_a_permanent_stand_in_keeps_answering_while_the_person_writes(self):
        await self.save(self.person, companionId=self.companion, trigger="always")
        await self.say("I am here too", user=self.person)
        self.assertEqual((await self.state_of(self.person))["status"], "enabled")
        await self.say("Still there?", [self.person["actorId"]])
        self.assertIsNotNone(await self.claim())

    async def test_a_scheduled_stand_in_answers_only_inside_its_window(self):
        now = datetime.now(timezone.utc)
        inside = await self.save(self.person, companionId=self.companion, trigger="scheduled",
                                 start=clock_of(now - timedelta(hours=1)), end=clock_of(now + timedelta(hours=1)))
        self.assertEqual(inside["status"], "enabled")
        outside = await self.save(self.person, expected=2, companionId=self.companion, trigger="scheduled",
                                  start=clock_of(now + timedelta(hours=2)), end=clock_of(now + timedelta(hours=3)))
        self.assertEqual(outside["status"], "waiting")
        await self.say("Outside the window", [self.person["actorId"]])
        self.assertIsNone(await self.claim())

    async def test_stopping_cancels_a_queued_answer_and_only_resume_restores_it(self):
        await self.save(self.person, companionId=self.companion)
        await self.say("First question", [self.person["actorId"]])
        await self.act(self.person, "stop")
        self.assertIsNone(await self.claim())
        self.assertEqual((await self.state_of(self.person))["status"], "paused")
        await self.say("Second question", [self.person["actorId"]])
        self.assertIsNone(await self.claim())
        await self.act(self.person, "resume")
        await self.say("Third question", [self.person["actorId"]])
        work = await self.claim()
        self.assertEqual(work["status"], "running")

    async def test_the_inbox_lists_unread_then_history_and_reads_apart_from_the_chat_cursor(self):
        await self.save(self.person, companionId=self.companion)
        first = await self.say("First", [self.person["actorId"]])
        second = await self.say("Second", [self.person["actorId"]])
        unread = await self.inbox(self.person)
        self.assertEqual([m["id"] for m in unread["messages"]], [second["id"], first["id"]])
        self.assertEqual((await self.inbox(self.person, limit=1))["hasMore"], True)
        page = await self.inbox(self.person, limit=1)
        self.assertEqual([m["id"] for m in page["messages"]], [second["id"]])
        older = await self.inbox(self.person, before=second["seq"])
        self.assertEqual([m["id"] for m in older["messages"]], [first["id"]])
        snapshot = await self.call("GET", f"conversations/{self.room}/snapshot", user=self.person)
        before_read = snapshot["reads"]
        await self.call("POST", f"conversations/{self.room}/mentions/read",
                        {"operationId": uid(), "messageIds": [second["id"]]}, user=self.person)
        self.assertEqual([m["id"] for m in (await self.inbox(self.person))["messages"]], [first["id"]])
        self.assertEqual([m["id"] for m in (await self.inbox(self.person, scope="personal-history"))["messages"]],
                         [second["id"], first["id"]])
        # Confirming a mention is not the same as reading the conversation around it.
        self.assertEqual((await self.call("GET", f"conversations/{self.room}/snapshot",
                                          user=self.person))["reads"], before_read)

    async def test_a_broadcast_and_a_deleted_mention_stay_out_of_the_inbox(self):
        await self.save(self.person, companionId=self.companion)
        await self.say("Everyone pays attention", [self.person["actorId"]], mentionAudience="everyone")
        self.assertEqual((await self.inbox(self.person))["messages"], [])
        kept = await self.say("Only you", [self.person["actorId"]])
        await self.call("POST", f"conversations/{self.room}/messages/{kept['id']}", {"operationId": uid()},
                        status=404)
        self.assertEqual([m["id"] for m in (await self.inbox(self.person))["messages"]], [kept["id"]])

    async def test_only_the_person_may_read_or_change_their_own_binding(self):
        await self.call("GET", f"conversations/{self.room}/mask", user=self.outsider, status=403)
        await self.call("GET", f"conversations/{self.room}/mentions", user=self.outsider, status=403)
        await self.save(self.person, companionId=self.companion)
        # Another account cannot bind a companion that is not theirs.
        await self.call("POST", f"conversations/{self.room}/mask",
                        {"operationId": uid(), "type": "save", "expectedRevision": 1,
                         "settings": settings(companionId=self.companion)}, status=403)
        # A bot never has a personal binding of its own.
        await self.call("GET", f"conversations/{self.room}/mask", actor=self.owner_bot, user=self.owner, status=403)

    async def test_the_setting_shape_revision_and_replay_are_enforced(self):
        for broken in ({**settings(companionId=self.companion), "trigger": "sometimes"},
                       {**settings(companionId=self.companion), "start": "9:00"},
                       {**settings(companionId=self.companion), "timeZone": "Mars/Olympus"},
                       {**settings(companionId=self.companion), "resumeMinutes": -1},
                       {**settings(companionId=self.companion), "extra": 1},
                       {k: v for k, v in settings(companionId=self.companion).items() if k != "digest"}):
            await self.call("POST", f"conversations/{self.room}/mask",
                            {"operationId": uid(), "type": "save", "expectedRevision": 1, "settings": broken}, status=400)
        await self.call("POST", f"conversations/{self.room}/mask",
                        {"operationId": uid(), "type": "save", "expectedRevision": 1,
                         "settings": settings(companionId=self.owner_bot)}, user=self.person, status=403)
        first = await self.save(self.person, companionId=self.companion, op="same-operation")
        self.assertEqual(await self.save(self.person, companionId=self.companion, op="same-operation"), first)
        # The same operation may not carry a different body, and a stale revision never overwrites.
        await self.call("POST", f"conversations/{self.room}/mask",
                        {"operationId": "same-operation", "type": "save", "expectedRevision": 2,
                         "settings": settings(companionId=self.companion)}, user=self.person, status=409)
        await self.save(self.person, expected=1, companionId=self.companion, status=409)
        # A digest is a separate private report that this server does not issue yet.
        await self.act(self.person, "digest", status=400)


if __name__ == "__main__":
    unittest.main()
