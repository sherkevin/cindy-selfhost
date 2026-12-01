"""How much a companion may do in one group, and what revocation actually stops."""
import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from server import build_app
from store import Store, uid


class BotAccess(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)/"access.sqlite"
        self.db = Store(self.path)
        self.addCleanup(self.db.db.close)
        self.owner = self.db.create_user("Group owner")
        self.outsider = self.db.create_user("Separate account")
        self.bot = self.db.register_bot(self.owner["actorId"], {"kind":"bot","name":"Helper","externalId":"helper"})["id"]
        self.idle = self.db.register_bot(self.owner["actorId"], {"kind":"bot","name":"Elsewhere","externalId":"elsewhere"})["id"]
        self.room = self.db.create_room(self.owner["actorId"], {"kind":"group","name":"Access",
                        "participants":[self.bot]})["id"]
        self.client = TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def call(self, method, path, data=None, *, user=None, actor=None, status=200):
        user = self.owner if user is None else user
        headers = {"Authorization":"Bearer "+user["token"]}
        if actor:
            headers["X-Chat-Actor"] = actor
        async with self.client.request(method, "/v1/"+path, json=data, headers=headers) as response:
            result = await response.json()
            self.assertEqual(response.status, status, result)
            if status != 200:
                self.assertIsInstance(result["error"]["code"], str)
            return result

    async def grant(self, access, expected, *, actorId=None, status=200, user=None, op=None):
        return await self.call("POST", f"conversations/{self.room}/bot-access",
            {"operationId":op or uid(), "actorId":actorId or self.bot, "access":access,
             "expectedRevision":expected}, user=user, status=status)

    async def member(self, bot=None):
        snapshot = await self.call("GET", f"conversations/{self.room}/snapshot")
        return next(m for m in snapshot["members"] if m["id"] == (bot or self.bot))

    async def mention(self, text="Please look"):
        return await self.call("POST", f"conversations/{self.room}/messages",
            {"operationId":uid(), "content":[{"type":"text","text":text}], "mentions":[self.bot]})

    async def claim(self):
        return (await self.call("POST", "executions/claim",
            {"operationId":uid(), "executorId":"worker"}, actor=self.bot))["execution"]

    async def test_a_member_without_a_grant_talks_without_tools(self):
        seen = await self.member()
        self.assertEqual((seen["guestAccess"], seen["accessRevision"]), ("chat", 1))
        await self.mention()
        work = await self.claim()
        self.assertEqual((work["access_mode"], work["access_revision"]), ("chat", 1))

    async def test_the_owner_switches_the_grant_and_the_revision_moves(self):
        self.assertEqual(await self.grant("tools", 1),
                         {"actorId": self.bot, "guestAccess": "tools", "accessRevision": 2})
        self.assertEqual((await self.member())["guestAccess"], "tools")
        await self.mention()
        work = await self.claim()
        self.assertEqual((work["access_mode"], work["access_revision"]), ("tools", 2))
        # A device still on the old revision is refused instead of overwriting the newer choice.
        await self.grant("none", 1, status=409)
        self.assertEqual((await self.member())["guestAccess"], "tools")

    async def test_revoking_cancels_queued_work_and_a_retry_starts_nothing(self):
        await self.mention("First")
        await self.grant("none", 1)
        self.assertIsNone(await self.claim())
        retried = await self.mention("Second")
        self.assertIsNone(await self.claim())
        # The retry is an ordinary group message; it just produces no execution.
        page = await self.call("GET", f"conversations/{self.room}/messages?limit=10")
        self.assertIn(retried["id"], [m["id"] for m in page])
        self.assertEqual((await self.member())["guestAccess"], "none")

    async def test_revoking_also_stops_a_running_execution(self):
        await self.mention()
        work = await self.claim()
        self.assertEqual(work["status"], "running")
        await self.grant("none", 1)
        late = await self.call("POST", f"conversations/{self.room}/executions/{work['id']}",
            {"operationId":uid(), "action":"complete", "executorId":"worker", "epoch":work["epoch"],
             "content":[{"type":"text","text":"Late answer"}]}, actor=self.bot, status=409)
        self.assertIn(late["error"]["code"], ("STALE_EXECUTOR", "INVALID_STATE"))

    async def test_only_the_companions_owner_may_set_it(self):
        await self.call("POST", f"conversations/{self.room}/bot-access",
            {"operationId":uid(), "actorId":self.bot, "access":"none", "expectedRevision":1},
            user=self.outsider, status=403)
        await self.grant("none", 1, actorId=self.idle, status=403)
        await self.grant("none", 1, actorId=self.owner["actorId"], status=403)
        self.assertEqual((await self.member())["guestAccess"], "chat")

    async def test_shape_replay_and_revision_are_enforced(self):
        for body in ({"operationId":uid(), "actorId":self.bot, "access":"none"},
                     {"operationId":uid(), "actorId":self.bot, "access":"all", "expectedRevision":1},
                     {"operationId":uid(), "actorId":self.bot, "access":"none", "expectedRevision":0},
                     {"operationId":uid(), "actorId":self.bot, "access":"none", "expectedRevision":1, "extra":1}):
            await self.call("POST", f"conversations/{self.room}/bot-access", body, status=400)
        first = await self.grant("chat", 1, op="same-operation")
        self.assertEqual(await self.grant("chat", 1, op="same-operation"), first)
        await self.grant("tools", 1, op="same-operation", status=409)
        self.assertEqual((await self.member())["guestAccess"], "chat")


if __name__ == "__main__":
    unittest.main()
