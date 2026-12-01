"""Pinned §4.0 pending/queued skip; ownership, revision and lease fences."""
import test_single_speaker as fixture
from store import uid

class OwnedQueueSkip(fixture.SingleSpeaker):
    async def skip(self, plan, position, *, execution=None, token=None, status=200, operation=None):
        body = {"operationId": operation or uid(), "expectedRevision": plan["revision"],
                "action": "skip", "position": position}
        if execution is not None:
            body["executionId"] = execution
        return await self.post(f"conversations/{self.room}/plans/{plan['id']}", body,
                               status=status, token=token)

    async def test_skip_pending_then_queued_without_reordering(self):
        await self.post_message("Queue", self.bots[:4])
        plan, = await self.plans()
        self.assertIs(plan["supportsPendingSkip"], True)
        old = plan
        plan = await self.skip(plan, 1)
        self.assertEqual(plan["steps"][1]["status"], "skipped")
        await self.skip(old, 2, status=409)
        operation = uid()
        before = plan
        plan = await self.skip(plan, 0, execution=plan["activeExecution"]["id"], operation=operation)
        replay = await self.skip(before, 0, execution=before["activeExecution"]["id"], operation=operation)
        self.assertEqual(replay["revision"], plan["revision"])
        self.assertEqual(plan["current_step"], 2)
        self.assertEqual(plan["steps"][0]["status"], "skipped")
        self.assertEqual({x["bot_id"]:x["status"] for x in await self.executions()},
                         {self.bots[0]:"cancelled", self.bots[2]:"queued"})
        self.assertIsNone(await self.claim(self.bots[0]))
        work = await self.claim(self.bots[2])
        await self.complete(work, "Third")
        plan, = await self.plans()
        self.assertEqual(plan["current_step"], 3)
        await self.complete(await self.claim(self.bots[3]), "Fourth")
        plan, = await self.plans()
        self.assertEqual(plan["status"], "done")

    async def test_skip_cannot_cancel_claimed_execution(self):
        await self.post_message("Queue", self.bots[:2])
        plan, = await self.plans()
        work = await self.claim(self.bots[0])
        await self.skip(plan, 0, execution=work["id"], status=409)
        await self.complete(work, "Uninterrupted")
        plan, = await self.plans()
        self.assertEqual(plan["current_step"], 1)

    async def test_skip_pending_does_not_cancel_other_owners_companion(self):
        guest = self.db.create_user("Other owner")
        foreign = self.db.register_bot(guest["actorId"], {"kind":"bot", "name":"Foreign", "externalId":"foreign"})["id"]
        self.db.db.execute("INSERT INTO members VALUES(?,?,'member')", (self.room, guest["actorId"]))
        self.db.db.execute("INSERT INTO members VALUES(?,?,'member')", (self.room, foreign))
        await self.post_message("Mixed owners", [self.bots[0], foreign])
        plan, = await self.plans()
        await self.skip(plan, 1, status=403)
        plan, = await self.plans()
        self.assertEqual(plan["steps"][1]["status"], "pending")
        await self.complete(await self.claim(self.bots[0]), "Owner finished")
        plan, = await self.plans()
        await self.skip(plan, 1, execution=plan["activeExecution"]["id"], status=403)
        self.assertEqual(next(x["status"] for x in await self.executions() if x["bot_id"] == foreign), "queued")

    async def test_skip_last_pending_while_waiting_ends_queue(self):
        await self.post_message("Six", self.bots)
        for i in range(5):
            await self.complete(await self.claim(self.bots[i]), "Answer")
        plan, = await self.plans()
        self.assertEqual(plan["status"], "waiting")
        plan = await self.skip(plan, 5)
        self.assertEqual(plan["status"], "done")
        self.assertEqual(plan["steps"][5]["status"], "skipped")
        self.assertEqual(len(await self.executions()), 5)
