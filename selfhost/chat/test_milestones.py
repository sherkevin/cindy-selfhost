"""Real queue, HTTP, scoped credentials, file bytes and durable stage decisions."""

import os
import unittest

from aiohttp.test_utils import TestClient, TestServer
from delivery import config
from milestones import Milestones
from server import build_app
from store import uid
import test_recruitment as existing


@unittest.skipUnless(
    os.name == "posix", "File delivery service requires private POSIX storage"
)
class StageTests(unittest.IsolatedAsyncioTestCase):
    fixture = existing.RecruitmentTests
    bot = fixture.bot
    new_room = fixture.new_room
    api = fixture.api
    claim = fixture.claim
    trigger = fixture.trigger
    do_recruit = fixture.do_recruit

    async def asyncSetUp(self):
        await self.fixture.asyncSetUp(self)
        self.stages = Milestones(self.store)
        root = self.path.parent / "files"
        root.mkdir(mode=0o700)
        with self.store.transaction(True):
            self.manager = self.ctl.grant(
                self.project, "outside manager", "manager", 1
            )[1]
            self.reader = self.ctl.grant(self.project, "outside reader", "reader", 1)[1]
            self.other_manager = self.ctl.grant(
                self.other, "other manager", "manager", 1
            )[1]
            config(
                self.store.db,
                self.project,
                self.room,
                root,
                {
                    "files": ["guide.md"],
                    "roles": {
                        "engineering": {
                            "read": ["guide.md"],
                            "write": ["guide.md"],
                            "check": False,
                        },
                        "review": {"read": ["guide.md"], "write": [], "check": True},
                    },
                    "checks": [
                        {
                            "name": "Operator guide",
                            "file": "guide.md",
                            "contains": "Operator",
                        }
                    ],
                },
            )
            part = {
                "objective": "Deliver the operator guide.",
                "writers": {"guide.md": "engineering"},
                "reviewer": "review",
                "checks": ["Operator guide"],
            }
            self.stages.configure(
                self.project,
                self.room,
                {
                    "maxStarts": 15,
                    "maxSeconds": 600,
                    "maxResumes": 1,
                    "stages": [{**part, "key": "draft"}, {**part, "key": "refine"}],
                },
            )
        self.route = "projects/" + self.project + "/rooms/" + self.room + "/milestones"

    async def cmd(self, action, token=None, op=None, status=200):
        return await self.api(
            token or self.manager,
            self.route + "/" + action,
            {"operationId": op or uid()},
            status=status,
        )

    async def role(self, key):
        offered = (
            await self.api(
                self.host,
                "hosts/acquire",
                {
                    "operationId": uid(),
                    "workerId": "host-" + key,
                    "templateKeys": [key],
                },
            )
        )["assignment"]
        role = offered["runnerToken"]
        return role, await self.claim(role)

    async def tool(self, role, job, name, args):
        return await self.api(
            role,
            "runner/executions/" + job["id"] + "/files",
            {
                "executorId": "worker",
                "epoch": job["epoch"],
                "operationId": uid(),
                "tool": name,
                "arguments": args,
            },
        )

    async def done(self, role, job, text, mentions=None, status=200):
        return await self.api(
            role,
            "runner/executions/" + job["id"],
            {
                "executorId": "worker",
                "epoch": job["epoch"],
                "operationId": uid(),
                "action": "complete",
                "content": [{"type": "text", "text": text}],
                "mentions": mentions or [],
            },
            status=status,
        )

    async def stage(self, key, value, *, after_review=None, skip_edit=False):
        lead = await self.claim(self.lead_token)
        await self.do_recruit(self.lead_token, lead, ["engineering", "review"])
        eng, ej = await self.role("engineering")
        rev, rj = await self.role("review")
        req = await self.tool(eng, ej, "read_file", {"name": "guide.md"})
        if not skip_edit:
            req = await self.tool(
                eng,
                ej,
                "write_file",
                {"name": "guide.md", "text": value, "previousSha256": req["sha256"]},
            )
        await self.tool(rev, rj, "check_delivery", {})
        if after_review:
            await self.tool(
                eng,
                ej,
                "write_file",
                {
                    "name": "guide.md",
                    "text": after_review,
                    "previousSha256": req["sha256"],
                },
            )
        await self.done(eng, ej, "Edited")
        await self.done(rev, rj, "Verified", [self.leader])
        final = await self.claim(self.lead_token)
        await self.done(self.lead_token, final, "STAGE_ACCEPTED " + key)
        return await self.api(self.reader, self.route)

    async def test_atomic_transition_restart_replay_and_actual_versions(self):
        op = uid()
        initial = await self.cmd("start", op=op)
        self.assertEqual(await self.cmd("start", op=op), initial)
        now = await self.stage("draft", "Operator draft")
        self.assertEqual(now["step"], "refine")
        self.assertEqual(len(now["attempts"]), 2)
        await self.client.close()
        self.client = TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        # Old role slots belonged to worker processes that have now exited; release them explicitly.
        for row in self.store.db.execute(
            "SELECT id,worker FROM recruit_slots WHERE released=0"
        ).fetchall():
            await self.api(
                self.host,
                "hosts/slots/" + row["id"],
                {"workerId": row["worker"], "action": "release"},
            )
        end = await self.stage("refine", "Operator final")
        self.assertEqual(end["state"], "completed")
        self.assertEqual(end["chargedStarts"], 8)
        self.assertEqual(
            [x["result"] for x in end["attempts"]], ["accepted", "accepted"]
        )
        self.assertNotEqual(
            end["attempts"][0]["evidence"]["versions"],
            end["attempts"][1]["evidence"]["versions"],
        )
        await self.cmd("resume", status=409)

    async def test_outside_roles_pause_retry_and_deadline(self):
        await self.cmd("start", self.reader, status=403)
        await self.cmd("start", self.other_manager, status=404)
        await self.cmd("start")
        job = await self.claim(self.lead_token)
        self.assertEqual((await self.cmd("pause"))["state"], "paused")
        await self.done(self.lead_token, job, "late", status=409)
        self.assertIsNone(await self.claim(self.lead_token))
        resumed = await self.cmd("resume")
        self.assertEqual(resumed["chargedStarts"], 1)
        self.assertEqual(len(resumed["attempts"]), 2)
        self.store.db.execute(
            "UPDATE milestone_plans SET stop_at=0 WHERE room=?", (self.room,)
        )
        state = await self.api(self.reader, self.route)
        self.assertEqual(state["reason"], "wall-clock budget reached")
        await self.cmd("resume", status=409)
        self.assertIsNotNone(
            await self.trigger(self.second, self.leader, self.lead_token)
        )

    async def test_changed_bytes_after_independent_review_do_not_advance(self):
        await self.cmd("start")
        result = await self.stage(
            "draft", "Operator draft", after_review="Operator unchecked change"
        )
        self.assertEqual(result["state"], "needs_attention")
        self.assertEqual(len(result["attempts"]), 1)
        self.assertIsNone(result["attempts"][0]["evidence"])

    async def test_duplicate_content_cannot_count_as_new_stage(self):
        await self.cmd("start")
        await self.stage("draft", "Operator unchanged")
        for row in self.store.db.execute(
            "SELECT id,worker FROM recruit_slots WHERE released=0"
        ).fetchall():
            await self.api(
                self.host,
                "hosts/slots/" + row["id"],
                {"workerId": row["worker"], "action": "release"},
            )
        result = await self.stage("refine", "Operator unchanged")
        self.assertEqual(result["state"], "needs_attention")

    async def test_start_limit_cannot_be_reset_by_resume(self):
        await self.cmd("start")
        self.store.db.execute(
            "UPDATE milestone_plans SET budget=1 WHERE room=?", (self.room,)
        )
        lead = await self.claim(self.lead_token)
        await self.done(self.lead_token, lead, "Attempt to hand off", [self.member])
        result = await self.api(self.reader, self.route)
        self.assertEqual(result["chargedStarts"], 1)
        self.assertEqual(result["state"], "needs_attention")
        await self.cmd("resume", status=409)
