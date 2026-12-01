"""Stopping one run: who may stop it, which run is named, and what its runner is told."""
import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from server import build_app
from store import Store, uid


class StopControl(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)/"stop.sqlite"
        self.db = Store(self.path)
        self.addCleanup(self.db.db.close)
        self.owner = self.db.create_user("Stop owner")
        self.other = self.db.create_user("Other member")
        self.bot = self.db.register_bot(self.owner["actorId"], {"kind":"bot","name":"Lead","externalId":"lead"})["id"]
        self.peer = self.db.register_bot(self.owner["actorId"], {"kind":"bot","name":"Reviewer","externalId":"review"})["id"]
        self.room = self.db.create_room(self.owner["actorId"], {"kind":"group","name":"Room",
            "participants":[self.bot]})["id"]
        self.client = TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def post(self, path, data, *, bot=None, user=None, status=200):
        headers = {"Authorization":"Bearer "+(user or self.owner)["token"]}
        if bot:
            headers["X-Chat-Actor"] = bot
        async with self.client.post("/v1/"+path,headers=headers,json=data) as response:
            result = await response.json()
            self.assertEqual(response.status,status,result)
            return result

    async def executions(self):
        async with self.client.get(f"/v1/conversations/{self.room}/executions",
                                   headers={"Authorization":"Bearer "+self.owner["token"]}) as response:
            self.assertEqual(response.status, 200)
            return await response.json()

    async def mention(self, room=None, who=None, text="Check this", user=None):
        return await self.post(f"conversations/{room or self.room}/messages", {
            "operationId":uid(),"content":[{"type":"text","text":text}],"mentions":[who or self.bot]}, user=user)

    async def claim(self, bot=None, **fields):
        return (await self.post("executions/claim",
            {"operationId":uid(),"executorId":"worker",**fields},bot=bot or self.bot))["execution"]

    async def stop(self, work, *, room=None, user=None, epoch=None, action="stop", status=200, operation=None):
        path = f"conversations/{room or self.room}/executions/{work}/control"
        if epoch is not None:
            path += f"?runEpoch={epoch}"
        return await self.post(path,{"operationId":operation or uid(),"action":action},user=user,status=status)

    def status_of(self, work):
        return self.db.db.execute("SELECT status FROM group_work WHERE id=?", (work,)).fetchone()[0]

    def join(self, user, role="member"):
        other = Store(self.path)
        try:
            with other.transaction(True):
                other.db.execute("INSERT INTO members VALUES(?,?,?)",(self.room,user["actorId"],role))
        finally:
            other.db.close()

    async def test_a_queued_turn_is_cancelled_and_the_next_one_still_runs(self):
        early = await self.mention()
        queued = (await self.executions())[0]
        self.assertEqual((queued["source_message_id"],queued["status"],queued["epoch"]), (early["id"], "queued", 0))
        # The client names the run it would have started: a queued row's next run is epoch + 1.
        stopped = await self.stop(queued["id"], epoch=queued["epoch"]+1)
        self.assertEqual(stopped["execution"]["status"], "cancelled")
        self.assertEqual(self.status_of(queued["id"]), "cancelled")
        self.assertEqual([row["status"] for row in await self.executions()], ["cancelled"])
        # Stopping an already settled turn changes nothing and says so.
        self.assertEqual((await self.stop(queued["id"], epoch=1))["execution"]["status"], "cancelled")
        later = await self.mention(text="Next one")
        self.assertEqual((await self.claim())["source_message_id"], later["id"])

    async def test_a_running_turn_is_marked_stopping_and_its_answer_is_refused(self):
        await self.mention()
        running = await self.claim()
        self.assertEqual((running["status"],running["epoch"]), ("running", 1))
        expires = self.db.db.execute("SELECT expires FROM group_work WHERE id=?", (running["id"],)).fetchone()[0]
        stopped = await self.stop(running["id"], epoch=running["epoch"])
        self.assertEqual(stopped["execution"]["status"], "stopping")
        self.assertEqual(self.status_of(running["id"]), "stopping")
        # A heartbeat learns the stop and does not buy the turn more time.
        endpoint = f"conversations/{self.room}/executions/{running['id']}"
        self.assertEqual(await self.post(endpoint,{"operationId":uid(),"action":"heartbeat",
            "executorId":"worker","epoch":running["epoch"]},bot=self.bot), {"stopping": True})
        self.assertEqual(self.db.db.execute("SELECT expires FROM group_work WHERE id=?",
                         (running["id"],)).fetchone()[0], expires)
        # A finished answer after the stop is refused, so nothing half-done reaches the group.
        before = len(self.db.page(self.room,{}))
        await self.post(endpoint,{"operationId":uid(),"action":"complete","executorId":"worker",
            "epoch":running["epoch"],"content":[{"type":"text","text":"late answer"}]},bot=self.bot,status=409)
        self.assertEqual(len(self.db.page(self.room,{})), before)
        # The runner ends the turn; the lane is free for the next request.
        await self.post(endpoint,{"operationId":uid(),"action":"cancel","executorId":"worker",
            "epoch":running["epoch"]},bot=self.bot)
        self.assertEqual(self.status_of(running["id"]), "cancelled")
        later = await self.mention(text="After the stop")
        self.assertEqual((await self.claim())["source_message_id"], later["id"])

    async def test_a_stop_aimed_at_an_older_run_is_refused(self):
        await self.mention()
        running = await self.claim()
        await self.stop(running["id"], epoch=0, status=409)
        await self.stop(running["id"], epoch=2, status=409)
        self.assertEqual(self.status_of(running["id"]), "running")
        # A new runner takes the expired lease; the old run number no longer stops anything.
        self.db.db.execute("UPDATE group_work SET expires=0 WHERE id=?", (running["id"],))
        replacement = await self.claim(executorId="replacement")
        self.assertEqual((replacement["id"],replacement["epoch"]), (running["id"], 2))
        await self.stop(running["id"], epoch=1, status=409)
        self.assertEqual(self.status_of(running["id"]), "running")
        self.assertEqual((await self.stop(running["id"], epoch=2))["execution"]["status"], "stopping")

    async def test_only_the_companion_owner_may_stop_and_roles_grant_nothing(self):
        self.join(self.other, "admin")
        # Someone else's request does not put the companion under their control.
        await self.mention(user=self.other)
        running = await self.claim()
        self.assertEqual(running["requester_id"], self.other["actorId"])
        await self.stop(running["id"], user=self.other, epoch=1, status=403)
        self.assertEqual(self.status_of(running["id"]), "running")
        # A companion's own actor is not a person who may cancel work either.
        await self.post(f"conversations/{self.room}/executions/{running['id']}/control?runEpoch=1",
            {"operationId":uid(),"action":"stop"}, bot=self.bot, status=403)
        await self.stop(running["id"], epoch=1)
        self.assertEqual(self.status_of(running["id"]), "stopping")

    async def test_an_abandoned_stop_settles_when_the_lease_ends(self):
        await self.mention()
        running = await self.claim()
        await self.stop(running["id"], epoch=1)
        self.db.db.execute("UPDATE group_work SET expires=0 WHERE id=?", (running["id"],))
        self.assertEqual([row["status"] for row in await self.executions()], ["cancelled"])
        endpoint = f"conversations/{self.room}/executions/{running['id']}"
        await self.post(endpoint,{"operationId":uid(),"action":"heartbeat","executorId":"worker",
            "epoch":1},bot=self.bot,status=409)
        await self.post(endpoint,{"operationId":uid(),"action":"complete","executorId":"worker",
            "epoch":1,"content":[{"type":"text","text":"late"}]},bot=self.bot,status=409)
        self.assertEqual(len(self.db.page(self.room,{})), 1)

    async def test_stopping_is_idempotent_and_checked(self):
        await self.mention()
        running = await self.claim()
        path = f"conversations/{self.room}/executions/{running['id']}/control?runEpoch=1"
        first = await self.post(path,{"operationId":"stop-1","action":"stop"})
        self.assertEqual(first["execution"]["status"], "stopping")
        self.assertEqual((await self.post(path,{"operationId":"stop-1","action":"stop"}))["execution"]["status"],
                         "stopping")
        await self.post(path,{"operationId":"stop-1","action":"cancel"},status=409)
        await self.stop("00000000-0000-4000-8000-000000000000", status=404)
        await self.stop(running["id"], epoch=1, action="cancel", status=400)

    async def test_a_direct_room_stop_uses_the_same_rule(self):
        direct = (await self.post("conversations",{"kind":"direct","operationId":uid(),"name":"Lead",
            "participants":[self.bot],"sourceId":self.bot}))["id"]
        await self.mention(room=direct)
        running = await self.claim(directRoomVersion=1)
        self.assertEqual(running["conversation_id"], direct)
        self.assertEqual((await self.stop(running["id"], room=direct, epoch=1))["execution"]["status"], "stopping")
