import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from server import build_app
from store import Store, uid


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)/"groups.sqlite"
        self.db = Store(self.path)
        self.addCleanup(self.db.db.close)
        self.owner = self.db.create_user("Local test owner")
        self.outsider = self.db.create_user("Separate account")
        self.bot = self.db.register_bot(self.owner["actorId"], {"kind":"bot","name":"Lead","externalId":"lead"})["id"]
        self.peer = self.db.register_bot(self.owner["actorId"], {"kind":"bot","name":"Reviewer","externalId":"review"})["id"]
        self.rooms = [self.db.create_room(self.owner["actorId"], {"kind":"group","name":name,
                      "participants":[self.bot,self.peer]})["id"] for name in ("Room A","Room B")]
        await self.open_service()

    async def open_service(self):
        self.client = TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def api(self, path, data, *, bot=None, status=200, user=None):
        headers = {"Authorization":"Bearer "+(user or self.owner)["token"]}
        if bot:
            headers["X-Chat-Actor"] = bot
        async with self.client.post("/v1/"+path,headers=headers,json=data) as response:
            result = await response.json()
            self.assertEqual(response.status,status,result)
            return result

    async def mention(self, room, who=None, text="Check this"):
        return await self.api(f"conversations/{room}/messages", {
            "operationId":uid(),"content":[{"type":"text","text":text}],"mentions":[who or self.bot]})

    async def claim(self, bot, **fields):
        payload = {"operationId":uid(),"executorId":"worker",**fields}
        return (await self.api("executions/claim",payload,bot=bot))["execution"]

    async def test_parallel_rooms_same_identity_and_serial_turns(self):
        first, second = self.rooms
        early = await self.mention(first)
        other = await self.mention(second)
        claims = await asyncio.gather(*(self.claim(self.bot) for _ in range(5)))
        actual = {c["source_message_id"]:c for c in claims if c}
        self.assertEqual(set(actual),{early["id"],other["id"]})
        work = actual[early["id"]]
        complete = {"operationId":"settle","action":"complete","executorId":"worker","epoch":work["epoch"],
                    "content":[{"type":"text","text":"Please review"}],"mentions":[self.peer]}
        url = f"conversations/{first}/executions/{work['id']}"
        await self.api(url, complete,bot=self.bot)
        await self.api(url, complete,bot=self.bot)
        review = await self.claim(self.peer)
        self.assertEqual((review["conversation_id"],review["access_mode"]),(first,"chat"))
        self.assertIsNone(await self.claim(self.peer))
        # A person's next message opens a new round rather than stacking behind the finished one
        # (§4.2). The same companion's earlier turn is already settled, so this is its next turn.
        late = await self.mention(first)
        self.assertEqual((await self.claim(self.bot))["source_message_id"],late["id"])

    async def test_crash_expiry_reclaim_and_late_result(self):
        room = self.rooms[0]
        await self.mention(room)
        original = await self.claim(self.bot,operationId="first")
        await self.client.close()
        await self.open_service()
        self.assertEqual((await self.claim(self.bot,operationId="first"))["id"], original["id"])
        # Advance this fixture to expiry without delaying the test for 90 seconds.
        self.db.db.execute("UPDATE group_work SET expires=0 WHERE id=?", (original["id"],))
        replacement = await self.claim(self.bot, executorId="replacement")
        self.assertEqual(replacement["epoch"],original["epoch"]+1)
        await self.api("executions/claim",{"operationId":"first","executorId":"worker"},bot=self.bot,status=409)
        endpoint = f"conversations/{room}/executions/{original['id']}"
        await self.api(endpoint, {"operationId":uid(),"action":"complete","epoch":original["epoch"],
            "executorId":"worker","content":[{"type":"text","text":"late result"}]},bot=self.bot,status=409)
        self.assertEqual(len(self.db.page(room,{})),1)

    async def test_membership_revocation_and_account_boundary(self):
        room = self.rooms[0]
        await self.mention(room)
        await self.api("executions/availability",{"botIds":[self.bot]},user=self.outsider,status=403)
        await self.api("executions/claim",{"operationId":uid(),"executorId":"other"},
                       bot=self.bot,user=self.outsider,status=403)
        self.assertTrue((await self.api("executions/availability",{"botIds":[self.bot]}))["items"][0]["pending"])
        work = await self.claim(self.bot)
        for action in ("remove","invite"):
            await self.api(f"conversations/{room}/members",{"operationId":uid(),"action":action,"actorId":self.bot})
        endpoint = f"conversations/{room}/executions/{work['id']}"
        await self.api(endpoint,{"operationId":uid(),"executorId":"worker","action":"heartbeat","epoch":1},
                       bot=self.bot,status=409)
        self.assertIsNone(await self.claim(self.bot))

    async def test_handoffs_share_one_budget_across_branches(self):
        room = self.rooms[0]
        with patch("work_queue.MAX_JOBS_PER_ORIGIN", 2):
            await self.api(f"conversations/{room}/messages",{"operationId":uid(),
                "content":[{"type":"text","text":"Review together"}],"mentions":[self.bot,self.peer]})
            work = await self.claim(self.bot)
            await self.api(f"conversations/{room}/executions/{work['id']}", {
                "operationId":uid(),"action":"complete","epoch":work["epoch"],"executorId":"worker",
                "content":[{"type":"text","text":"Updated"}],"mentions":[self.peer]},bot=self.bot)
            self.assertEqual(len(self.db.work.list_room(room)),2)
            self.assertEqual(len(self.db.page(room,{})),2)


if __name__ == "__main__":
    unittest.main()
