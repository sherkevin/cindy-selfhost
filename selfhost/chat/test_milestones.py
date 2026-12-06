"""Real queue, HTTP, scoped credentials, file bytes and durable stage decisions."""

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from aiohttp.test_utils import TestClient, TestServer
from delivery import config
from milestones import Milestones
from server import build_app
from store import ApiError, uid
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
                            "mustContain": ["Operator"],
                            "mustOmit": ["unapproved placeholder"],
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
        job = await self.claim(role)
        access, revision = self.store.access(self.room, job["bot_id"])
        if access != "tools":
            self.store.set_bot_access(self.room, self.owner, job["bot_id"], {
                "operationId": uid(), "actorId": job["bot_id"],
                "access": "tools", "expectedRevision": revision})
        return role, job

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

    def enable_auto_resume(self, *, delay=1, backoff=1, attempts=2, resumes=3):
        with self.store.transaction(True):
            row = self.store.db.execute(
                "SELECT recipe FROM milestone_plans WHERE room=?", (self.room,)
            ).fetchone()
            recipe = json.loads(row["recipe"])
            recipe["maxResumes"] = resumes
            recipe["autoResume"] = {
                "enabled": True,
                "delaySeconds": delay,
                "backoffSeconds": backoff,
                "maxAttempts": attempts,
            }
            self.store.db.execute(
                "UPDATE milestone_plans SET recipe=? WHERE room=?",
                (json.dumps(recipe), self.room),
            )

    async def fail_usage(self, job, failure="usage_limit"):
        # Synthetic recognizable quota/disconnect interruption through the real
        # runner entry. No model call and no real provider quota is consumed.
        await self.api(
            self.lead_token,
            "runner/executions/" + job["id"],
            {
                "executorId": "worker",
                "epoch": job["epoch"],
                "operationId": uid(),
                "action": "fail",
                "failure": failure,
            },
        )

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

    async def test_reissued_lease_charges_a_new_start_and_closes_the_old_interval(self):
        await self.cmd("start")
        first = await self.claim(self.lead_token)
        row = self.store.db.execute(
            "SELECT at FROM milestone_charges WHERE work=? AND epoch=1", (first["id"],)
        ).fetchone()
        self.store.db.execute(
            "UPDATE group_work SET expires=? WHERE id=?", (row["at"], first["id"])
        )
        again = await self.claim(self.lead_token, worker="replacement")
        self.assertEqual((again["id"], again["epoch"]), (first["id"], 2))
        charges = self.store.db.execute(
            "SELECT at,ended,waited FROM milestone_charges WHERE work=? ORDER BY epoch",
            (first["id"],),
        ).fetchall()
        self.assertEqual(charges[0]["at"], charges[0]["ended"])
        self.assertAlmostEqual(
            charges[1]["waited"], charges[1]["at"] - charges[0]["ended"], places=3
        )
        self.assertEqual((await self.api(self.reader, self.route))["chargedStarts"], 2)

    async def test_forbidden_text_prevents_independent_stage_acceptance(self):
        await self.cmd("start")
        result = await self.stage("draft", "Operator guide with unapproved placeholder")
        self.assertEqual(result["state"], "needs_attention")
        self.assertEqual(len(result["attempts"]), 1)
        self.assertIsNone(result["attempts"][0]["evidence"])

    async def test_usage_limit_waits_then_resumes_the_same_task(self):
        started = await self.cmd("start")
        origin = started["attempts"][0]["origin"]
        lead = await self.claim(self.lead_token)
        fail_op = uid()
        # A recognizable quota interruption through the real runner entry; no model call.
        await self.api(
            self.lead_token,
            "runner/executions/" + lead["id"],
            {
                "executorId": "worker",
                "epoch": lead["epoch"],
                "operationId": fail_op,
                "action": "fail",
                "failure": "usage_limit",
            },
        )
        status = await self.api(self.reader, self.route)
        self.assertEqual(
            (status["state"], status["reason"], status["failure"]),
            ("usage_limited", "usage_limit", "usage_limit"),
        )
        self.assertIsNotNone(status["resumeAt"])
        # Before the synthetic reset there is no resume, and the wait is unchanged.
        await self.cmd("resume", status=409)
        self.assertEqual((await self.api(self.reader, self.route))["state"], "usage_limited")
        await asyncio.sleep(6)
        resumed = await self.cmd("resume", op="goal-resume-1")
        self.assertEqual(resumed["state"], "active")
        # Replaying the same operation is idempotent and resumes only once.
        self.assertEqual(await self.cmd("resume", op="goal-resume-1"), resumed)
        # The same attempt/task identity is kept on the same worktree.
        after_resume = await self.api(self.reader, self.route)
        self.assertEqual(len(after_resume["attempts"]), 1)
        self.assertEqual(after_resume["attempts"][0]["origin"], origin)
        lead2 = await self.claim(self.lead_token)
        self.assertEqual(lead2["id"], lead["id"])
        charged = await self.api(self.reader, self.route)
        self.assertEqual((charged["chargedStarts"], charged["maxStarts"]), (2, 15))
        # The native runner receipt for the interrupted turn is preserved.
        self.assertIsNotNone(
            self.store.db.execute(
                "SELECT 1 FROM runner_operations WHERE op=?", (fail_op,)
            ).fetchone()
        )
        await self.do_recruit(self.lead_token, lead2, ["engineering", "review"])
        eng, ej = await self.role("engineering")
        rev, rj = await self.role("review")
        req = await self.tool(eng, ej, "read_file", {"name": "guide.md"})
        await self.tool(
            eng,
            ej,
            "write_file",
            {"name": "guide.md", "text": "Operator draft", "previousSha256": req["sha256"]},
        )
        await self.tool(rev, rj, "check_delivery", {})
        await self.done(eng, ej, "Edited")
        await self.done(rev, rj, "Verified", [self.leader])
        final = await self.claim(self.lead_token)
        await self.done(self.lead_token, final, "STAGE_ACCEPTED draft")
        result = await self.api(self.reader, self.route)
        self.assertEqual(result["step"], "refine")
        self.assertEqual(result["attempts"][0]["result"], "accepted")
        self.assertIsNone(result["attempts"][1]["result"])
        # A new explicit resume after the active transition is refused.
        await self.cmd("resume", status=409)

    async def test_usage_limit_terminal_cancel_revoke_and_isolation(self):
        await self.cmd("start")
        lead = await self.claim(self.lead_token)
        await self.api(
            self.lead_token,
            "runner/executions/" + lead["id"],
            {
                "executorId": "worker",
                "epoch": lead["epoch"],
                "operationId": uid(),
                "action": "fail",
                "failure": "disconnected",
            },
        )
        status = await self.api(self.reader, self.route)
        self.assertEqual((status["state"], status["failure"]), ("usage_limited", "disconnected"))
        # An explicit cancel is terminal and blocks the wait.
        cancelled = await self.cmd("cancel")
        self.assertEqual(cancelled["state"], "cancelled")
        await asyncio.sleep(6)
        await self.cmd("resume", status=409)
        # Unauthorized roles and another project cannot resume this goal.
        await self.cmd("resume", self.reader, status=403)
        await self.cmd("resume", self.other_manager, status=404)
        # A revoked manager grant cannot resume.
        with self.store.transaction(True):
            granted, secret = self.ctl.grant(self.project, "goal manager", "manager", 1)
        await self.cmd("resume", token=secret, status=409)
        with self.store.transaction(True):
            self.store.db.execute(
                "UPDATE control_grants SET token_hash=NULL WHERE project=? AND id=?",
                (self.project, granted["grantId"]),
            )
        await self.cmd("resume", token=secret, status=401)

    async def test_auto_resume_continues_after_the_configured_wait(self):
        self.enable_auto_resume()
        started = await self.cmd("start")
        origin = started["attempts"][0]["origin"]
        lead = await self.claim(self.lead_token)
        await self.fail_usage(lead)
        waiting = await self.api(self.reader, self.route)
        self.assertEqual(waiting["state"], "usage_limited")
        self.assertEqual(waiting["autoResumes"], 0)
        # No resume command is sent: past the configured delay the next ordinary
        # wakeup (a status read) continues the same goal automatically.
        await asyncio.sleep(1.6)
        resumed = await self.api(self.reader, self.route)
        self.assertEqual((resumed["state"], resumed["autoResumes"]), ("active", 1))
        self.assertEqual(resumed["attempts"][0]["origin"], origin)
        # A repeated wakeup neither resumes again nor creates a second task.
        again = await self.api(self.reader, self.route)
        self.assertEqual((again["state"], again["autoResumes"]), ("active", 1))
        self.assertEqual(len(again["attempts"]), 1)
        lead2 = await self.claim(self.lead_token)
        self.assertEqual(lead2["id"], lead["id"])
        self.assertIsNone(await self.claim(self.lead_token))

    async def test_auto_resume_backoff_restart_and_attempt_stop(self):
        self.enable_auto_resume(attempts=2, resumes=3)
        await self.cmd("start")
        first = await self.claim(self.lead_token)
        await self.fail_usage(first)
        await asyncio.sleep(1.6)
        self.assertEqual(
            (await self.api(self.reader, self.route))["autoResumes"], 1
        )
        second = await self.claim(self.lead_token)
        self.assertEqual(second["id"], first["id"])
        # Second interruption: restart the chat service. The persisted plan
        # identity alone recovers it before any request reaches the new server.
        await self.fail_usage(second)
        await asyncio.sleep(1.6)
        await self.client.close()
        self.client = TestClient(TestServer(build_app(self.path)))
        row = self.store.db.execute(
            "SELECT state,auto_resumes FROM milestone_plans WHERE room=?",
            (self.room,),
        ).fetchone()
        self.assertEqual((row["state"], row["auto_resumes"]), ("active", 2))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        third = await self.claim(self.lead_token)
        self.assertEqual(third["id"], first["id"])
        # Third interruption reaches the configured attempt bound: stop instead
        # of resuming again, and leave the task failed.
        await self.fail_usage(third)
        await asyncio.sleep(2.6)
        stopped = await self.api(self.reader, self.route)
        self.assertEqual(stopped["state"], "needs_attention")
        self.assertEqual(stopped["reason"], "auto-resume budget reached")
        self.assertEqual(stopped["autoResumes"], 2)
        self.assertIsNone(await self.claim(self.lead_token))

    async def test_auto_resume_stops_when_the_resume_budget_is_spent(self):
        self.enable_auto_resume(attempts=3, resumes=1)
        await self.cmd("start")
        first = await self.claim(self.lead_token)
        await self.fail_usage(first)
        await asyncio.sleep(1.6)
        self.assertEqual(
            (await self.api(self.reader, self.route))["autoResumes"], 1
        )
        second = await self.claim(self.lead_token)
        await self.fail_usage(second)
        await asyncio.sleep(1.6)
        stopped = await self.api(self.reader, self.route)
        self.assertEqual((stopped["state"], stopped["reason"]), ("needs_attention", "auto-resume budget reached"))
        self.assertEqual(stopped["autoResumes"], 1)
        self.assertIsNone(await self.claim(self.lead_token))

    async def test_auto_resume_does_not_continue_after_cancel(self):
        self.enable_auto_resume()
        await self.cmd("start")
        lead = await self.claim(self.lead_token)
        await self.fail_usage(lead)
        cancelled = await self.cmd("cancel")
        self.assertEqual(cancelled["state"], "cancelled")
        await asyncio.sleep(1.6)
        status = await self.api(self.reader, self.route)
        self.assertEqual((status["state"], status["autoResumes"]), ("cancelled", 0))
        self.assertIsNone(await self.claim(self.lead_token))

    async def test_auto_resume_does_not_continue_after_manager_revoke(self):
        self.enable_auto_resume()
        await self.cmd("start")
        manager_id = self.store.db.execute(
            "SELECT manager FROM milestone_plans WHERE room=?", (self.room,)
        ).fetchone()["manager"]
        lead = await self.claim(self.lead_token)
        await self.fail_usage(lead)
        with self.store.transaction(True):
            self.store.db.execute(
                "UPDATE control_grants SET token_hash=NULL WHERE project=? AND id=?",
                (self.project, manager_id),
            )
        await asyncio.sleep(1.6)
        revoked = await self.api(self.reader, self.route)
        self.assertEqual(revoked["state"], "needs_attention")
        self.assertEqual(revoked["reason"], "manager grant expired or revoked")
        self.assertEqual(revoked["autoResumes"], 0)
        self.assertIsNone(await self.claim(self.lead_token))

    async def test_auto_resume_does_not_retry_a_plain_failure(self):
        self.enable_auto_resume()
        await self.cmd("start")
        lead = await self.claim(self.lead_token)
        await self.api(
            self.lead_token,
            "runner/executions/" + lead["id"],
            {
                "executorId": "worker",
                "epoch": lead["epoch"],
                "operationId": uid(),
                "action": "fail",
            },
        )
        stopped = await self.api(self.reader, self.route)
        self.assertEqual(stopped["state"], "needs_attention")
        await asyncio.sleep(1.6)
        again = await self.api(self.reader, self.route)
        self.assertEqual((again["state"], again["autoResumes"]), ("needs_attention", 0))
        self.assertIsNone(await self.claim(self.lead_token))

    async def test_configure_validates_bounded_auto_resume(self):
        manifest = {
            "files": ["guide.md"],
            "roles": {
                "engineering": {"read": ["guide.md"], "write": ["guide.md"], "check": False},
                "review": {"read": ["guide.md"], "write": [], "check": True},
            },
            "checks": [{"name": "Operator guide", "file": "guide.md", "mustContain": ["Operator"], "mustOmit": []}],
        }
        part = {
            "objective": "Deliver the operator guide.",
            "writers": {"guide.md": "engineering"},
            "reviewer": "review",
            "checks": ["Operator guide"],
        }
        valid, invalid = self.second, self.new_room(self.project)
        for room in (valid, invalid):
            root = self.path.parent / ("auto-files-" + room)
            root.mkdir(mode=0o700)
            with self.store.transaction(True):
                config(self.store.db, self.project, room, root, manifest)
        auto = {"enabled": True, "delaySeconds": 1, "backoffSeconds": 2, "maxAttempts": 2}
        with self.store.transaction(True):
            self.stages.configure(
                self.project,
                valid,
                {"maxStarts": 15, "maxSeconds": 600, "maxResumes": 3,
                 "autoResume": auto, "stages": [{**part, "key": "draft"}]},
            )
        status = await self.api(
            self.reader, "projects/" + self.project + "/rooms/" + valid + "/milestones"
        )
        self.assertEqual(status["autoResume"], auto)
        self.assertEqual(status["autoResumes"], 0)
        for bad in (
            {**auto, "enabled": "yes"},
            {**auto, "delaySeconds": 301},
            {"enabled": True, "delaySeconds": 1, "backoffSeconds": 2},
        ):
            with self.assertRaises(ApiError):
                with self.store.transaction(True):
                    self.stages.configure(
                        self.project,
                        invalid,
                        {"maxStarts": 15, "maxSeconds": 600, "maxResumes": 3,
                         "autoResume": bad, "stages": [{**part, "key": "draft"}]},
                    )

    async def test_goal_cli_checks_project_room_binding(self):
        chat = Path(__file__).resolve().parent

        def secret_file(secret):
            path = self.path.parent / ("goal-cli-" + uid() + ".token")
            path.write_text(secret, encoding="ascii")
            path.chmod(0o600)
            return path

        def cli(project, room, secret, *args):
            command = [
                sys.executable,
                str(chat / "goal.py"),
                "--db",
                str(self.path),
                "--project",
                project,
                "--room",
                room,
                "--token-file",
                str(secret_file(secret)),
                *args,
            ]
            return subprocess.run(command, capture_output=True, text=True)

        # Same-project positive: status and every normal control action.
        result = cli(self.project, self.room, self.manager, "status")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["state"], "configured")
        result = cli(self.project, self.room, self.manager, "start", "--operation-id", "cli-start")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["state"], "active")
        result = cli(self.project, self.room, self.manager, "pause", "--operation-id", "cli-pause")
        self.assertEqual(json.loads(result.stdout)["state"], "paused")
        result = cli(self.project, self.room, self.manager, "resume", "--operation-id", "cli-resume")
        self.assertEqual(json.loads(result.stdout)["state"], "active")
        result = cli(self.project, self.room, self.manager, "cancel", "--operation-id", "cli-cancel")
        self.assertEqual(json.loads(result.stdout)["state"], "cancelled")
        # A room in another project is refused before read or change.
        result = cli(self.other, self.room, self.other_manager, "status")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["error"]["code"], "ROOM_NOT_FOUND")
        result = cli(self.other, self.room, self.other_manager, "start", "--operation-id", "cross")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["error"]["code"], "ROOM_NOT_FOUND")
        # Revoked and expired grants are refused.
        with self.store.transaction(True):
            revoked, revoked_secret = self.ctl.grant(
                self.project, "revoked manager", "manager", 1
            )
            expired, expired_secret = self.ctl.grant(
                self.project, "expired manager", "manager", 1
            )
            self.store.db.execute(
                "UPDATE control_grants SET token_hash=NULL WHERE id=?", (revoked["grantId"],)
            )
            self.store.db.execute(
                "UPDATE control_grants SET expires=0 WHERE id=?", (expired["grantId"],)
            )
        result = cli(self.project, self.room, revoked_secret, "status")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["error"]["code"], "INVALID_CREDENTIAL")
        result = cli(self.project, self.room, expired_secret, "status")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["error"]["code"], "INVALID_CREDENTIAL")
