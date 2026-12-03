"""Targeted convergence for the partially verified runtime/partner permissions.

S03: real queue control, pause/resume, plan interjection, stop and reopen,
persisted state, old run epoch, finished vs unfinished, and scoped/acked
interjections. The desktop/mobile buttons remain an original-client boundary.

B01: partner name, avatar, group role, retire and restore with the same actor,
membership, profile and history; two accounts cannot manage each other's partner.

B03: project grant allow/deny/expire/revoke-retry and group-visible reviews with
two human accounts plus service grants.

C10: owner/member/chat-only partner access switch and retry, personal delegate
versus the partner's own reply, message and plan-card attribution.
"""

import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

import test_contract as chat
import test_supervisor as control
from server import build_app
from store import Store, uid


class RuntimeControlConvergence(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = chat.ChatContract.asyncSetUp
    request = chat.ChatContract.request
    text = staticmethod(chat.ChatContract.text)
    room = chat.ChatContract.room

    async def async_worker(self):
        self.worker = (await self.request("POST", "/actors", {
            "operationId": uid(), "kind": "bot", "externalId": uid(), "name": "Runtime engineer"}))["id"]
        self.room = await self.room("runtime", [self.worker])

    async def mention(self, text="run"):
        return await self.request("POST", f"/conversations/{self.room}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": text}],
            "mentions": [self.worker]})

    async def executions(self):
        return (await self.request("GET", f"/conversations/{self.room}/executions"))

    async def claim(self, actor=None):
        return (await self.request("POST", "/executions/claim", {
            "operationId": uid(), "executorId": "runtime-worker"}, actor=actor or self.worker))["execution"]

    async def finish(self, work, text="done", status=200):
        return await self.request(
            "POST", f"/conversations/{self.room}/executions/{work['id']}",
            {"operationId": uid(), "action": "complete", "executorId": "runtime-worker",
             "epoch": work["epoch"], "content": [{"type": "text", "text": text}]},
            actor=self.worker, status=status)

    async def stop(self, work, epoch, status=200, action="stop"):
        return await self.request(
            "POST", f"/conversations/{self.room}/executions/{work['id']}/control?runEpoch={epoch}",
            {"operationId": uid(), "action": action}, status=status)

    async def make_plan(self):
        held = await self.request("POST", f"/conversations/{self.room}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "Please build it"}],
            "mentions": [], "deferExecution": True})
        plan = await self.request("POST", f"/conversations/{self.room}/plans", {
            "operationId": uid(), "sourceMessageId": held["id"],
            "organizerId": self.worker, "request": "Build the runtime feature",
            "steps": [{"botId": self.worker, "task": "Build and report"},
                      {"botId": self.worker, "task": "Review and report"}]})
        return plan

    async def plan_act(self, plan, action, revision=None, status=200, **extra):
        return await self.request(
            "POST", f"/conversations/{self.room}/plans/{plan['id']}",
            {"operationId": uid(), "expectedRevision": revision or plan["revision"],
             "action": action, **extra}, status=status)

    async def plan_note(self, plan, text):
        return await self.request(
            "POST", f"/conversations/{self.room}/plans/{plan['id']}/messages",
            {"operationId": uid(), "content": [{"type": "text", "text": text}],
             "mentions": [], "deferExecution": False})

    async def plan_read(self, plan):
        return (await self.request("GET", f"/conversations/{self.room}/plans?ids={plan['id']}"))[0]

    async def test_pause_commit_guard_and_scoped_acknowledged_interjections(self):
        await self.async_worker()
        second = (await self.request("POST", "/actors", {
            "operationId": uid(), "kind": "bot", "externalId": uid(), "name": "Other engineer"}))["id"]
        await self.request("POST", f"/conversations/{self.room}/members", {
            "operationId": uid(), "action": "invite", "actorId": second})
        held = await self.request("POST", f"/conversations/{self.room}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "Plan this turn"}],
            "mentions": [], "deferExecution": True})
        plan = await self.request("POST", f"/conversations/{self.room}/plans", {
            "operationId": uid(), "sourceMessageId": held["id"], "organizerId": self.worker,
            "request": "Plan", "steps": [{"botId": self.worker, "task": "Build"}]})
        await self.request("POST", f"/conversations/{self.room}/plans/{plan['id']}", {
            "operationId": uid(), "expectedRevision": plan["revision"], "action": "start"})
        work = await self.claim()
        await self.stop(work, work["epoch"], action="pause")
        paused_view = next(row for row in await self.executions() if row["id"] == work["id"])
        self.assertEqual((paused_view["status"], paused_view["paused"]), ("running", True))
        guarded = await self.finish(work, "must not publish", status=409)
        self.assertEqual(guarded["error"]["code"], "EXECUTION_PAUSED")
        # A message naming another companion is a different task and never becomes this
        # plan step's interjection.
        await self.request("POST", f"/conversations/{self.room}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "for the other task"}],
            "mentions": [second]})
        body = {"operationId": uid(), "action": "heartbeat", "executorId": "runtime-worker",
                "epoch": work["epoch"], "capabilities": ["pause", "interject"]}
        first = await self.request(
            "POST", f"/conversations/{self.room}/executions/{work['id']}", body, actor=self.worker)
        self.assertNotIn("interjections", first)
        # Only the plan's own quiet note is delivered; it stays deliverable until the
        # runner acknowledges it, and another account cannot add a note to this plan.
        note = await self.request("POST", f"/conversations/{self.room}/plans/{plan['id']}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "for this step"}],
            "mentions": [], "deferExecution": False})
        await self.request("POST", f"/conversations/{self.room}/plans/{plan['id']}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "not mine"}],
            "mentions": [], "deferExecution": False}, user=self.other, status=403)
        delivered = await self.request(
            "POST", f"/conversations/{self.room}/executions/{work['id']}", body, actor=self.worker)
        self.assertEqual([item["id"] for item in delivered["interjections"]], [note["id"]])
        again = await self.request(
            "POST", f"/conversations/{self.room}/executions/{work['id']}", body, actor=self.worker)
        self.assertEqual([item["id"] for item in again["interjections"]], [note["id"]])
        acked = dict(body, acknowledged=[note["id"]])
        await self.request(
            "POST", f"/conversations/{self.room}/executions/{work['id']}", acked, actor=self.worker)
        self.assertNotIn("interjections", await self.request(
            "POST", f"/conversations/{self.room}/executions/{work['id']}", body, actor=self.worker))
        # A batch is bounded; nothing is marked handled until each batch is acknowledged.
        notes = []
        for index in range(6):
            notes.append(await self.request(
                "POST", f"/conversations/{self.room}/plans/{plan['id']}/messages", {
                    "operationId": uid(), "content": [{"type": "text", "text": f"batch {index}"}],
                    "mentions": [], "deferExecution": False}))
        batch = await self.request(
            "POST", f"/conversations/{self.room}/executions/{work['id']}", body, actor=self.worker)
        self.assertEqual(len(batch["interjections"]), 5)
        same = await self.request(
            "POST", f"/conversations/{self.room}/executions/{work['id']}", body, actor=self.worker)
        self.assertEqual([item["id"] for item in same["interjections"]],
                         [item["id"] for item in batch["interjections"]])
        await self.request(
            "POST", f"/conversations/{self.room}/executions/{work['id']}",
            dict(body, acknowledged=[item["id"] for item in batch["interjections"]]), actor=self.worker)
        remaining = await self.request(
            "POST", f"/conversations/{self.room}/executions/{work['id']}", body, actor=self.worker)
        self.assertEqual([item["id"] for item in remaining["interjections"]], [notes[-1]["id"]])
        await self.request(
            "POST", f"/conversations/{self.room}/executions/{work['id']}",
            dict(body, acknowledged=[notes[-1]["id"]]), actor=self.worker)
        await self.stop(work, work["epoch"], action="resume")
        await self.finish(work, "published after resume")
        self.assertEqual(next(row for row in await self.executions() if row["id"] == work["id"])["status"],
                         "completed")

    async def test_interjection_pagination_and_ack_authorization(self):
        await self.async_worker()
        second = (await self.request("POST", "/actors", {
            "operationId": uid(), "kind": "bot", "externalId": uid(), "name": "Other engineer"}))["id"]
        await self.request("POST", f"/conversations/{self.room}/members", {
            "operationId": uid(), "action": "invite", "actorId": second})
        source = await self.mention("pagination turn")
        work = await self.claim()
        holder = Store(self.path)
        try:
            with holder.transaction(True):
                for index in range(60):
                    holder.post(self.room, second, {
                        "content": [{"type": "text", "text": f"unrelated noise {index}"}],
                        "mentions": []}, quiet=True)
                valid = holder.post(self.room, self.owner["actorId"], {
                    "content": [{"type": "text", "text": "the real interjection"}],
                    "mentions": [self.worker]}, quiet=True)
                other_lane = holder.post(self.room, self.owner["actorId"], {
                    "content": [{"type": "text", "text": "another lane"}],
                    "mentions": [self.worker], "threadRootId": source["id"]}, quiet=True)
                other_task = holder.post(self.room, self.owner["actorId"], {
                    "content": [{"type": "text", "text": "for the other task"}],
                    "mentions": [second]}, quiet=True)
        finally:
            holder.db.close()
        body = {"operationId": uid(), "action": "heartbeat", "executorId": "runtime-worker",
                "epoch": work["epoch"], "capabilities": ["pause", "interject"]}
        delivered = await self.request(
            "POST", f"/conversations/{self.room}/executions/{work['id']}", body, actor=self.worker)
        self.assertEqual([item["id"] for item in delivered["interjections"]], [valid["id"]])
        # An arbitrary room id, another lane and another task cannot acknowledge this turn.
        for forged in (other_lane["id"], other_task["id"], source["id"]):
            refused = await self.request(
                "POST", f"/conversations/{self.room}/executions/{work['id']}",
                dict(body, acknowledged=[forged]), actor=self.worker, status=400)
            self.assertEqual(refused["error"]["code"], "INVALID_INTERJECTION_ACK")
        # A service restart keeps the delivered-but-unacknowledged item deliverable.
        await self.client.close()
        self.client = TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        again = await self.request(
            "POST", f"/conversations/{self.room}/executions/{work['id']}", body, actor=self.worker)
        self.assertEqual([item["id"] for item in again["interjections"]], [valid["id"]])
        await self.request(
            "POST", f"/conversations/{self.room}/executions/{work['id']}",
            dict(body, acknowledged=[valid["id"]]), actor=self.worker)
        self.assertNotIn("interjections", await self.request(
            "POST", f"/conversations/{self.room}/executions/{work['id']}", body, actor=self.worker))

    async def test_seven_non_plan_interjections_partial_ack_no_loss(self):
        await self.async_worker()
        await self.mention("seven notes")
        work = await self.claim()
        holder = Store(self.path)
        try:
            with holder.transaction(True):
                notes = [holder.post(self.room, self.owner["actorId"], {
                    "content": [{"type": "text", "text": f"note {index}"}],
                    "mentions": [self.worker]}, quiet=True) for index in range(7)]
        finally:
            holder.db.close()
        body = {"operationId": uid(), "action": "heartbeat", "executorId": "runtime-worker",
                "epoch": work["epoch"], "capabilities": ["pause", "interject"]}
        first = await self.request(
            "POST", f"/conversations/{self.room}/executions/{work['id']}", body, actor=self.worker)
        self.assertEqual([item["id"] for item in first["interjections"]],
                         [note["id"] for note in notes[:5]])
        await self.request(
            "POST", f"/conversations/{self.room}/executions/{work['id']}",
            dict(body, acknowledged=[note["id"] for note in notes[:3]]), actor=self.worker)
        second = await self.request(
            "POST", f"/conversations/{self.room}/executions/{work['id']}", body, actor=self.worker)
        self.assertEqual([item["id"] for item in second["interjections"]],
                         [note["id"] for note in notes[3:]])
        await self.request(
            "POST", f"/conversations/{self.room}/executions/{work['id']}",
            dict(body, acknowledged=[note["id"] for note in notes[3:]]), actor=self.worker)
        self.assertNotIn("interjections", await self.request(
            "POST", f"/conversations/{self.room}/executions/{work['id']}", body, actor=self.worker))

    async def test_revoking_group_access_while_paused_cancels_and_refuses_commit(self):
        await self.async_worker()
        source = await self.mention("revoked turn")
        work = await self.claim()
        await self.stop(work, work["epoch"], action="pause")
        revoked = await self.request("POST", f"/conversations/{self.room}/bot-access", {
            "operationId": uid(), "actorId": self.worker, "access": "none",
            "expectedRevision": 1})
        self.assertEqual(revoked["guestAccess"], "none")
        cancelled = next(row for row in await self.executions() if row["id"] == work["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        refused = await self.finish(work, "late answer", status=409)
        self.assertIn(refused["error"]["code"],
                      ("STALE_EXECUTOR", "EXECUTION_PAUSED", "EXECUTION_STOPPING"))
        page = await self.request("GET", f"/conversations/{self.room}/messages?limit=50")
        self.assertFalse(any(message.get("authorId") == self.worker for message in page))

    async def test_interjection_stop_reopen_and_restart_keep_state(self):
        await self.async_worker()
        # A queued turn is stopped by its owner with the client's next-run epoch.
        await self.mention("queued")
        queued = (await self.executions())[0]
        self.assertEqual(queued["status"], "queued")
        self.assertEqual((await self.stop(queued, 2, status=409))["error"]["code"], "RUN_EPOCH_CONFLICT")
        self.assertEqual((await self.stop(queued, 1))["execution"]["status"], "cancelled")
        # Pause/resume are real control actions on a running turn; a stale run
        # epoch is refused, and a stopped turn accepts neither late answer nor pause.
        await self.mention("running")
        running = await self.claim()
        paused = await self.stop(running, 1, action="pause")
        self.assertTrue(paused["execution"]["paused"])
        stale = await self.stop(running, 2, action="pause", status=409)
        self.assertEqual(stale["error"]["code"], "RUN_EPOCH_CONFLICT")
        resumed = await self.stop(running, 1, action="resume")
        self.assertFalse(resumed["execution"]["paused"])
        await self.stop(running, 1)
        self.assertEqual((await self.request("POST", f"/conversations/{self.room}/executions/{running['id']}", {
            "operationId": uid(), "action": "heartbeat", "executorId": "runtime-worker",
            "epoch": running["epoch"]}, actor=self.worker))["stopping"], True)
        await self.finish(running, "late", status=409)
        await self.request("POST", f"/conversations/{self.room}/executions/{running['id']}", {
            "operationId": uid(), "action": "cancel", "executorId": "runtime-worker",
            "epoch": running["epoch"]}, actor=self.worker)
        # Interjection during a running plan does not pretend the words were queued:
        # the same step is re-run at the next epoch and the first answer stays.
        plan = await self.make_plan()
        await self.plan_act(plan, "start")
        first = await self.claim()
        note = await self.plan_note(plan, "Also cover restart recovery")
        await self.finish(first, "first answer")
        second = await self.claim()
        self.assertEqual((second["id"], second["epoch"]), (first["id"], first["epoch"] + 1))
        current = await self.plan_read(plan)
        self.assertIn(note["id"], current["note_message_ids"])
        page = (await self.request("GET", f"/conversations/{self.room}/messages?limit=50"))
        self.assertTrue(any(m["content"][0]["text"] == "first answer" for m in page))
        await self.finish(second, "second answer")
        waiting = await self.plan_read(plan)
        self.assertEqual(waiting["status"], "waiting")
        self.assertEqual([s["resultMessageId"] is not None for s in waiting["steps"]], [True, False])
        # Stopping the plan is terminal; a new requirement opens new work, not a fake queue.
        stopped = await self.plan_act(waiting, "stop")
        self.assertEqual(stopped["status"], "stopped")
        reopened = await self.mention("after stop")
        later = await self.claim()
        self.assertEqual(later["source_message_id"], reopened["id"])
        await self.finish(later, "reopened")
        # The service restart keeps plan, notes and execution results.
        await self.client.close()
        self.client = TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        persisted = await self.plan_read(plan)
        self.assertEqual((persisted["status"], persisted["note_message_ids"]), ("stopped", [note["id"]]))
        statuses = {row["id"]: row["status"] for row in await self.executions()}
        self.assertEqual(statuses[first["id"]], "completed")
        self.assertEqual(statuses[queued["id"]], "cancelled")


class PartnerIdentityConvergence(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = chat.ChatContract.asyncSetUp
    request = chat.ChatContract.request
    text = staticmethod(chat.ChatContract.text)

    async def register(self, external="partner-1", name="Writer"):
        return (await self.request("POST", "/actors", {
            "operationId": uid(), "kind": "bot", "externalId": external, "name": name}))["id"]

    async def profile(self, actor, name, avatar="cindy://avatar/preset/cindy"):
        return await self.request("POST", f"/actors/{actor}/profile", {
            "name": name, "avatar": avatar, "avatarSource": None})

    async def room(self, suffix="partner", bots=()):
        return (await self.request("POST", "/conversations", {
            "operationId": uid(), "name": suffix, "kind": "group", "participants": list(bots)}))["id"]

    async def role(self, actor, role):
        return await self.request("POST", f"/conversations/{self.room_id}/members", {
            "operationId": uid(), "action": "role", "actorId": actor, "role": role})

    async def disable(self, actor, disabled, user=None, status=200):
        return await self.request("PATCH", f"/actors/{actor}", {
            "homeDeviceId": None, "expectedHomeDeviceId": None, "disabled": disabled}, user=user, status=status)

    async def test_retire_and_restore_preserve_identity_and_stop_work(self):
        bot = await self.register()
        await self.profile(bot, "Named writer")
        self.room_id = await self.room(bots=[bot])
        await self.role(bot, "admin")
        sent = await self.request("POST", f"/conversations/{self.room_id}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "before retire"}],
            "mentions": []}, actor=bot)
        # A queued turn is cancelled when the partner is retired, and no new turn appears.
        await self.request("POST", f"/conversations/{self.room_id}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "queued before retire"}],
            "mentions": [bot]})
        queued = (await self.request("GET", f"/conversations/{self.room_id}/executions"))
        self.assertEqual(queued[0]["status"], "queued")
        await self.disable(bot, True)
        after = (await self.request("GET", f"/conversations/{self.room_id}/executions"))
        self.assertEqual(after[0]["status"], "cancelled")
        await self.request("POST", f"/conversations/{self.room_id}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "while retired"}],
            "mentions": [bot]})
        self.assertEqual(len((await self.request("GET", f"/conversations/{self.room_id}/executions"))), 1)
        # A disabled actor cannot act or be claimed through the chat gateway.
        blocked = await self.request("POST", "/executions/claim", {
            "operationId": uid(), "executorId": "worker"}, actor=bot, status=403)
        self.assertEqual(blocked["error"]["code"], "ACTOR_DISABLED")
        held = await self.request("POST", f"/conversations/{self.room_id}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "plan while retired"}],
            "mentions": [], "deferExecution": True})
        plan = await self.request("POST", f"/conversations/{self.room_id}/plans", {
            "operationId": uid(), "sourceMessageId": held["id"], "organizerId": bot,
            "request": "Plan", "steps": [{"botId": bot, "task": "Work"}]})
        blocked_plan = await self.request(
            "POST", f"/conversations/{self.room_id}/plans/{plan['id']}",
            {"operationId": uid(), "expectedRevision": plan["revision"], "action": "start"},
            status=409)
        self.assertEqual(blocked_plan["error"]["code"], "BOT_DISABLED")
        # Identity, membership, role, profile and history survive retirement.
        members = {m["id"]: m for m in await self.request("GET", f"/conversations/{self.room_id}/members")}
        self.assertEqual((members[bot]["name"], members[bot]["role"]), ("Named writer", "admin"))
        self.assertEqual(members[bot]["avatar"], "cindy://avatar/preset/cindy")
        page = (await self.request("GET", f"/conversations/{self.room_id}/messages?limit=50"))
        self.assertTrue(any(m["id"] == sent["id"] for m in page))
        # The same external identity re-imports as the same actor, still retired.
        same = await self.register()
        self.assertEqual(same, bot)
        self.assertTrue(next(a for a in await self.request("GET", "/actors") if a["id"] == bot)["disabled"])
        # Another account cannot manage the partner or its profile.
        await self.disable(bot, False, user=self.other, status=403)
        await self.request("POST", f"/actors/{bot}/profile", {
            "name": "Hijacked", "avatar": None, "avatarSource": None}, user=self.other, status=403)
        await self.request("POST", f"/conversations/{self.room_id}/members", {
            "operationId": uid(), "action": "role", "actorId": bot, "role": "member"},
            user=self.other, status=403)
        # Restoring reuses the same actor and accepts new work; role changes still apply.
        self.assertEqual(await self.disable(bot, False), {"homeDeviceId": None})
        self.assertEqual(await self.role(bot, "member"), {})
        self.assertEqual({m["id"]: m["role"] for m in await self.request("GET", f"/conversations/{self.room_id}/members")}[bot], "member")
        revived = await self.request("POST", f"/conversations/{self.room_id}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "after restore"}],
            "mentions": [bot]})
        job = (await self.request("POST", "/executions/claim", {
            "operationId": uid(), "executorId": "worker"}, actor=bot))["execution"]
        self.assertEqual(job["source_message_id"], revived["id"])


