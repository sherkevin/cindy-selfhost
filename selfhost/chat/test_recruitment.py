import asyncio
import tempfile
import time
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer
from recruitment import Recruitment
from runner_api import RunnerAPI
from server import build_app
from store import Store, uid
from supervisor import Supervisor


class RecruitmentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "chat.sqlite"
        self.store = Store(self.path)
        self.addCleanup(self.store.db.close)
        self.ctl = Supervisor(self.store)
        self.run = RunnerAPI(self.store)
        self.recruit = Recruitment(self.store, self.run, initialize=False)
        identity = self.store.create_user("Synthetic owner")
        self.owner, self.owner_token = identity["actorId"], identity["token"]
        self.leader = self.bot("Lead")
        self.member = self.bot("Existing member")
        self.project = self.ctl.create_project(self.owner, "A", [self.leader, self.member])["projectId"]
        self.other = self.ctl.create_project(self.owner, "B", [self.leader, self.member])["projectId"]
        self.lead_token = self.run.grant(self.project, self.leader)[1]
        self.member_token = self.run.grant(self.project, self.member)[1]
        self.other_token = self.run.grant(self.other, self.leader)[1]
        self.room = self.new_room(self.project)
        self.second = self.new_room(self.project)
        self.outside = self.new_room(self.other)
        self.recruit.limit(self.project, 2)
        self.recruit.limit(self.other, 1)
        self.hid, self.host = self.recruit.add_host(self.project, "Linux host", 2)
        _, self.outside_host = self.recruit.add_host(self.other, "Other host", 1)
        for key, role in (
            ("engineering", "Implementation engineer"),
            ("review", "Review engineer"),
            ("design", "UI designer"),
        ):
            self.recruit.add_template(self.project, key, role, self.hid, "claude")
        self.client = TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def bot(self, name):
        return self.store.register_bot(self.owner, {"kind": "bot", "name": name, "externalId": uid()})["id"]

    def new_room(self, project):
        p = self.ctl.project(project)
        return self.ctl.create_room(
            p, {"name": "Synthetic room", "memberIds": [self.leader, self.member], "leaderId": self.leader}
        )["roomId"]

    async def api(self, token, path, body=None, *, status=200):
        headers = {"Authorization": "Bearer " + token}
        if body is None:
            response = await self.client.get("/selfhost/v1/" + path, headers=headers)
        else:
            response = await self.client.post("/selfhost/v1/" + path, headers=headers, json=body)
        result = await response.json()
        self.assertEqual(response.status, status, result)
        return result

    async def claim(self, token, worker="worker"):
        return (await self.api(token, "runner/claim", {"operationId": uid(), "executorId": worker}))[
            "execution"
        ]

    async def trigger(self, room, bot, token):
        with self.store.transaction(True):
            self.store.post(
                room, self.owner, {"content": [{"type": "text", "text": "Review sample"}], "mentions": [bot]}
            )
        return await self.claim(token)

    async def do_recruit(self, token, job, keys, *, status=200, op=None, **extra):
        return await self.api(
            token,
            "runner/executions/" + job["id"] + "/recruit",
            {
                "operationId": op or uid(),
                "executorId": "worker",
                "epoch": job["epoch"],
                "templateKeys": keys,
                "text": "Check the sample",
                **extra,
            },
            status=status,
        )

    async def assignment(self, token, worker="host-process", op=None):
        return (await self.api(token, "hosts/acquire", {"operationId": op or uid(), "workerId": worker}))[
            "assignment"
        ]

    async def report_standby_review(self, token):
        return await self.api(token, "hosts/acquire", {
            "operationId": uid(), "workerId": "standby", "templateKeys": ["review"],
            "capabilities": {"maxWorkers": 1, "activeSlots": [], "templates": {
                "review": {"role": "Review engineer", "harness": "claude"}}},
        })

    async def finish(self, token, job, text="Done"):
        return await self.api(
            token,
            "runner/executions/" + job["id"],
            {
                "operationId": uid(),
                "executorId": "worker",
                "epoch": job["epoch"],
                "action": "complete",
                "content": [{"type": "text", "text": text}],
            },
        )

    async def test_parallel_roles_idempotence_and_quota(self):
        leader = await self.trigger(self.room, self.leader, self.lead_token)
        context = await self.api(
            self.lead_token, "runner/executions/" + leader["id"] + "/context?executorId=worker&epoch=1"
        )
        self.assertEqual({r["key"] for r in context["recruitTemplates"]}, {"engineering", "review", "design"})
        op = uid()
        joined = await self.do_recruit(self.lead_token, leader, ["engineering", "review", "design"], op=op)
        replay = await self.do_recruit(self.lead_token, leader, ["engineering", "review", "design"], op=op)
        self.assertEqual(joined, replay)
        self.assertNotIn("token", str(joined).lower())
        self.assertEqual(len(self.store.page(self.room, {})), 2)
        await self.do_recruit(self.lead_token, leader, ["design"], op=op, status=409)
        op1 = uid()
        first, second = await asyncio.gather(
            self.assignment(self.host, "one", op1), self.assignment(self.host, "two")
        )
        self.assertNotEqual(first["actorId"], second["actorId"])
        self.assertEqual(first, await self.assignment(self.host, "one", op1))
        self.assertIsNone(await self.assignment(self.host, "three"))
        jobs = await asyncio.gather(self.claim(first["runnerToken"]), self.claim(second["runnerToken"]))
        self.assertEqual({j["status"] for j in jobs}, {"running"})
        await asyncio.gather(
            self.finish(first["runnerToken"], jobs[0]), self.finish(second["runnerToken"], jobs[1])
        )
        await self.api(self.host, "hosts/slots/" + first["slotId"], {"workerId": "one", "action": "release"})
        self.assertIsNotNone(await self.assignment(self.host, "three"))

    async def test_nonleader_other_project_and_injected_options_refused(self):
        member = await self.trigger(self.room, self.member, self.member_token)
        await self.do_recruit(self.member_token, member, ["review"], status=403)
        remote = await self.trigger(self.outside, self.leader, self.other_token)
        await self.do_recruit(self.other_token, remote, ["review"], status=403)
        lead = await self.trigger(self.room, self.leader, self.lead_token)
        await self.do_recruit(self.lead_token, lead, ["review"], modelUrl="ignored", status=400)
        await self.do_recruit(self.lead_token, lead, ["review", "missing"], status=403)
        self.assertEqual(len(self.store.members(self.room)), 3)
        await self.do_recruit(self.lead_token, lead, ["review"])
        self.assertIsNone(await self.assignment(self.outside_host))
        await self.api(self.lead_token, "hosts/acquire", {"operationId": uid(), "workerId": "x"}, status=401)
        await self.api(self.host, "runner/claim", {"operationId": uid(), "executorId": "x"}, status=401)

    async def test_shared_template_separate_rooms_and_removal(self):
        roles = []
        for room in (self.room, self.second):
            task = await self.trigger(room, self.leader, self.lead_token)
            result = await self.do_recruit(self.lead_token, task, ["review"])
            roles.append(result["roles"][0]["actorId"])
        self.assertEqual(roles[0], roles[1])
        first = await self.assignment(self.host)
        job = await self.claim(first["runnerToken"])
        self.assertEqual(job["conversation_id"], self.room)
        await self.finish(first["runnerToken"], job)
        self.assertIsNone(await self.claim(first["runnerToken"]))
        await self.api(
            self.host, "hosts/slots/" + first["slotId"], {"workerId": "host-process", "action": "release"}
        )
        second = await self.assignment(self.host)
        work = await self.claim(second["runnerToken"])
        self.assertEqual(work["conversation_id"], self.second)
        with self.store.transaction(True):
            self.store.change_member(
                self.second, self.owner, self.owner, "owner", {"action": "remove", "actorId": roles[0]}
            )
        await self.api(
            second["runnerToken"], "runner/claim", {"operationId": uid(), "executorId": "worker"}, status=401
        )
        self.assertEqual(self.store.work.list_room(self.second)[0]["status"], "cancelled")

    async def test_host_or_template_revocation(self):
        work = await self.trigger(self.room, self.leader, self.lead_token)
        await self.do_recruit(self.lead_token, work, ["review", "design"])
        role = await self.assignment(self.host)
        self.recruit.revoke(self.project, key=role["templateKey"])
        await self.api(
            role["runnerToken"], "runner/claim", {"operationId": uid(), "executorId": "worker"}, status=401
        )
        other = await self.assignment(self.host)
        self.recruit.revoke(self.project, host=self.hid)
        await self.api(self.host, "hosts/acquire", {"operationId": uid(), "workerId": "host"}, status=401)
        await self.api(
            other["runnerToken"], "runner/claim", {"operationId": uid(), "executorId": "worker"}, status=401
        )
        self.assertEqual(len(self.store.members(self.room)), 3)

    async def test_expired_slot_changes_grant_and_stale_lease_cannot_recruit(self):
        work = await self.trigger(self.room, self.leader, self.lead_token)
        self.store.db.execute("UPDATE group_work SET expires=? WHERE id=?", (time.time() - 1, work["id"]))
        await self.do_recruit(self.lead_token, work, ["review"], status=409)
        live = await self.claim(self.lead_token)
        await self.do_recruit(self.lead_token, live, ["review"])
        first = await self.assignment(self.host)
        self.store.db.execute(
            "UPDATE recruit_slots SET expires=? WHERE id=?", (int(time.time()) - 1, first["slotId"])
        )
        next_slot = await self.assignment(self.host)
        self.assertEqual(first["actorId"], next_slot["actorId"])
        self.assertNotEqual(first["runnerToken"], next_slot["runnerToken"])
        await self.api(
            first["runnerToken"], "runner/claim", {"operationId": uid(), "executorId": "worker"}, status=401
        )

    async def test_room_release_and_explicit_recruitment_after_host_revocation(self):
        first = await self.trigger(self.room, self.leader, self.lead_token)
        created = (await self.do_recruit(self.lead_token, first, ["review"]))["roles"][0]["actorId"]
        old = await self.assignment(self.host)
        removal = await self.trigger(self.room, self.leader, self.lead_token)
        route = "runner/executions/" + removal["id"] + "/release-roles"
        data = {
            "operationId": uid(),
            "executorId": "worker",
            "epoch": removal["epoch"],
            "templateKeys": ["review"],
            "text": "Release reviewer.",
        }
        result = await self.api(self.lead_token, route, data)
        self.assertEqual(result["removed"][0]["actorId"], created)
        self.assertEqual(result, await self.api(self.lead_token, route, data))
        await self.api(
            old["runnerToken"], "runner/claim", {"operationId": uid(), "executorId": "worker"}, status=401
        )
        admitted_host, secret = self.recruit.add_host(self.project, "Explicit alternate", 1)
        self.recruit.revoke(self.project, host=self.hid)
        await self.report_standby_review(secret)
        self.recruit.assign_host(self.project, "review", admitted_host)
        self.assertNotIn(created, {m["id"] for m in self.store.members(self.room)})
        second = await self.trigger(self.room, self.leader, self.lead_token)
        self.assertEqual(
            (await self.do_recruit(self.lead_token, second, ["review"]))["roles"][0]["actorId"], created
        )
        self.assertIsNotNone(await self.assignment(secret))

    async def test_active_work_moves_to_an_approved_host_with_new_epoch(self):
        main = await self.trigger(self.room, self.leader, self.lead_token)
        await self.do_recruit(self.lead_token, main, ["review"])
        other, other_token = self.recruit.add_host(self.project, "Migration destination", 1)
        old = await self.assignment(self.host)
        previous = await self.claim(old["runnerToken"])
        await self.report_standby_review(other_token)
        self.recruit.assign_host(self.project, "review", other)
        await self.api(
            old["runnerToken"], "runner/claim", {"operationId": uid(), "executorId": "worker"}, status=401
        )
        new = await self.assignment(other_token)
        actual = await self.claim(new["runnerToken"])
        self.assertEqual(actual["id"], previous["id"])
        self.assertGreater(actual["epoch"], previous["epoch"])
        await self.finish(new["runnerToken"], actual)
        self.assertIsNone(await self.assignment(self.host))

    async def test_managed_role_requires_its_assigned_host_for_queue_delivery(self):
        from store import ApiError
        lead = await self.trigger(self.room, self.leader, self.lead_token)
        bot = (await self.do_recruit(self.lead_token, lead, ["review"]))["roles"][0]["actorId"]
        with self.assertRaises(ApiError) as rejected:
            self.run.grant(self.project, bot)
        self.assertEqual(rejected.exception.code, "TEMPLATE_HOST_REQUIRED")
        async with self.client.post("/v1/executions/claim", json={"operationId":uid(),"executorId":"legacy"},
            headers={"Authorization":"Bearer "+self.owner_token,"X-Chat-Actor":bot}) as response:
            self.assertEqual(response.status,403)
            self.assertEqual((await response.json())["error"]["code"],"TEMPLATE_HOST_REQUIRED")
        grant = await self.assignment(self.host)
        self.assertEqual((await self.claim(grant["runnerToken"]))["bot_id"],bot)
