"""Group discussion parity: optional send hints and cancelling a planning hold."""
import unittest

import test_contract as contract
from store import Store, uid


class DiscussionParity(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = contract.ChatContract.asyncSetUp
    request = contract.ChatContract.request
    bot = contract.ChatContract.bot
    room = contract.ChatContract.room

    @staticmethod
    def text(op, text, *, mentions=(), **options):
        return dict(operationId=op, content=[{"type": "text", "text": text}],
                    mentions=list(mentions), **options)

    async def member(self, room):
        """Add the second account as an ordinary member, as another owner would be invited."""
        st = Store(self.path)
        try:
            with st.transaction(True):
                st.db.execute("INSERT INTO members VALUES(?,?,'member')", (room, self.other["actorId"]))
        finally:
            st.db.close()

    async def hold(self, room, bot, status=200, **fields):
        return await self.request("POST", f"/conversations/{room}/messages",
                                  self.text(uid(), "Plan this", mentions=[bot],
                                            deferExecution=True, **fields), status=status)

    async def cancel(self, room, message, *, user=None, failed=False, status=200, **fields):
        return await self.request(
            "POST", f"/conversations/{room}/messages/{message}/cancel-planning",
            {"operationId": uid(), "failed": failed, **fields}, user=user, status=status)

    async def executions(self, room):
        return await self.request("GET", f"/conversations/{room}/executions")

    async def age(self, message):
        st = Store(self.path)
        try:
            with st.transaction(True):
                st.db.execute("UPDATE message_deferrals SET created=? WHERE message=?",
                              ("2020-01-01T00:00:00.000Z", message))
        finally:
            st.db.close()

    async def direct(self, bot):
        return (await self.request("POST", "/conversations", {
            "operationId": uid(), "kind": "direct", "name": "Direct",
            "participants": [bot], "sourceId": bot}))["id"]

    async def test_me_declares_group_discussion_parity(self):
        me = await self.request("GET", "/me")
        self.assertEqual(me["capabilities"]["groupDiscussionParity"], 1)

    async def test_parity_hints_are_accepted_and_validated(self):
        bot = await self.bot()
        room = await self.room("Parity", [bot])
        path = f"/conversations/{room}/messages"
        sent = await self.request("POST", path, self.text(
            uid(), "All companions", mentions=[bot], mentionsAll=True, planningMode="auto"))
        self.assertIs(sent["mentionsAll"], True)
        ordinary = await self.request("POST", path, self.text(
            uid(), "Ordinary", mentions=[bot], mentionsAll=False, planningMode="explicit"))
        self.assertNotIn("mentionsAll", ordinary)
        await self.request("POST", path, self.text(uid(), "x", planningMode="manual"), status=400)
        await self.request("POST", path, self.text(uid(), "x", mentionsAll="yes"), status=400)
        direct = await self.direct(bot)
        await self.request("POST", f"/conversations/{direct}/messages",
                           self.text(uid(), "x", mentionsAll=True), status=400)
        await self.request("POST", f"/conversations/{direct}/messages",
                           self.text(uid(), "x", planningMode="auto"), status=400)

    async def test_cancel_stops_the_hold_and_the_two_minute_fallback(self):
        bot = await self.bot()
        room = await self.room("Cancel", [bot])
        held = await self.hold(room, bot, planningMode="explicit")
        self.assertEqual(await self.executions(room), [])
        await self.cancel(room, held["id"], failed=True)
        # A release after the cancel must not answer the request either.
        await self.request("POST", f"/conversations/{room}/messages/{held['id']}/continue",
                           {"operationId": uid()})
        self.assertEqual(await self.executions(room), [])
        # A card that lost the race must not resurrect the cancelled request.
        await self.request("POST", f"/conversations/{room}/plans", {
            "operationId": uid(), "sourceMessageId": held["id"], "organizerId": bot,
            "request": "Plan this", "steps": [{"botId": bot, "task": "Build"}]}, status=409)
        # Past the fallback window a cancelled hold still stays silent.
        await self.age(held["id"])
        await self.request("GET", f"/conversations/{room}/messages")
        self.assertEqual(await self.executions(room), [])
        # The request itself stays in the timeline, exactly as the user wrote it.
        self.assertIn(held["id"], [m["id"] for m in await self.request(
            "GET", f"/conversations/{room}/messages")])

    async def test_cancel_is_idempotent_and_restricted(self):
        bot = await self.bot()
        room = await self.room("Idem", [bot])
        await self.member(room)
        held = await self.hold(room, bot)
        # Only the author, or a group manager, may cancel it.
        await self.cancel(room, held["id"], user=self.other, status=403)
        await self.cancel(room, held["id"])
        await self.cancel(room, held["id"])
        await self.cancel(room, held["id"], failed=True)
        # A message that was never held answers success, so a retry cannot loop forever.
        normal = await self.request("POST", f"/conversations/{room}/messages",
                                    self.text(uid(), "normal", mentions=[bot]))
        await self.cancel(room, normal["id"])
        # A manager may cancel another member's hold, as with releasing one.
        other_held = await self.request("POST", f"/conversations/{room}/messages",
                                        self.text(uid(), "theirs", mentions=[bot],
                                                  deferExecution=True), user=self.other)
        await self.cancel(room, other_held["id"])
        await self.cancel(room, uid(), status=404)
        await self.cancel(room, held["id"], bogus=1, status=400)
        await self.cancel(room, held["id"], failed="yes", status=400)
        direct = await self.direct(bot)
        direct_message = await self.request("POST", f"/conversations/{direct}/messages",
                                            self.text(uid(), "direct", mentions=[bot]))
        await self.cancel(direct, direct_message["id"], status=400)

    async def test_cancel_withdraws_a_queued_fallback_but_not_plan_work(self):
        bot = await self.bot()
        room = await self.room("Withdraw", [bot])
        held = await self.hold(room, bot)
        await self.age(held["id"])
        # The next request performs the old two-minute fallback and queues an ordinary turn.
        await self.request("GET", f"/conversations/{room}/messages")
        work = await self.executions(room)
        self.assertEqual([(w["source_message_id"], w["status"]) for w in work],
                         [(held["id"], "queued")])
        await self.cancel(room, held["id"])
        work = await self.executions(room)
        self.assertEqual([w["status"] for w in work], ["cancelled"])
        # A request a plan already owns is left to the plan's own stop/execution controls.
        source = await self.hold(room, bot)
        plan = await self.request("POST", f"/conversations/{room}/plans", {
            "operationId": uid(), "sourceMessageId": source["id"], "organizerId": bot,
            "request": "Plan this", "steps": [{"botId": bot, "task": "Build"}]})
        await self.request("POST", f"/conversations/{room}/plans/{plan['id']}", {
            "operationId": uid(), "expectedRevision": plan["revision"], "action": "start"})
        queued = [w for w in await self.executions(room) if w.get("plan_id") == plan["id"]]
        self.assertEqual([w["status"] for w in queued], ["queued"])
        await self.cancel(room, source["id"])
        after = [w for w in await self.executions(room) if w.get("plan_id") == plan["id"]]
        self.assertEqual([w["status"] for w in after], ["queued"])

    async def test_automatic_continue_releases_a_hold_once(self):
        bot = await self.bot()
        room = await self.room("Automatic", [bot])
        held = await self.hold(room, bot, planningMode="auto")
        released = await self.request("POST", f"/conversations/{room}/messages/{held['id']}/continue",
                                      {"operationId": uid(), "automatic": True})
        self.assertEqual(released["id"], held["id"])
        self.assertEqual(len(await self.executions(room)), 1)
        await self.request("POST", f"/conversations/{room}/messages/{held['id']}/continue",
                           {"operationId": uid(), "automatic": True})
        self.assertEqual(len(await self.executions(room)), 1)
        await self.request("POST", f"/conversations/{room}/messages/{held['id']}/continue",
                           {"operationId": uid(), "automatic": "yes"}, status=400)
        # Once released to ordinary chat, a late card for the same request is refused.
        await self.request("POST", f"/conversations/{room}/plans", {
            "operationId": uid(), "sourceMessageId": held["id"], "organizerId": bot,
            "request": "Plan this", "steps": [{"botId": bot, "task": "Build"}]}, status=409)
