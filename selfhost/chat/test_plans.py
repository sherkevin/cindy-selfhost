"""Group plans: a request divided into steps, one companion turn at a time."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from server import build_app
from store import Store, uid


class Plans(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "plans.sqlite"
        self.db = Store(self.path)
        self.addCleanup(self.db.db.close)
        self.owner = self.db.create_user("Plan owner")
        self.other = self.db.create_user("Other member")
        self.admin = self.db.create_user("Group admin")
        self.bot = self.db.register_bot(self.owner["actorId"],
                                        {"kind": "bot", "name": "Builder", "externalId": "build"})["id"]
        self.peer = self.db.register_bot(self.owner["actorId"],
                                         {"kind": "bot", "name": "Reviewer", "externalId": "review"})["id"]
        self.room = self.db.create_room(self.owner["actorId"], {"kind": "group", "name": "Room",
                                                                "participants": [self.bot, self.peer]})["id"]
        # These tests exercise plan mechanics. The room keeps the quiet reply mode so an
        # unaddressed request is a deliberate fixture, not a broadcast to every member;
        # plans in an "all" room are covered by test_response_modes.
        with self.db.transaction(True):
            self.db.db.execute("INSERT INTO room_settings(room,response_mode) VALUES(?,'mentioned')",
                               (self.room,))
        self.join(self.other, "member")
        self.join(self.admin, "admin")
        self.client = TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def request(self, method, path, data=None, *, bot=None, user=None, status=200):
        headers = {"Authorization": "Bearer " + (user or self.owner)["token"]}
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

    def join(self, user, role="member"):
        other = Store(self.path)
        try:
            with other.transaction(True):
                other.db.execute("INSERT INTO members VALUES(?,?,?)", (self.room, user["actorId"], role))
        finally:
            other.db.close()

    async def message(self, text="Build it", *, user=None):
        return await self.post(f"conversations/{self.room}/messages",
                               {"operationId": uid(), "content": [{"type": "text", "text": text}]},
                               user=user)

    async def make(self, steps=None, *, source=None, user=None, status=200):
        source = source or await self.message()
        steps = steps or [{"botId": self.bot, "task": "Build"},
                          {"botId": self.peer, "task": "Review"}]
        result = await self.post(f"conversations/{self.room}/plans",
                                 {"operationId": uid(), "sourceMessageId": source["id"],
                                  "organizerId": steps[0]["botId"], "request": "Build it",
                                  "steps": steps}, user=user, status=status)
        return source, result

    async def act(self, plan, action, *, revision=None, user=None, status=200, **fields):
        return await self.post(f"conversations/{self.room}/plans/{plan['id']}",
                               {"operationId": uid(), "expectedRevision":
                                plan["revision"] if revision is None else revision,
                                "action": action, **fields}, user=user, status=status)

    async def note(self, plan, text="More", **options):
        return await self.post(f"conversations/{self.room}/plans/{plan['id']}/messages",
                               {"operationId": uid(),
                                "content": [{"type": "text", "text": text}],
                                "mentions": [], "deferExecution": False}, **options)

    async def plans(self, *, ids=None, user=None):
        path = f"conversations/{self.room}/plans"
        if ids:
            path += "?ids=" + ",".join(ids)
        return await self.request("GET", path, user=user)

    async def executions(self):
        return await self.request("GET", f"conversations/{self.room}/executions")

    async def claim(self, bot=None):
        return (await self.post("executions/claim",
                                {"operationId": uid(), "executorId": "worker"}, bot=bot or self.bot))["execution"]

    async def settle(self, work, action, **fields):
        return await self.post(f"conversations/{self.room}/executions/{work['id']}",
                               {"operationId": uid(), "executorId": "worker",
                                "epoch": work["epoch"], "action": action, **fields}, bot=work["bot_id"])

    async def test_create_lists_the_plan_and_tags_the_request_message(self):
        source, plan = await self.make()
        self.assertEqual((plan["status"], plan["revision"], plan["current_step"]), ("proposed", 1, None))
        self.assertEqual(plan["kind"], "work")
        self.assertEqual([(step["position"], step["botId"], step["status"]) for step in plan["steps"]],
                         [(0, self.bot, "pending"), (1, self.peer, "pending")])
        self.assertEqual(plan["source_message_id"], source["id"])
        self.assertEqual(plan["creator_id"], self.owner["actorId"])
        # The request message now carries the card the clients render and link to this plan.
        tagged = self.db.message(self.room, source["id"])
        card = tagged["content"][-1]
        self.assertEqual((card["type"], card["namespace"], card["data"]["planId"]),
                         ("card", "cindy.plan", plan["id"]))
        self.assertIn("1. Builder: Build", card["fallback"])
        self.assertGreater(tagged["revision"], 1)
        # A member reads it; the open plan is the default window and a known id is returned.
        self.assertEqual([row["id"] for row in await self.plans(ids=[plan["id"]], user=self.other)], [plan["id"]])
        self.assertEqual([row["id"] for row in await self.plans(user=self.other)], [plan["id"]])
        # The operation id replays the same plan; a new request on the same message is refused.
        second = await self.message("Replay")
        form = {"operationId": "fixed", "sourceMessageId": second["id"],
                "organizerId": self.bot, "request": "Again",
                "steps": [{"botId": self.bot, "task": "Again"}]}
        replay = await self.post(f"conversations/{self.room}/plans", form)
        again = await self.post(f"conversations/{self.room}/plans", form)
        self.assertEqual(replay["id"], again["id"])
        await self.post(f"conversations/{self.room}/plans", dict(form, operationId=uid()),
                        status=409)

    async def test_a_held_request_is_released_once(self):
        held = await self.post(f"conversations/{self.room}/messages",
                               {"operationId": uid(),
                                "content": [{"type": "text", "text": "Plan this"}],
                                "mentions": [self.bot], "deferExecution": True})
        self.assertEqual(await self.executions(), [])
        # Only the sender, or a group manager, may release it.
        await self.post(f"conversations/{self.room}/messages/{held['id']}/continue",
                        {"operationId": uid()}, user=self.other, status=403)
        released = await self.post(f"conversations/{self.room}/messages/{held['id']}/continue",
                                   {"operationId": uid()})
        self.assertEqual(released["id"], held["id"])
        work = await self.executions()
        self.assertEqual([(row["source_message_id"], row["bot_id"]) for row in work],
                         [(held["id"], self.bot)])
        # A repeated release under a fresh operation id still queues one turn.
        await self.post(f"conversations/{self.room}/messages/{held['id']}/continue",
                        {"operationId": uid()})
        self.assertEqual(len(await self.executions()), 1)
        # An ordinary message was never held.
        normal = await self.message("Normal")
        await self.post(f"conversations/{self.room}/messages/{normal['id']}/continue",
                        {"operationId": uid()}, status=409)

    async def test_an_unanswered_hold_falls_back_after_two_minutes(self):
        held = await self.post(f"conversations/{self.room}/messages",
                               {"operationId": uid(),
                                "content": [{"type": "text", "text": "Plan this"}],
                                "mentions": [self.bot], "deferExecution": True})
        self.assertEqual(await self.executions(), [])
        # The pinned server only delayed the held request; past that window the next request
        # releases it like an ordinary message instead of stranding it forever.
        with self.db.transaction(True):
            self.db.db.execute("UPDATE message_deferrals SET created=? WHERE message=?",
                               ("2020-01-01T00:00:00.000Z", held["id"]))
        await self.request("GET", f"conversations/{self.room}/messages")
        work = await self.executions()
        self.assertEqual([(row["source_message_id"], row["bot_id"]) for row in work],
                         [(held["id"], self.bot)])
        # The fallback happens once and does not wake the group again.
        await self.request("GET", f"conversations/{self.room}/messages")
        self.assertEqual(len(await self.executions()), 1)

    async def test_a_plan_consumes_the_hold_and_one_arrangement_stays_open(self):
        held = await self.post(f"conversations/{self.room}/messages",
                               {"operationId": uid(),
                                "content": [{"type": "text", "text": "Plan this"}],
                                "mentions": [self.bot], "deferExecution": True})
        plan = await self.post(f"conversations/{self.room}/plans",
                               {"operationId": uid(), "sourceMessageId": held["id"],
                                "organizerId": self.bot, "request": "Plan this",
                                "steps": [{"botId": self.bot, "task": "Build"}]})
        # The plan owns the request: releasing afterwards adds no ordinary turn.
        await self.post(f"conversations/{self.room}/messages/{held['id']}/continue",
                        {"operationId": uid()})
        self.assertEqual(await self.executions(), [])
        started = await self.act(plan, "start")
        self.assertEqual((await self.executions())[0]["plan_id"], plan["id"])
        # A running arrangement refuses another card in the same group.
        source = await self.message("Another")
        await self.post(f"conversations/{self.room}/plans",
                        {"operationId": uid(), "sourceMessageId": source["id"],
                         "organizerId": self.bot, "request": "Another",
                         "steps": [{"botId": self.bot, "task": "Other"}]}, status=409)
        await self.act(started, "stop")

    async def test_an_unstarted_card_is_superseded_but_not_by_another_member(self):
        _, first = await self.make()
        source = await self.message("Revised")
        form = {"operationId": uid(), "sourceMessageId": source["id"],
                "organizerId": self.bot, "request": "Revised",
                "steps": [{"botId": self.bot, "task": "Build"}]}
        second = await self.post(f"conversations/{self.room}/plans", form)
        self.assertEqual((await self.plans(ids=[first["id"]]))[0]["status"], "superseded")
        self.assertEqual(second["status"], "proposed")
        # Another plain member cannot replace the owner's proposed card.
        other_source = await self.message("Mine", user=self.other)
        await self.post(f"conversations/{self.room}/plans",
                        {"operationId": uid(), "sourceMessageId": other_source["id"],
                         "organizerId": self.peer, "request": "Mine",
                         "steps": [{"botId": self.peer, "task": "Review"}]},
                        user=self.other, status=409)
        # Nor can anyone replace it once it started.
        started = await self.act(second, "start")
        await self.post(f"conversations/{self.room}/plans",
                        {"operationId": uid(), "sourceMessageId": other_source["id"],
                         "organizerId": self.peer, "request": "Mine",
                         "steps": [{"botId": self.peer, "task": "Review"}]}, status=409)
        await self.act(started, "stop")

    async def test_a_mid_turn_note_keeps_the_same_step_going(self):
        _, plan = await self.make()
        await self.act(plan, "start")
        work = await self.claim()
        note = await self.note(plan, "Also check the edge case")
        current = (await self.plans(ids=[plan["id"]]))[0]
        self.assertEqual(current["status"], "running")
        self.assertIn(note["id"], current["note_message_ids"])
        self.assertEqual(len(await self.executions()), 1)
        # The note is a real timeline message, but it did not queue a second companion turn.
        messages = await self.request("GET", f"conversations/{self.room}/messages")
        self.assertIn(note["id"], [message["id"] for message in messages])
        await self.settle(work, "complete", content=[{"type": "text", "text": "First pass"}])
        after = (await self.plans(ids=[plan["id"]]))[0]
        self.assertEqual((after["status"], after["steps"][0]["status"]), ("running", "running"))
        jobs = await self.executions()
        self.assertEqual([(row["id"], row["status"]) for row in jobs], [(work["id"], "queued")])
        # The first answer stays in the timeline while the same step continues.
        self.assertEqual(self.db.message(self.room, after["steps"][0]["resultMessageId"])["content"][0]["text"],
                         "First pass")
        again = await self.claim()
        self.assertEqual((again["id"], again["epoch"]), (work["id"], work["epoch"] + 1))
        await self.settle(again, "complete", content=[{"type": "text", "text": "Second pass"}])
        waiting = (await self.plans(ids=[plan["id"]]))[0]
        self.assertEqual((waiting["status"], waiting["steps"][0]["status"]), ("waiting", "done"))
        self.assertEqual(self.db.message(self.room, waiting["steps"][0]["resultMessageId"])["content"][0]["text"],
                         "Second pass")

    async def test_a_note_posted_before_the_claim_does_not_restart_the_step(self):
        _, plan = await self.make()
        await self.act(plan, "start")
        note = await self.note(plan, "Context for the turn")
        work = await self.claim()
        await self.settle(work, "complete", content=[{"type": "text", "text": "Answered"}])
        waiting = (await self.plans(ids=[plan["id"]]))[0]
        self.assertEqual((waiting["status"], waiting["steps"][0]["status"]), ("waiting", "done"))
        self.assertIn(note["id"], waiting["note_message_ids"])

    async def test_a_waiting_plan_turns_a_note_into_a_rework(self):
        _, plan = await self.make()
        started = await self.act(plan, "start")
        first = await self.claim()
        await self.settle(first, "complete", content=[{"type": "text", "text": "First answer"}])
        waiting = (await self.plans(ids=[plan["id"]]))[0]
        self.assertEqual(waiting["status"], "waiting")
        note = await self.note(plan, "Please tighten the conclusion")
        running = (await self.plans(ids=[plan["id"]]))[0]
        self.assertEqual((running["status"], running["steps"][0]["status"]), ("running", "running"))
        self.assertIn(note["id"], running["note_message_ids"])
        self.assertGreater(running["revision"], waiting["revision"])
        jobs = await self.executions()
        self.assertEqual([(row["id"], row["status"]) for row in jobs], [(first["id"], "queued")])
        again = await self.claim()
        self.assertEqual(again["id"], first["id"])
        await self.settle(again, "complete", content=[{"type": "text", "text": "Tightened answer"}])
        settled = (await self.plans(ids=[plan["id"]]))[0]
        self.assertEqual((settled["status"], settled["steps"][0]["status"]), ("waiting", "done"))
        awaited = await self.act(settled, "continue")
        self.assertEqual((awaited["status"], awaited["current_step"]), ("running", 1))
        await self.act(awaited, "stop")

    async def test_plan_notes_require_an_open_managed_plan(self):
        _, proposed = await self.make()
        # Notes belong to a step that exists; a proposed card takes ordinary messages instead.
        await self.note(proposed, "Too early", status=409)
        started = await self.act(proposed, "start")
        await self.note(proposed, "Not mine", user=self.other, status=403)
        await self.post(f"conversations/{self.room}/plans/{proposed['id']}/messages",
                        {"operationId": uid(), "content": [{"type": "text", "text": "Held"}],
                         "mentions": [], "deferExecution": True}, status=400)
        await self.act(started, "stop")
        await self.note(proposed, "Too late", status=409)

    async def test_start_runs_steps_in_order_and_closes_after_the_last(self):
        _, plan = await self.make()
        started = await self.act(plan, "start")
        self.assertEqual((started["status"], started["current_step"]), ("running", 0))
        self.assertEqual(started["steps"][0]["status"], "running")
        self.assertEqual(started["activeExecution"]["status"], "queued")
        queued = (await self.executions())[0]
        self.assertEqual((queued["plan_id"], queued["plan_step"], queued["bot_id"]),
                         (plan["id"], 0, self.bot))
        self.assertEqual(queued["source_message_id"], plan["source_message_id"])
        # Only the step's own companion claims it; a stale start is refused and changes nothing.
        self.assertIsNone(await self.claim(bot=self.peer))
        await self.act(started, "start", status=409)
        running = await self.claim()
        self.assertEqual((running["id"], running["plan_step"], running["epoch"]), (queued["id"], 0, 1))
        answer = "Built it"
        await self.settle(running, "complete", content=[{"type": "text", "text": answer}])
        waiting = (await self.plans(ids=[plan["id"]]))[0]
        self.assertEqual((waiting["status"], waiting["current_step"]), ("waiting", 0))
        self.assertEqual(waiting["steps"][0]["status"], "done")
        self.assertNotIn("activeExecution", waiting)
        self.assertEqual(self.db.message(self.room, waiting["steps"][0]["resultMessageId"])["content"][0]["text"], answer)
        # A stale continue is refused; the current revision starts the next step.
        await self.act(waiting, "continue", revision=started["revision"], status=409)
        continued = await self.act(waiting, "continue")
        self.assertEqual((continued["status"], continued["current_step"]), ("running", 1))
        self.assertEqual((await self.executions())[0]["plan_step"], 1)
        second = await self.claim(bot=self.peer)
        await self.settle(second, "complete", content=[{"type": "text", "text": "Reviewed"}])
        done = (await self.plans(ids=[plan["id"]]))[0]
        self.assertEqual((done["status"], done["current_step"]), ("done", 1))
        await self.act(done, "continue", status=409)
        await self.act(done, "stop", status=409)

    async def test_a_failed_step_waits_for_retry_and_reuses_its_run(self):
        _, plan = await self.make(steps=[{"botId": self.bot, "task": "Build"}])
        started = await self.act(plan, "start")
        first = await self.claim()
        await self.settle(first, "fail")
        waiting = (await self.plans(ids=[plan["id"]]))[0]
        self.assertEqual((waiting["status"], waiting["steps"][0]["status"]), ("waiting", "failed"))
        await self.act(waiting, "continue", status=409)
        retried = await self.act(waiting, "retry")
        self.assertEqual((retried["status"], retried["steps"][0]["status"]), ("running", "running"))
        requeued = (await self.executions())[0]
        self.assertEqual((requeued["id"], requeued["status"]), (first["id"], "queued"))
        second = await self.claim()
        self.assertEqual(second["epoch"], 2)
        await self.settle(second, "complete", content=[{"type": "text", "text": "Done"}])
        self.assertEqual((await self.plans(ids=[plan["id"]]))[0]["status"], "done")
        # Retrying a finished step is not a retry.
        await self.act((await self.plans(ids=[plan["id"]]))[0], "retry", status=409)

    async def test_only_the_creator_stops_a_plan_and_its_run_ends(self):
        _, plan = await self.make()
        started = await self.act(plan, "start")
        running = await self.claim()
        for user in (self.other, self.admin):
            await self.act(started, "stop", user=user, status=403)
        stopped = await self.act(started, "stop")
        self.assertEqual(stopped["status"], "stopped")
        self.assertEqual((await self.executions())[0]["status"], "stopping")
        await self.settle(running, "cancel")
        self.assertEqual((await self.executions())[0]["status"], "cancelled")
        self.assertEqual((await self.plans(ids=[plan["id"]]))[0]["status"], "stopped")
        await self.act(stopped, "stop", status=409)
        # A proposed plan has nothing running; stopping it just closes it.
        _, second = await self.make()
        closed = await self.act(second, "stop")
        self.assertEqual(closed["status"], "stopped")
        # Dismissing is the unstarted end, and nothing can start afterwards.
        _, third = await self.make()
        dismissed = await self.act(third, "dismiss")
        self.assertEqual(dismissed["status"], "dismissed")
        await self.act(dismissed, "start", status=409)

    async def test_a_queued_step_is_cancelled_when_its_plan_stops(self):
        _, plan = await self.make(steps=[{"botId": self.bot, "task": "Build"}])
        started = await self.act(plan, "start")
        stopped = await self.act(started, "stop")
        self.assertEqual(stopped["status"], "stopped")
        self.assertEqual((await self.executions())[0]["status"], "cancelled")
        self.assertIsNone(await self.claim())

    async def test_remove_and_reassign_edit_the_card_and_respect_plan_state(self):
        _, plan = await self.make(steps=[{"botId": self.bot, "task": "Build"},
                                         {"botId": self.peer, "task": "Review"},
                                         {"botId": self.bot, "task": "Ship"}])
        removed = await self.act(plan, "remove", position=1)
        self.assertEqual([(step["position"], step["botId"]) for step in removed["steps"]],
                         [(0, self.bot), (1, self.bot)])
        self.assertIn("1. Builder: Build", self.db.message(self.room, plan["source_message_id"])["content"][-1]["fallback"])
        self.assertNotIn("Review", self.db.message(self.room, plan["source_message_id"])["content"][-1]["fallback"])
        reassigned = await self.act(removed, "reassign", position=1, botId=self.peer)
        self.assertEqual((reassigned["steps"][1]["botId"], reassigned["steps"][1]["botName"]),
                         (self.peer, "Reviewer"))
        # Outside proposed, remove is closed; reassign is open only for a pending/failed step.
        started = await self.act(reassigned, "start")
        await self.act(started, "remove", position=0, status=409)
        first = await self.claim()
        await self.settle(first, "complete", content=[{"type": "text", "text": "Built"}])
        waiting = (await self.plans(ids=[plan["id"]]))[0]
        latest = await self.act(waiting, "reassign", position=1, botId=self.bot)
        await self.act(latest, "reassign", position=0, botId=self.peer, status=409)
        await self.act(latest, "reassign", position=1, botId=self.other["actorId"], status=409)
        await self.act(latest, "stop")
        # A one-step plan cannot lose its last step.
        _, single = await self.make(steps=[{"botId": self.bot, "task": "Only"}])
        await self.act(single, "remove", position=0, status=400)

    async def test_removing_the_step_companion_leaves_the_plan_waiting(self):
        _, plan = await self.make(steps=[{"botId": self.bot, "task": "Build"},
                                         {"botId": self.peer, "task": "Review"}])
        started = await self.act(plan, "start")
        work = await self.claim()
        await self.post(f"conversations/{self.room}/members",
                        {"operationId": uid(), "action": "remove", "actorId": self.bot})
        waiting = (await self.plans(ids=[plan["id"]]))[0]
        self.assertEqual((waiting["status"], waiting["steps"][0]["status"]), ("waiting", "failed"))
        self.assertEqual((await self.executions())[0]["status"], "cancelled")
        # The failed step can be given to a companion that is still here, then retried.
        await self.act(waiting, "reassign", position=0, botId=self.peer)
        retried = await self.act((await self.plans(ids=[plan["id"]]))[0], "retry")
        self.assertEqual(retried["status"], "running")
        self.assertEqual((await self.executions())[0]["bot_id"], self.peer)

    async def test_management_and_revision_checks_guard_every_action(self):
        _, plan = await self.make()
        # A plain member may not manage another person's plan; an owner/admin member may.
        await self.act(plan, "start", user=self.other, status=403)
        await self.act(plan, "start", user=self.admin)
        # A request without expectedRevision cannot act on a stored revision.
        await self.post(f"conversations/{self.room}/plans/{plan['id']}",
                        {"operationId": uid(), "action": "stop"}, status=400)
        await self.act(plan, "nonsense", status=400)
        await self.act(plan, "skip", position=0, status=409)
        # A revision mismatch never applies a later action.
        current = (await self.plans(ids=[plan["id"]]))[0]
        await self.act(current, "stop", revision=current["revision"] - 1, status=409)
        self.assertEqual((await self.plans(ids=[plan["id"]]))[0]["status"], "running")

    async def test_a_pre_plan_database_is_rebuilt_and_keeps_its_rows(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "legacy.sqlite"
        old = Store(path)
        try:
            owner = old.create_user("Legacy owner")
            bot = old.register_bot(owner["actorId"],
                                   {"kind": "bot", "name": "Builder", "externalId": "legacy"})["id"]
            room = old.create_room(owner["actorId"], {"kind": "group", "name": "Legacy",
                                                      "participants": [bot]})["id"]
            old.post(room, owner["actorId"], {"operationId": uid(),
                                              "content": [{"type": "text", "text": "Old work"}],
                                              "mentions": [bot]})
            work = old.db.execute("SELECT id,room,bot,source FROM group_work").fetchone()
            self.assertIsNotNone(work)
        finally:
            old.db.close()
        # The released layout had one execution per bot and request message.
        legacy = sqlite3.connect(path)
        try:
            legacy.execute("""CREATE TABLE old_work AS SELECT id,room,bot,source,requested_by,lane,seq,
                depth,status,epoch,executor,expires,created,updated,mask_owner,mask_kind FROM group_work""")
            legacy.execute("CREATE UNIQUE INDEX old_work_key ON old_work(bot,source)")
            legacy.execute("DROP TABLE group_work")
            legacy.execute("ALTER TABLE old_work RENAME TO group_work")
            legacy.commit()
        finally:
            legacy.close()
        rebuilt = Store(path)
        try:
            self.assertEqual(rebuilt.db.execute("SELECT id FROM group_work").fetchone()["id"], work["id"])
            rebuilt.db.execute("""INSERT INTO group_work
                (id,room,bot,source,requested_by,lane,seq,depth,status,created,updated,plan,plan_step)
                VALUES(?,?,?,?,?,'',0,0,'queued',?,?,?,?)""",
                ("second", work["room"], work["bot"], work["source"], owner["actorId"],
                 "2026-12-02T00:00:00Z", "2026-12-02T00:00:00Z", "plan", 1))
            self.assertEqual(rebuilt.db.execute("SELECT COUNT(*) FROM group_work").fetchone()[0], 2)
            self.assertEqual(rebuilt.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        finally:
            rebuilt.db.close()

    async def test_archiving_the_group_closes_open_plans(self):
        _, plan = await self.make()
        await self.act(plan, "start")
        snapshot = await self.request("GET", f"conversations/{self.room}/snapshot")
        revision = snapshot["room"]["revision"]
        await self.request("PATCH", f"conversations/{self.room}",
                           {"operationId": uid(), "expectedRevision": revision, "archived": True})
        self.assertEqual((await self.plans(ids=[plan["id"]]))[0]["status"], "stopped")
        self.assertIn((await self.executions())[0]["status"], ("cancelled", "stopping"))
