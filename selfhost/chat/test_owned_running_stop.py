"""Explicit owned stops settle a single talk turn, not another owner's turn."""
import test_single_speaker as fixture
from store import uid

class OwnedRunningStop(fixture.SingleSpeaker):
    async def mixed(self):
        other = self.db.create_user("Other owner")
        bot = self.db.register_bot(other["actorId"], {"kind":"bot","name":"Other speaker","externalId":"foreign"})["id"]
        self.db.db.execute("INSERT INTO members VALUES(?,?,'member')",(self.room,other["actorId"]))
        self.db.db.execute("INSERT INTO members VALUES(?,?,'member')",(self.room,bot))
        await self.post_message("Mixed owners", [self.bots[0],bot])
        return other,bot

    async def stop(self, work, *, token=None, status=200):
        return await self.post(f"conversations/{self.room}/executions/{work['id']}/control?runEpoch={work['epoch'] + (work['status'] == 'queued')}",
                               {"operationId":uid(),"action":"stop"}, token=token,status=status)

    async def test_running_stop_waits_for_ack_then_continues(self):
        other,bot = await self.mixed()
        work = await self.claim(self.bots[0])
        row, = await self.executions()
        await self.stop(row, token=other["token"],status=403)
        await self.stop(row)
        await self.stop(row)
        plan, = await self.plans()
        self.assertEqual(plan["activeExecution"]["status"],"stopping")
        self.assertEqual(plan["steps"][1]["status"],"pending")
        await self.post(f"conversations/{self.room}/executions/{work['id']}",
                        {"operationId":uid(),"executorId":"worker","epoch":work["epoch"],"action":"complete",
                         "content":[{"type":"text","text":"Late answer"}]},bot=self.bots[0],status=409)
        await self.post(f"conversations/{self.room}/executions/{work['id']}",
                        {"operationId":uid(),"executorId":"worker","epoch":work["epoch"],"action":"cancel"},bot=self.bots[0])
        plan, = await self.plans()
        self.assertEqual([s["status"] for s in plan["steps"]],["skipped","running"])
        self.assertEqual(plan["current_step"],1)
        rows = {r["bot_id"]:r for r in await self.executions()}
        self.assertEqual(rows[bot]["status"],"queued")
        await self.stop(rows[bot],status=403)

    async def test_queued_stop_continues_only_once(self):
        other,bot = await self.mixed()
        row, = await self.executions()
        await self.stop(row)
        await self.stop(row)
        plan, = await self.plans()
        self.assertEqual([s["status"] for s in plan["steps"]],["skipped","running"])
        self.assertEqual(len(await self.executions()),2)

    async def test_expired_stop_advances_after_lease(self):
        other,bot = await self.mixed()
        work = await self.claim(self.bots[0])
        row, = await self.executions()
        await self.stop(row)
        self.db.db.execute("UPDATE group_work SET expires=0 WHERE id=?",(work["id"],))
        await self.executions()
        plan, = await self.plans()
        self.assertEqual([s["status"] for s in plan["steps"]],["skipped","running"])
        self.assertEqual(plan["current_step"],1)