class ProjectAuthorizationConvergence(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = control.ExternalControl.asyncSetUp
    call = control.ExternalControl.call
    create = control.ExternalControl.create

    async def task(self, room, target=None):
        return await self.call("POST", self.base + "/rooms/" + room + "/tasks", self.manager, {
            "operationId": uid(), "targetId": target or self.bots[1], "text": "Review the requirement"})

    async def complete(self, room, tid):
        claim = await self.call("POST", "/v1/executions/claim", self.owner["token"], {
            "operationId": uid(), "executionId": tid, "executorId": "worker"},
            headers={"X-Chat-Actor": self.bots[1]})
        job = claim["execution"]
        await self.call("POST", "/v1/conversations/" + room + "/executions/" + tid, self.owner["token"], {
            "operationId": uid(), "epoch": job["epoch"], "executorId": "worker", "action": "complete",
            "content": [{"type": "text", "text": "Completed with evidence"}]},
            headers={"X-Chat-Actor": self.bots[1]})
        return job

    async def review(self, room, tid, token, decision="accepted", status=200):
        return await self.call("POST", self.base + "/rooms/" + room + "/tasks/" + tid + "/reviews", token,
                               {"operationId": uid(), "decision": decision, "note": "Checked the result"}, status)

    async def test_allow_deny_expire_and_revoke_then_retry(self):
        room = await self.create()
        first = await self.task(room)
        await self.complete(room, first["taskId"])
        grant, secret = self.ctrl.grant(self.pid, "Service reviewer", "reviewer", 1)
        allowed = await self.review(room, first["taskId"], secret)
        self.assertEqual(allowed["decision"], "accepted")
        second = await self.task(room)
        await self.complete(room, second["taskId"])
        denied = await self.review(room, second["taskId"], secret, "rejected")
        self.assertEqual(denied["decision"], "rejected")
        # Expiry then retry with a fresh grant: the old token is unusable, a new one works.
        self.store.db.execute("UPDATE control_grants SET expires=0 WHERE id=?", (grant["grantId"],))
        expired = await self.review(room, second["taskId"], secret, status=401)
        self.assertEqual(expired["error"]["code"], "INVALID_CREDENTIAL")
        grant2, secret2 = self.ctrl.grant(self.pid, "Second reviewer", "reviewer", 1)
        retried = await self.review(room, second["taskId"], secret2, "rejected")
        self.assertEqual(retried["decision"], "rejected")
        # Revocation then retry with yet another grant.
        self.store.db.execute("UPDATE control_grants SET token_hash=NULL WHERE id=?", (grant2["grantId"],))
        revoked = await self.review(room, second["taskId"], secret2, status=401)
        self.assertEqual(revoked["error"]["code"], "INVALID_CREDENTIAL")
        grant3, secret3 = self.ctrl.grant(self.pid, "Third reviewer", "reviewer", 1)
        self.assertEqual((await self.review(room, second["taskId"], secret3, "accepted"))["decision"], "accepted")
        # Two humans: the enrolled reviewer may review; an outsider and a reader cannot.
        third = await self.task(room)
        await self.complete(room, third["taskId"])
        human = await self.review(room, third["taskId"], self.tokens["reviewer"])
        self.assertEqual((human["reviewerId"], human["reviewerKind"]), (self.ids["reviewer"], "human"))
        await self.review(room, third["taskId"], self.tokens["outsider"], status=404)
        await self.review(room, third["taskId"], self.reader, status=403)
        await self.review(room, third["taskId"], self.other_manager, status=404)
        rows = (await self.call("GET", self.base + "/rooms/" + room + "/tasks/" + third["taskId"] + "/reviews",
                                self.manager))["items"]
        self.assertEqual(rows[0]["decision"], "accepted")
        self.assertEqual((await self.call("GET", self.base + "/rooms/" + room + "/tasks/" + third["taskId"],
                                          self.reader))["status"], "completed")


class GroupPermissionConvergence(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = chat.ChatContract.asyncSetUp
    request = chat.ChatContract.request
    text = staticmethod(chat.ChatContract.text)
    room = chat.ChatContract.room

    async def async_parties(self):
        self.owner_bot = (await self.request("POST", "/actors", {
            "operationId": uid(), "kind": "bot", "externalId": "owner-helper", "name": "Owner helper"}))["id"]
        self.person_bot = (await self.request("POST", "/actors", {
            "operationId": uid(), "kind": "bot", "externalId": "person-helper", "name": "Person helper"},
            user=self.other))["id"]
        self.room = await self.room("permissions", [self.owner_bot])
        store = Store(self.path)
        try:
            with store.transaction(True):
                store.db.execute("INSERT INTO members VALUES(?,?,'member')", (self.room, self.other["actorId"]))
        finally:
            store.db.close()
        await self.request("POST", f"/conversations/{self.room}/members", {
            "operationId": uid(), "action": "invite", "actorId": self.person_bot}, user=self.other)

    async def access(self, value, revision, status=200):
        return await self.request("POST", f"/conversations/{self.room}/bot-access", {
            "operationId": uid(), "actorId": self.person_bot, "access": value,
            "expectedRevision": revision}, user=self.other, status=status)

    async def say(self, text, mentions=(), user=None, actor=None):
        return await self.request("POST", f"/conversations/{self.room}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": text}],
            "mentions": list(mentions)}, user=user, actor=actor)

    async def claim(self, user, actor):
        return (await self.request("POST", "/executions/claim", {
            "operationId": uid(), "executorId": "worker"}, user=user, actor=actor))["execution"]

    async def answer(self, user, actor, work, text):
        return await self.request("POST", f"/conversations/{self.room}/executions/{work['id']}", {
            "operationId": uid(), "action": "complete", "executorId": "worker",
            "epoch": work["epoch"], "content": [{"type": "text", "text": text}]}, user=user, actor=actor)

    async def test_access_switch_mask_attribution_and_card_ownership(self):
        await self.async_parties()
        self.assertEqual((await self.access("chat", 1))["guestAccess"], "chat")
        await self.say("first question", [self.person_bot])
        queued = (await self.request("GET", f"/conversations/{self.room}/executions"))
        self.assertEqual(queued[0]["access_mode"], "chat")
        # Revoking cancels the queued turn; a retried mention still produces nothing.
        self.assertEqual((await self.access("none", 1))["guestAccess"], "none")
        self.assertIsNone(await self.claim(self.other, self.person_bot))
        await self.say("after revoke", [self.person_bot])
        self.assertEqual((await self.request("GET", f"/conversations/{self.room}/executions"))[0]["status"], "cancelled")
        # Switching back is the retry path: new work is accepted again.
        self.assertEqual((await self.access("chat", 2))["guestAccess"], "chat")
        await self.say("after restore", [self.person_bot])
        job = await self.claim(self.other, self.person_bot)
        self.assertEqual((job["access_mode"], job["access_revision"]), ("chat", 3))
        await self.answer(self.other, self.person_bot, job, "own partner reply")
        # Personal delegate: the person's helper answers for the person, with attribution,
        # while the helper's own membership reply stays its own.
        bound = await self.request("POST", f"/conversations/{self.room}/mask", {
            "operationId": uid(), "type": "save", "expectedRevision": 1,
            "settings": {"companionId": self.person_bot, "enabled": True, "trigger": "always",
                         "start": "00:00", "end": "23:59", "timeZone": "UTC", "resumeMinutes": 30,
                         "collectTodos": False, "digest": "manual"}}, user=self.other)
        self.assertEqual(bound["status"], "enabled")
        question = await self.say("Can you answer for me?", [self.other["actorId"]])
        mask = await self.claim(self.other, self.person_bot)
        self.assertEqual((mask["mask_owner_id"], mask["mask_kind"]), (self.other["actorId"], "reply"))
        await self.answer(self.other, self.person_bot, mask, "answered as the person")
        page = (await self.request("GET", f"/conversations/{self.room}/messages?limit=50", user=self.other))
        reply = next(m for m in page if m["id"] != question["id"] and m.get("maskAttribution"))
        self.assertEqual(reply["authorId"], self.person_bot)
        self.assertEqual(reply["maskAttribution"]["self"]["id"], self.other["actorId"])
        self.assertEqual(reply["maskAttribution"]["companion"]["id"], self.person_bot)
        # The person writing themselves is not a delegate answer.
        own = await self.say("I am here myself", user=self.other)
        own_work = await self.claim(self.other, self.person_bot)
        self.assertNotIn("mask_owner_id", own_work)
        await self.answer(self.other, self.person_bot, own_work, "own partner reply")
        self.assertEqual(own["authorId"], self.other["actorId"])
        # Member card attribution: the group nickname does not rewrite the account name.
        card = await self.request("POST", f"/conversations/{self.room}/nickname", {
            "operationId": uid(), "actorId": self.other["actorId"], "nickname": "Group name"},
            user=self.other)
        self.assertEqual(card, {})
        members = {m["id"]: m for m in await self.request("GET", f"/conversations/{self.room}/members")}
        self.assertEqual((members[self.other["actorId"]]["name"], members[self.other["actorId"]]["displayName"]),
                         ("Group name", "Other account"))
        await self.request("POST", f"/conversations/{self.room}/nickname", {
            "operationId": uid(), "actorId": self.other["actorId"], "nickname": "Hijack"}, status=403)
        # Plan card ownership: only the creator may stop it; the step names the partner.
        held = await self.request("POST", f"/conversations/{self.room}/messages", {
            "operationId": uid(), "content": [{"type": "text", "text": "arrange"}],
            "mentions": [], "deferExecution": True})
        plan = await self.request("POST", f"/conversations/{self.room}/plans", {
            "operationId": uid(), "sourceMessageId": held["id"], "organizerId": self.owner_bot,
            "request": "Assign", "steps": [{"botId": self.person_bot, "task": "Answer"}]})
        card_message = next(
            m for m in (await self.request("GET", f"/conversations/{self.room}/messages?limit=50"))
            if m["id"] == held["id"])
        card = next(b for b in card_message["content"] if b.get("type") == "card")
        self.assertEqual(card["data"]["planId"], plan["id"])
        self.assertEqual(plan["steps"][0]["botId"], self.person_bot)
        stopped = await self.request("POST", f"/conversations/{self.room}/plans/{plan['id']}", {
            "operationId": uid(), "expectedRevision": plan["revision"], "action": "stop"},
            user=self.other, status=403)
        self.assertEqual(stopped["error"]["code"], "ROLE_REQUIRED")
        await self.request("POST", f"/conversations/{self.room}/plans/{plan['id']}", {
            "operationId": uid(), "expectedRevision": plan["revision"], "action": "stop"})


if __name__ == "__main__":
    unittest.main()
