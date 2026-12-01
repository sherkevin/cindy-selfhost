"""Discussion rounds: circles, quota, and continuing a finished discussion (§4.2)."""
import unittest

import test_contract as contract
from store import Store, uid


class DiscussionRounds(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = contract.ChatContract.asyncSetUp
    request = contract.ChatContract.request
    bot = contract.ChatContract.bot
    room = contract.ChatContract.room

    @staticmethod
    def text(op, text, *, mentions=(), **options):
        return dict(operationId=op, content=[{"type": "text", "text": text}],
                    mentions=list(mentions), **options)

    async def more_bots(self, count):
        bots = []
        for index in range(count):
            bots.append((await self.request("POST", "/actors", {
                "operationId": f"register-extra-{index}", "kind": "bot",
                "externalId": f"example-extra-{index}",
                "name": f"Example extra {index}"}))["id"])
        return bots

    async def executions(self, room):
        return await self.request("GET", f"/conversations/{room}/executions")

    async def queued(self, room):
        return [row for row in await self.executions(room) if row["status"] == "queued"]

    async def claim(self, bot):
        return (await self.request("POST", "/executions/claim",
                                   {"operationId": uid(), "executorId": "worker"},
                                   actor=bot))["execution"]

    async def settle(self, room, bot, text=None):
        work = await self.claim(bot)
        self.assertIsNotNone(work)
        body = {"operationId": uid(), "action": "complete", "executorId": "worker",
                "epoch": work["epoch"]}
        if text is not None:
            body["content"] = [{"type": "text", "text": text}]
        await self.request("POST", f"/conversations/{room}/executions/{work['id']}", body,
                           actor=bot)
        return work

    async def fail(self, room, bot):
        work = await self.claim(bot)
        self.assertIsNotNone(work)
        await self.request("POST", f"/conversations/{room}/executions/{work['id']}", {
            "operationId": uid(), "action": "fail", "executorId": "worker",
            "epoch": work["epoch"]}, actor=bot)
        return work

    async def stop(self, room, work):
        return await self.request(
            "POST", f"/conversations/{room}/executions/{work['id']}/control",
            {"operationId": uid(), "action": "stop"})

    async def mode(self, room, value):
        state = await self.request("GET", f"/conversations/{room}/snapshot")
        return await self.request("PATCH", f"/conversations/{room}", {
            "operationId": uid(), "responseMode": value,
            "expectedRevision": state["room"]["revision"]})

    def age(self, message):
        store = Store(self.path)
        try:
            with store.transaction(True):
                store.db.execute("UPDATE message_deferrals SET created=? WHERE message=?",
                                 ("2020-01-01T00:00:00.000Z", message))
        finally:
            store.db.close()

    async def test_a_broadcast_round_runs_three_circles_with_a_rotating_start(self):
        first = await self.bot()
        second, = await self.more_bots(1)
        room = await self.room("Circles", [first, second])
        sent = await self.request("POST", f"/conversations/{room}/messages",
                                  self.text(uid(), "Talk it over"))
        # A message that names nobody is answered by everyone at once (circle one).
        self.assertEqual({row["bot_id"] for row in await self.queued(room)}, {first, second})
        first_turn = await self.settle(room, first, "First thought")
        second_turn = await self.settle(room, second, "Second thought")
        self.assertEqual(int(first_turn["context_seq"]), int(sent["seq"]))
        self.assertEqual(int(second_turn["context_seq"]), int(sent["seq"]))
        # Circle two starts one place further along and takes turns.
        self.assertEqual([row["bot_id"] for row in await self.queued(room)], [second])
        later = await self.settle(room, second, "Building on that")
        self.assertGreater(int(later["context_seq"]), int(second_turn["context_seq"]))
        self.assertEqual([row["bot_id"] for row in await self.queued(room)], [first])
        await self.settle(room, first)
        # Circle three rotates again; the round ends after it, with six turns in all.
        self.assertEqual([row["bot_id"] for row in await self.queued(room)], [first])
        await self.settle(room, first, "Last word")
        self.assertEqual([row["bot_id"] for row in await self.queued(room)], [second])
        await self.settle(room, second)
        self.assertEqual(await self.queued(room), [])
        rows = await self.executions(room)
        self.assertEqual(len(rows), 6)
        self.assertEqual({row["source_message_id"] for row in rows}, {sent["id"]})
        self.assertTrue(all("plan_id" not in row for row in rows))

    async def test_a_circle_with_no_answer_ends_the_round(self):
        first = await self.bot()
        second, = await self.more_bots(1)
        room = await self.room("Silence", [first, second])
        await self.request("POST", f"/conversations/{room}/messages",
                           self.text(uid(), "Anyone?"))
        await self.settle(room, first, "Something")
        await self.settle(room, second, "Something else")
        # Circle two says nothing at all: the round ends instead of asking a third circle.
        await self.settle(room, second)
        await self.settle(room, first)
        self.assertEqual(await self.queued(room), [])
        self.assertEqual(len(await self.executions(room)), 4)

    async def test_one_companion_answers_in_a_single_circle(self):
        first = await self.bot()
        room = await self.room("Alone", [first])
        await self.request("POST", f"/conversations/{room}/messages",
                           self.text(uid(), "Just you"))
        await self.settle(room, first, "Answer")
        self.assertEqual(await self.queued(room), [])
        self.assertEqual(len(await self.executions(room)), 1)

    async def test_a_named_order_is_followed_and_never_answered_together(self):
        first = await self.bot()
        second, = await self.more_bots(1)
        room = await self.room("Named", [first, second])
        await self.request("POST", f"/conversations/{room}/messages",
                           self.text(uid(), "You two, in this order", mentions=[second, first]))
        self.assertEqual([row["bot_id"] for row in await self.queued(room)], [second])
        await self.settle(room, second, "I go first")
        self.assertEqual([row["bot_id"] for row in await self.queued(room)], [first])
        await self.settle(room, first, "Then me")
        # The next circle starts one place further along the named order.
        self.assertEqual([row["bot_id"] for row in await self.queued(room)], [first])

    async def test_the_round_stops_at_ten_messages(self):
        first = await self.bot()
        rest = await self.more_bots(3)
        room = await self.room("Quota", [first, *rest])
        await self.request("POST", f"/conversations/{room}/messages",
                           self.text(uid(), "Everybody think"))
        # Four companions answer circle one, four answer circle two, and only the first two of
        # circle three fit in the ten-message quota.
        posted = 0
        while await self.queued(room) and posted < 12:
            row = (await self.queued(room))[0]
            await self.settle(room, row["bot_id"], "answer")
            posted += 1
            self.assertLessEqual(posted, 10)
        self.assertEqual(posted, 10)
        self.assertEqual(await self.queued(room), [])
        self.assertEqual(len(await self.executions(room)), 10)

    async def test_the_quota_drops_a_late_reply_when_more_than_ten_wait(self):
        bots = await self.more_bots(11)
        room = await self.room("Crowd", bots[:6])
        for bot in bots[6:]:
            await self.request("POST", f"/conversations/{room}/members",
                               {"operationId": uid(), "action": "invite", "actorId": bot})
        await self.request("POST", f"/conversations/{room}/messages",
                           self.text(uid(), "Everyone think"))
        self.assertEqual(len(await self.queued(room)), 11)
        for _ in range(10):
            rows = await self.queued(room)
            await self.settle(room, rows[0]["bot_id"], "answer")
        # The eleventh reply arrives after the quota is used up: it is dropped, and the round
        # still ends instead of waiting for more.
        rows = await self.queued(room)
        self.assertEqual(len(rows), 1)
        await self.settle(room, rows[0]["bot_id"], "late")
        self.assertEqual(await self.queued(room), [])
        state = await self.request("GET", f"/conversations/{room}/snapshot")
        self.assertEqual(sum(1 for row in state["messages"]
                             if row["authorId"] != self.owner["actorId"]), 10)

    async def test_a_named_companion_inside_a_round_gets_no_second_turn(self):
        first = await self.bot()
        second, = await self.more_bots(1)
        room = await self.room("Mention", [first, second])
        await self.request("POST", f"/conversations/{room}/messages",
                           self.text(uid(), "Discuss"))
        work = await self.claim(first)
        await self.request("POST", f"/conversations/{room}/executions/{work['id']}", {
            "operationId": uid(), "action": "complete", "executorId": "worker",
            "epoch": work["epoch"], "content": [{"type": "text", "text": "Over to you"}],
            "mentions": [second]}, actor=first)
        # The named companion already has its own turn this circle: one queued turn, not two.
        self.assertEqual([row["bot_id"] for row in await self.queued(room)], [second])

    async def test_continue_reuses_the_previous_responders_and_takes_turns(self):
        first = await self.bot()
        second, = await self.more_bots(1)
        room = await self.room("Again", [first, second])
        sent = await self.request("POST", f"/conversations/{room}/messages",
                                  self.text(uid(), "Discuss"))
        await self.settle(room, first, "One")
        await self.settle(room, second)
        await self.settle(room, second)
        await self.settle(room, first)
        self.assertEqual(await self.queued(room), [])
        # 「继续讨论」: the same companions, in the same order, taking turns with a fresh quota.
        await self.request("POST", f"/conversations/{room}/messages/{sent['id']}/continue",
                           {"operationId": uid()})
        self.assertEqual([row["bot_id"] for row in await self.queued(room)], [first])
        # A second request while that round runs does not stack another one.
        await self.request("POST", f"/conversations/{room}/messages/{sent['id']}/continue",
                           {"operationId": uid()})
        self.assertEqual(len(await self.queued(room)), 1)
        await self.settle(room, first, "Continuing")
        self.assertEqual([row["bot_id"] for row in await self.queued(room)], [second])
        self.assertEqual({row["source_message_id"] for row in await self.executions(room)},
                         {sent["id"]})

    async def test_a_new_message_supersedes_the_running_round(self):
        first = await self.bot()
        second, = await self.more_bots(1)
        room = await self.room("Supersede", [first, second])
        opening = await self.request("POST", f"/conversations/{room}/messages",
                                     self.text(uid(), "First question"))
        await self.request("POST", f"/conversations/{room}/messages",
                           self.text(uid(), "Actually, this"))
        rows = await self.executions(room)
        old = [row for row in rows if row["source_message_id"] == opening["id"]]
        self.assertEqual(len(old), 2)
        # The old round's queued turns are withdrawn, not left to answer an older question.
        self.assertTrue(all(row["status"] == "cancelled" for row in old))
        newest = [row for row in rows if row["source_message_id"] != opening["id"]]
        self.assertEqual({row["bot_id"] for row in newest}, {first, second})
        self.assertTrue(all(row["status"] == "queued" for row in newest))

    async def test_stopping_one_queued_turn_withdraws_the_other_speakers(self):
        first = await self.bot()
        rest = await self.more_bots(2)
        room = await self.room("Stop everyone", [first, *rest])
        await self.request("POST", f"/conversations/{room}/messages",
                           self.text(uid(), "Everyone think"))
        self.assertEqual(len(await self.queued(room)), 3)
        await self.stop(room, (await self.queued(room))[0])
        # Ending the round withdraws every sibling turn, not just the one that was stopped.
        self.assertEqual(await self.queued(room), [])
        self.assertEqual({row["status"] for row in await self.executions(room)}, {"cancelled"})

    async def test_an_everyone_broadcast_answers_in_parallel(self):
        first = await self.bot()
        second, = await self.more_bots(1)
        room = await self.room("Everyone", [first, second])
        sent = await self.request("POST", f"/conversations/{room}/messages",
                                  self.text(uid(), "Everyone, think",
                                            mentions=[first, second], mentionsAll=True))
        # The pinned desktop expands @所有伙伴 into a mentions list; the first circle still
        # thinks in parallel, so both read only the opening message.
        self.assertEqual({row["bot_id"] for row in await self.queued(room)}, {first, second})
        one = await self.claim(first)
        two = await self.claim(second)
        self.assertEqual(int(one["context_seq"]), int(sent["seq"]))
        self.assertEqual(int(two["context_seq"]), int(sent["seq"]))

    async def test_a_new_message_stops_the_turn_that_is_already_running(self):
        first = await self.bot()
        second, = await self.more_bots(1)
        room = await self.room("Interrupt", [first, second])
        opening = await self.request("POST", f"/conversations/{room}/messages",
                                     self.text(uid(), "First question"))
        work = await self.claim(first)
        await self.request("POST", f"/conversations/{room}/messages",
                           self.text(uid(), "Never mind, answer this"))
        old = next(row for row in await self.executions(room)
                   if row["source_message_id"] == opening["id"] and row["bot_id"] == first)
        self.assertEqual(old["status"], "stopping")
        # A reply to the superseded question is refused rather than posted late.
        await self.request("POST", f"/conversations/{room}/executions/{work['id']}", {
            "operationId": uid(), "action": "complete", "executorId": "worker",
            "epoch": work["epoch"], "content": [{"type": "text", "text": "old answer"}]},
            actor=first, status=409)
        newest = [row for row in await self.executions(room)
                  if row["source_message_id"] != opening["id"]]
        self.assertEqual({row["bot_id"] for row in newest}, {first, second})
        self.assertTrue(all(row["status"] == "queued" for row in newest))

    async def test_stopping_a_queued_turn_ends_the_round_instead_of_handing_it_on(self):
        first = await self.bot()
        second, = await self.more_bots(1)
        room = await self.room("Stopped", [first, second])
        await self.request("POST", f"/conversations/{room}/messages",
                           self.text(uid(), "You two, in this order", mentions=[second, first]))
        row = (await self.queued(room))[0]
        self.assertEqual(row["bot_id"], second)
        # Stopping the turn that holds the floor ends the discussion: the next companion is
        # not handed its turn in the stopped one's place.
        await self.stop(room, row)
        self.assertEqual(await self.queued(room), [])

    async def test_a_stopped_running_turn_settles_its_round(self):
        first = await self.bot()
        second, = await self.more_bots(1)
        room = await self.room("Stopping", [first, second])
        await self.request("POST", f"/conversations/{room}/messages",
                           self.text(uid(), "You two, in this order", mentions=[second, first]))
        work = await self.claim(second)
        await self.stop(room, work)
        # The runner honours the stop and ends its turn; the round ends with it.
        await self.request("POST", f"/conversations/{room}/executions/{work['id']}", {
            "operationId": uid(), "action": "cancel", "executorId": "worker",
            "epoch": work["epoch"]}, actor=second)
        self.assertEqual(await self.queued(room), [])

    async def test_a_failing_companion_is_left_out_of_the_later_circles(self):
        first = await self.bot()
        second, = await self.more_bots(1)
        room = await self.room("Broken", [first, second])
        await self.request("POST", f"/conversations/{room}/messages",
                           self.text(uid(), "Talk it over"))
        await self.settle(room, first, "One")
        await self.fail(room, second)
        # Circle two would start with the failing companion; it is skipped, not retried.
        self.assertEqual([row["bot_id"] for row in await self.queued(room)], [first])
        await self.settle(room, first, "Two")
        self.assertEqual([row["bot_id"] for row in await self.queued(room)], [first])
        await self.settle(room, first, "Three")
        self.assertEqual(await self.queued(room), [])
        rows = await self.executions(room)
        self.assertEqual(sum(1 for row in rows if row["status"] == "failed"), 1)
        self.assertEqual(sum(1 for row in rows if row["bot_id"] == second), 1)

    async def test_continue_after_a_released_request_starts_another_round(self):
        first = await self.bot()
        second, = await self.more_bots(1)
        room = await self.room("Resumed", [first, second])
        held = await self.request("POST", f"/conversations/{room}/messages",
                                  self.text(uid(), "Arrange this", deferExecution=True))
        self.assertEqual(await self.queued(room), [])
        await self.request("POST", f"/conversations/{room}/messages/{held['id']}/continue",
                           {"operationId": uid()})
        # The release opened a round; finish it, then continue it once more.
        for _ in range(6):
            rows = await self.queued(room)
            if not rows:
                break
            await self.settle(room, rows[0]["bot_id"], "hear hear")
        self.assertEqual(await self.queued(room), [])
        await self.request("POST", f"/conversations/{room}/messages/{held['id']}/continue",
                           {"operationId": uid()})
        self.assertEqual([row["bot_id"] for row in await self.queued(room)], [first])

    async def test_only_a_person_starts_another_round(self):
        first = await self.bot()
        second, = await self.more_bots(1)
        room = await self.room("Person", [first, second])
        sent = await self.request("POST", f"/conversations/{room}/messages",
                                  self.text(uid(), "Discuss"))
        for _ in range(6):
            rows = await self.queued(room)
            if not rows:
                break
            await self.settle(room, rows[0]["bot_id"], "fine")
        self.assertEqual(await self.queued(room), [])
        # A delayed automatic release is not a person asking again.
        await self.request("POST", f"/conversations/{room}/messages/{sent['id']}/continue",
                           {"operationId": uid(), "automatic": True})
        self.assertEqual(await self.queued(room), [])
        # §4.2: companions cannot continue the discussion by themselves.
        await self.request("POST", f"/conversations/{room}/messages/{sent['id']}/continue",
                           {"operationId": uid()}, actor=first, status=403)
        self.assertEqual(await self.queued(room), [])
        # And a companion's own message is not a discussion source.
        state = await self.request("GET", f"/conversations/{room}/snapshot")
        reply = next(m for m in state["messages"] if m["authorId"] == first)
        await self.request("POST", f"/conversations/{room}/messages/{reply['id']}/continue",
                           {"operationId": uid()}, status=400)
        self.assertEqual(await self.queued(room), [])

    async def test_continue_is_refused_when_nobody_answers_or_to_an_outsider(self):
        first = await self.bot()
        room = await self.room("Quiet", [first])
        await self.mode(room, "mentioned")
        sent = await self.request("POST", f"/conversations/{room}/messages",
                                  self.text(uid(), "Nobody needs to answer"))
        await self.request("POST", f"/conversations/{room}/messages/{sent['id']}/continue",
                           {"operationId": uid()}, status=409)
        # Another account is not a member of this group and cannot continue its discussion.
        await self.request("POST", f"/conversations/{room}/messages/{sent['id']}/continue",
                           {"operationId": uid()}, user=self.other, status=403)


    async def test_a_late_release_does_not_answer_a_superseded_request(self):
        first = await self.bot()
        second, = await self.more_bots(1)
        room = await self.room("Late release", [first, second])
        held = await self.request("POST", f"/conversations/{room}/messages",
                                  self.text(uid(), "Arrange this", deferExecution=True))
        newer = await self.request("POST", f"/conversations/{room}/messages",
                                   self.text(uid(), "Actually, answer this"))
        # The newer message superseded the older arrangement, so its late fallback answers
        # nothing even after the two-minute window has passed.
        self.age(held["id"])
        await self.request("GET", f"/conversations/{room}/messages")
        rows = await self.executions(room)
        self.assertEqual({row["source_message_id"] for row in rows}, {newer["id"]})
        self.assertTrue(all(row["status"] == "queued" for row in rows))

    async def test_cancelling_a_released_request_stops_its_running_turn(self):
        first = await self.bot()
        second, = await self.more_bots(1)
        room = await self.room("Arrangement", [first, second])
        held = await self.request("POST", f"/conversations/{room}/messages",
                                  self.text(uid(), "Arrange this", deferExecution=True))
        self.age(held["id"])
        await self.request("GET", f"/conversations/{room}/messages")
        work = await self.claim(first)
        self.assertIsNotNone(work)
        await self.request("POST", f"/conversations/{room}/messages/{held['id']}/cancel-planning",
                           {"operationId": uid()})
        rows = await self.executions(room)
        self.assertEqual(next(row for row in rows if row["bot_id"] == first)["status"], "stopping")
        self.assertEqual(next(row for row in rows if row["bot_id"] == second)["status"], "cancelled")
        await self.request("POST", f"/conversations/{room}/executions/{work['id']}", {
            "operationId": uid(), "action": "complete", "executorId": "worker",
            "epoch": work["epoch"], "content": [{"type": "text", "text": "late"}]},
            actor=first, status=409)

    async def test_continue_does_not_stack_beside_a_newer_discussion(self):
        first = await self.bot()
        room = await self.room("One at a time", [first])
        earlier = await self.request("POST", f"/conversations/{room}/messages",
                                     self.text(uid(), "First question"))
        await self.settle(room, first, "First answer")
        newer = await self.request("POST", f"/conversations/{room}/messages",
                                   self.text(uid(), "Second question"))
        await self.request("POST", f"/conversations/{room}/messages/{earlier['id']}/continue",
                           {"operationId": uid()})
        queued = await self.queued(room)
        self.assertEqual([row["source_message_id"] for row in queued], [newer["id"]])


if __name__ == "__main__":
    unittest.main()
