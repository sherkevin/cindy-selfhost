"""Operator views and recorded handover for approved recruitment hosts.

Two isolated synthetic host processes poll a loopback service; the operator
lists hosts/templates, inspects capacity and observation evidence, hands one
template to a standby host, retries, revokes and restarts. No physical
two-machine claim and no real credential.
"""
import asyncio
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from aiohttp import ClientSession
from aiohttp.test_utils import TestServer

from recruitment import OBSERVED_SECONDS, Recruitment
from runner_api import RunnerAPI
from server import build_app
from store import Store, uid
from supervisor import Supervisor

CHAT = Path(__file__).resolve().parent
HOST_DRIVER = CHAT.parent / "tests" / "synthetic_host.py"


class HostHandover(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "hosts.sqlite"
        self.store = Store(self.path)
        self.addCleanup(self.store.db.close)
        self.ctl = Supervisor(self.store)
        self.runners = RunnerAPI(self.store)
        self.recruit = Recruitment(self.store, self.runners, initialize=False)
        self.owner = self.store.create_user("Owner")
        with self.store.transaction(True):
            self.leader = self.store.register_bot(
                self.owner["actorId"],
                {"kind": "bot", "name": "Lead", "externalId": uid()},
            )["id"]
            self.project = self.ctl.create_project(
                self.owner["actorId"], "Hosts", [self.leader]
            )["projectId"]
            self.other_project = self.ctl.create_project(
                self.owner["actorId"], "Other", [self.leader]
            )["projectId"]
            self.room = self.room_for(self.project)
            self.other_room = self.room_for(self.other_project)
            self.recruit.limit(self.project, 2)
            self.recruit.limit(self.other_project, 1)
            self.host_a, self.token_a = self.recruit.add_host(self.project, "Host A", 1)
            self.host_b, self.token_b = self.recruit.add_host(self.project, "Host B", 1)
            self.other_host, self.other_token = self.recruit.add_host(
                self.other_project, "Other host", 1
            )
            for key, role in (
                ("engineering", "Implementation engineer"),
                ("review", "Review engineer"),
            ):
                self.recruit.add_template(self.project, key, role, self.host_a, "claude")
            self.recruit.add_template(
                self.other_project, "engineering", "Other engineer", self.other_host, "claude"
            )
            self.lead_token = self.runners.grant(self.project, self.leader)[1]
            self.other_lead_token = self.runners.grant(self.other_project, self.leader)[1]
        self.server = TestServer(build_app(self.path), host="127.0.0.1")
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.origin = str(self.server.make_url("/")).rstrip("/")

    def room_for(self, project):
        return self.ctl.create_room(
            self.ctl.project(project),
            {"name": "Room", "leaderId": self.leader, "memberIds": [self.leader]},
        )["roomId"]

    def post(self, room, text, mentions=()):
        with self.store.transaction(True):
            return self.store.post(
                room,
                self.owner["actorId"],
                {"content": [{"type": "text", "text": text}], "mentions": list(mentions)},
            )

    def cli(self, *args):
        completed = subprocess.run(
            [sys.executable, str(CHAT / "recruit_admin.py"), "--db", str(self.path), *args],
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(completed.stdout)

    async def runner(self, token, method, path, body=None):
        async with ClientSession() as session:
            async with session.request(
                method,
                self.origin + "/selfhost/v1/runner" + path,
                headers={"Authorization": "Bearer " + token},
                json=body,
            ) as response:
                return response.status, await response.json()

    async def do_recruit(self, room, leader_token, keys, text="Please work"):
        self.post(room, "Recruit", [self.leader])
        status, claim = await self.runner(
            leader_token, "POST", "/claim", {"executorId": "worker", "operationId": uid()}
        )
        self.assertEqual(status, 200)
        job = claim["execution"]
        self.assertIsNotNone(job)
        status, recruited = await self.runner(
            leader_token,
            "POST",
            "/executions/" + job["id"] + "/recruit",
            {
                "operationId": uid(),
                "executorId": "worker",
                "epoch": job["epoch"],
                "templateKeys": keys,
                "text": text,
            },
        )
        self.assertEqual(status, 200, recruited)
        return job, recruited

    async def host(self, token, worker, templates=(), action="acquire", slot=None, report=None, legacy=False):
        command = [
            sys.executable,
            str(HOST_DRIVER),
            "--url",
            self.origin + "/selfhost/v1/hosts",
            "--worker",
            worker,
            "--action",
            action,
        ]
        if templates:
            command += ["--templates", ",".join(templates)]
        if action == "acquire" and not legacy:
            roles = {"engineering": "Implementation engineer", "review": "Review engineer", "extra": "Extra engineer"}
            if token == self.other_token:
                roles["engineering"] = "Other engineer"
            report = report or {"maxWorkers": 1, "activeSlots": [],
                                "templates": {key: {"role": roles[key], "harness": "claude"} for key in templates}}
            command += ["--report", json.dumps(report)]
        if slot:
            command += ["--slot", slot]
        process = await asyncio.create_subprocess_exec(*command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        output, _ = await asyncio.wait_for(process.communicate((token+"\n").encode()), 30)
        return process.returncode, json.loads(output)

    async def test_operator_views_distinguish_states(self):
        hosts = {item["label"]: item for item in self.cli("list-hosts", self.project)["items"]}
        self.assertEqual(set(hosts), {"Host A", "Host B"})
        self.assertEqual(
            (hosts["Host A"]["credential"], hosts["Host A"]["used"], hosts["Host A"]["free"]),
            ("active", 0, 1),
        )
        self.assertIsNone(hosts["Host A"]["lastSeen"])
        self.assertFalse(hosts["Host A"]["observed"])
        self.assertEqual(hosts["Host A"]["templates"], ["engineering", "review"])
        self.assertEqual(hosts["Host B"]["templates"], [])
        templates = {item["key"]: item for item in self.cli("list-templates", self.project)["items"]}
        self.assertEqual(
            (
                templates["engineering"]["hostId"],
                templates["engineering"]["harness"],
                templates["engineering"]["enabled"],
            ),
            (self.host_a, "claude", True),
        )
        self.assertIsNone(templates["engineering"]["botId"])
        await self.do_recruit(self.room, self.lead_token, ["engineering"])
        code, acquired = await self.host(self.token_a, "host-a", ["engineering"])
        self.assertEqual(code, 0)
        self.assertEqual(acquired["assignment"]["templateKey"], "engineering")
        hosts = {item["label"]: item for item in self.cli("list-hosts", self.project)["items"]}
        self.assertEqual(
            (hosts["Host A"]["used"], hosts["Host A"]["free"], hosts["Host A"]["observed"]),
            (1, 0, True),
        )
        self.assertIsNotNone(hosts["Host A"]["lastSeen"])
        template = self.cli("show-template", self.project, "engineering")
        self.assertEqual((template["rooms"], template["occupied"]), ([self.room], 1))
        self.assertEqual(template["running"], 0)
        self.assertIsNotNone(template["botId"])
        # Revoked and expired credentials are distinct from active ones.
        self.cli("revoke-host", self.project, self.host_b)
        self.assertEqual(self.cli("show-host", self.project, self.host_b)["credential"], "revoked")
        with self.store.transaction(True):
            self.store.db.execute(
                "UPDATE recruit_hosts SET expires=? WHERE id=?", (int(time.time()) - 1, self.host_a)
            )
        self.assertEqual(self.cli("show-host", self.project, self.host_a)["credential"], "expired")
        serialized = json.dumps(self.cli("list-hosts", self.project))
        self.assertNotIn(self.token_a, serialized)
        self.assertNotIn("secret", serialized)

    async def test_full_capacity_and_target_lacks_template(self):
        await self.do_recruit(self.room, self.lead_token, ["engineering", "review"])
        (code_a, first), (code_b, second) = await asyncio.gather(
            self.host(self.token_a, "host-a", ["engineering", "review"]),
            self.host(self.token_b, "host-b", ["engineering", "review"]),
        )
        self.assertEqual((code_a, code_b), (0, 0))
        self.assertIsNotNone(first["assignment"])
        # Host B has no template configured, so it never receives the work.
        self.assertIsNone(second["assignment"])
        code, full = await self.host(self.token_a, "host-a-2", ["engineering", "review"])
        self.assertEqual(code, 0)
        self.assertIsNone(full["assignment"])

    async def test_handover_retry_revoke_restart_and_other_project(self):
        await self.do_recruit(self.room, self.lead_token, ["engineering"])
        code, acquired = await self.host(self.token_a, "host-a", ["engineering"])
        self.assertEqual(code, 0)
        slot = acquired["assignment"]
        status, claimed = await self.runner(
            slot["runnerToken"],
            "POST",
            "/claim",
            {"executorId": "host-a", "operationId": uid()},
        )
        self.assertEqual(status, 200)
        execution = claimed["execution"]
        self.assertIsNotNone(execution)
        # The other project keeps operating through its own host and template.
        await self.do_recruit(self.other_room, self.other_lead_token, ["engineering"])
        code, other = await self.host(self.other_token, "other-host", ["engineering"])
        self.assertEqual(code, 0)
        self.assertEqual(other["assignment"]["roomId"], self.other_room)
        # Normal operator preflight: the standby reports the local template it can run.
        code, preflight = await self.host(self.token_b, "host-b-preflight", ["engineering"])
        self.assertEqual(code, 0)
        self.assertIsNone(preflight["assignment"])
        check = self.cli("check-handover", self.project, "engineering", self.host_b)
        self.assertTrue(check["ready"])
        self.assertEqual(check["offeredTemplates"], ["engineering"])
        self.assertEqual((check["used"], check["free"]), (0, 1))
        # Normal recorded handover and idempotent retry.
        handover = self.cli("assign-host", self.project, "engineering", self.host_b)
        self.assertEqual(
            (handover["changed"], handover["fromHost"], handover["toHost"]),
            (True, self.host_a, self.host_b),
        )
        self.assertEqual(handover["retiredSlots"], 1)
        self.assertGreaterEqual(handover["expiredWork"], 1)
        retry = self.cli("assign-host", self.project, "engineering", self.host_b)
        self.assertFalse(retry["changed"])
        # The old slot credential is retired; the old runner cannot read or settle.
        status, denied = await self.runner(
            slot["runnerToken"],
            "GET",
            "/executions/" + execution["id"] + "/context?executorId=host-a&epoch=" + str(execution["epoch"]),
        )
        self.assertEqual(status, 401)
        self.assertEqual(denied["error"]["code"], "INVALID_RUNNER_TOKEN")
        # Host A no longer receives the moved template; Host B does, in the issued room.
        code, a_again = await self.host(self.token_a, "host-a-2", ["engineering"])
        self.assertEqual(code, 0)
        self.assertIsNone(a_again["assignment"])
        code, b = await self.host(self.token_b, "host-b", ["engineering"])
        self.assertEqual(code, 0)
        self.assertEqual(b["assignment"]["roomId"], self.room)
        events = self.cli("list-host-events", self.project, "--key", "engineering")["items"]
        self.assertEqual(
            [(event["fromHost"], event["toHost"]) for event in events],
            [(self.host_a, self.host_b)],
        )
        # The other project still operates after the handover: free its slot and acquire again.
        await self.host(
            self.other_token, "other-host", action="release", slot=other["assignment"]["slotId"]
        )
        code, other_again = await self.host(self.other_token, "other-host-2", ["engineering"])
        self.assertEqual(code, 0)
        self.assertEqual(other_again["assignment"]["roomId"], self.other_room)
        # Revocation disables the template and ends the host credential.
        self.cli("revoke-host", self.project, self.host_b)
        self.assertFalse(self.cli("show-template", self.project, "engineering")["enabled"])
        self.assertEqual(self.cli("show-host", self.project, self.host_b)["credential"], "revoked")
        code, revoked = await self.host(self.token_b, "host-b-2", ["engineering"])
        self.assertEqual(code, 1)
        self.assertEqual(revoked["error"]["code"], "INVALID_HOST_TOKEN")
        # A service restart keeps the recorded state.
        restarted = Store(self.path)
        try:
            api = Recruitment(restarted, RunnerAPI(restarted), initialize=False)
            self.assertEqual(api.host(self.project, self.host_b)["credential"], "revoked")
            self.assertFalse(api.template(self.project, "engineering")["enabled"])
            self.assertEqual(len(api.host_events(self.project)["items"]), 1)
        finally:
            restarted.db.close()


    def cli_status(self, *args):
        completed = subprocess.run(
            [sys.executable, str(CHAT / "recruit_admin.py"), "--db", str(self.path), *args],
            capture_output=True,
            text=True,
        )
        return completed.returncode, completed.stdout, completed.stderr

    async def test_delayed_replay_keeps_most_recent_host(self):
        await self.do_recruit(self.room, self.lead_token, ["engineering"])
        await self.host(self.token_a, "host-a", ["engineering"])
        await self.host(self.token_b, "host-b", ["engineering"])
        first = self.cli(
            "assign-host", self.project, "engineering", self.host_b, "--operation-id", "move-1"
        )
        self.assertTrue(first["changed"])
        repeat = self.cli(
            "assign-host", self.project, "engineering", self.host_b, "--operation-id", "move-1"
        )
        self.assertFalse(repeat["changed"])
        newer = self.cli(
            "assign-host", self.project, "engineering", self.host_a, "--operation-id", "move-2"
        )
        self.assertTrue(newer["changed"])
        # A late replay of the first request must not undo the newer decision.
        delayed = self.cli(
            "assign-host", self.project, "engineering", self.host_b, "--operation-id", "move-1"
        )
        self.assertFalse(delayed["changed"])
        self.assertTrue(delayed["replayed"])
        self.assertEqual(self.cli("show-template", self.project, "engineering")["hostId"], self.host_a)
        events = self.cli("list-host-events", self.project, "--key", "engineering")["items"]
        self.assertEqual(len(events), 2)
        self.assertEqual(
            [(event["fromHost"], event["toHost"]) for event in events],
            [(self.host_a, self.host_b), (self.host_b, self.host_a)],
        )

    async def test_replay_after_disable_and_explicit_reenable(self):
        await self.do_recruit(self.room, self.lead_token, ["engineering"])
        await self.host(self.token_b, "host-b", ["engineering"])
        self.assertTrue(
            self.cli(
                "assign-host", self.project, "engineering", self.host_b, "--operation-id", "move-1"
            )["changed"]
        )
        self.cli("disable-template", self.project, "engineering")
        self.assertFalse(self.cli("show-template", self.project, "engineering")["enabled"])
        # Replaying the old handover keeps the later disable.
        replay = self.cli(
            "assign-host", self.project, "engineering", self.host_b, "--operation-id", "move-1"
        )
        self.assertFalse(replay["changed"])
        self.assertFalse(self.cli("show-template", self.project, "engineering")["enabled"])
        # A new explicit operation re-enables the role and restores its room membership.
        enabled = self.cli(
            "assign-host", self.project, "engineering", self.host_b, "--operation-id", "enable-1"
        )
        self.assertTrue(enabled["changed"])
        template = self.cli("show-template", self.project, "engineering")
        self.assertTrue(template["enabled"])
        self.assertEqual(template["hostId"], self.host_b)
        # A re-enabled role needs a fresh turn; the disabled sweep cancelled the old one.
        await self.do_recruit(self.room, self.lead_token, ["engineering"])
        code, acquired = await self.host(self.token_b, "host-b-2", ["engineering"])
        self.assertEqual(code, 0)
        self.assertEqual(acquired["assignment"]["roomId"], self.room)

    async def test_standby_without_matching_report_is_refused(self):
        await self.do_recruit(self.room, self.lead_token, ["engineering"])
        code, acquired = await self.host(self.token_a, "host-a", ["engineering"])
        self.assertEqual(code, 0)
        status, claim = await self.runner(
            acquired["assignment"]["runnerToken"],
            "POST",
            "/claim",
            {"executorId": "host-a", "operationId": uid()},
        )
        self.assertEqual(status, 200)
        execution = claim["execution"]
        # Host B reports only review; engineering cannot be moved onto it.
        await self.host(self.token_b, "host-b", ["review"])
        status_code, _out, errors = self.cli_status(
            "assign-host", self.project, "engineering", self.host_b
        )
        self.assertNotEqual(status_code, 0)
        self.assertIn("STANDBY_CAPABILITY_UNVERIFIED", errors)
        # The original work is retained: Host A still holds and can read its execution.
        self.assertEqual(self.cli("show-template", self.project, "engineering")["hostId"], self.host_a)
        status, context = await self.runner(
            acquired["assignment"]["runnerToken"],
            "GET",
            "/executions/" + execution["id"] + "/context?executorId=host-a&epoch=" + str(execution["epoch"]),
        )
        self.assertEqual(status, 200)
        self.assertEqual(context["room"]["id"], self.room)
        # Host B, which only offered review, cannot acquire engineering.
        code, empty = await self.host(self.token_b, "host-b-2", ["engineering"])
        self.assertEqual(code, 0)
        self.assertIsNone(empty["assignment"])

    async def test_full_standby_keeps_original_work(self):
        with self.store.transaction(True):
            self.recruit.add_template(
                self.project, "extra", "Extra engineer", self.host_b, "claude"
            )
        await self.do_recruit(self.room, self.lead_token, ["extra"])
        code, extra = await self.host(self.token_b, "host-b", ["extra", "engineering"])
        self.assertEqual(code, 0)
        self.assertIsNotNone(extra["assignment"])  # B uses its only slot
        await self.do_recruit(self.room, self.lead_token, ["engineering"])
        code, engineering = await self.host(self.token_a, "host-a", ["engineering"])
        self.assertEqual(code, 0)
        self.assertIsNotNone(engineering["assignment"])
        status_code, _out, errors = self.cli_status(
            "assign-host", self.project, "engineering", self.host_b
        )
        self.assertNotEqual(status_code, 0)
        self.assertIn("HOST_AT_CAPACITY", errors)
        self.assertEqual(self.cli("show-template", self.project, "engineering")["hostId"], self.host_a)

    async def test_reports_guard_running_work_until_standby_can_execute(self):
        await self.do_recruit(self.room, self.lead_token, ["engineering"])
        _, first = await self.host(self.token_a, "primary", ["engineering"])
        runner = first["assignment"]["runnerToken"]
        status, claimed = await self.runner(runner, "POST", "/claim", {"executorId": "primary", "operationId": uid()})
        self.assertEqual(status, 200)
        job = claimed["execution"]
        def age():
            with self.store.transaction(True):
                self.store.db.execute("UPDATE recruit_hosts SET last_seen=? WHERE id=?",
                                      (int(time.time()) - OBSERVED_SECONDS - 1, self.host_b))
        def reject(reason, state):
            result = self.cli("check-handover", self.project, "engineering", self.host_b, "--from-host", self.host_a)
            self.assertEqual((result["ready"], result["reason"], result["reportState"]), (False, reason, state))
            code, _, err = self.cli_status("assign-host", self.project, "engineering", self.host_b, "--from-host", self.host_a)
            self.assertNotEqual(code, 0)
            self.assertIn(reason, err)
        reject("STANDBY_REPORT_MISSING", "missing")
        await self.host(self.token_b, "legacy", ["engineering"], legacy=True)
        reject("STANDBY_CAPABILITY_UNVERIFIED", "legacy")
        await self.host(self.token_b, "review-only", ["review"])
        reject("STANDBY_CAPABILITY_UNVERIFIED", "current")
        age()
        reject("STANDBY_REPORT_STALE", "stale")
        for role, harness in [("Implementation engineer", "codex"), ("Different role", "claude")]:
            await self.host(self.token_b, "standby", ["engineering"], report={
                "maxWorkers": 1, "activeSlots": [], "templates": {"engineering": {"role": role, "harness": harness}}})
            reject("STANDBY_CAPABILITY_UNVERIFIED", "current")
        caps = {"maxWorkers": 1, "activeSlots": ["local-in-flight"],
                "templates": {"engineering": {"role": "Implementation engineer", "harness": "claude"}}}
        await self.host(self.token_b, "busy", ["engineering"], report=caps)
        reject("HOST_AT_CAPACITY", "current")
        await self.host(self.token_b, "ready", ["engineering"])
        age()
        reject("STANDBY_REPORT_STALE", "stale")
        await self.host(self.token_b, "ready-again", ["engineering"])
        check = self.cli("check-handover", self.project, "engineering", self.host_b, "--from-host", self.host_b)
        self.assertEqual(check["reason"], "SOURCE_HOST_CHANGED")
        check = self.cli("check-handover", self.project, "engineering", self.host_b, "--from-host", self.host_a)
        self.assertTrue(check["ready"])
        self.assertEqual((check["available"], check["reportedMaxWorkers"], check["reportedBusy"]), (1, 1, 0))
        self.assertEqual(self.cli("list-host-events", self.project)["items"], [])
        status, _ = await self.runner(runner, "POST", "/executions/" + job["id"], {
            "executorId": "primary", "operationId": uid(), "epoch": job["epoch"], "action": "complete",
            "content": [{"type": "text", "text": "Original host completed the work"}]})
        self.assertEqual(status, 200)

    async def test_two_roles_complete_in_separate_rooms_after_restart(self):
        with self.store.transaction(True):
            second = self.room_for(self.project)
        await self.do_recruit(self.room, self.lead_token, ["engineering"])
        await self.host(self.token_b, "check", ["engineering"])
        move = self.cli("assign-host", self.project, "engineering", self.host_b,
                        "--from-host", self.host_a, "--operation-id", "approved-1")
        self.assertTrue(move["changed"])
        await self.server.close()
        self.server = TestServer(build_app(self.path), host="127.0.0.1")
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.origin = str(self.server.make_url("/")).rstrip("/")
        replay = self.cli("assign-host", self.project, "engineering", self.host_b,
                          "--from-host", self.host_a, "--operation-id", "approved-1")
        self.assertTrue(replay["replayed"])
        await self.do_recruit(second, self.lead_token, ["review"])
        for token, key, room in [(self.token_a,"review",second),(self.token_b,"engineering",self.room)]:
            code, slot = await self.host(token, key, [key])
            self.assertEqual((code,slot["assignment"]["roomId"]), (0,room))
            grant = slot["assignment"]["runnerToken"]
            status, result = await self.runner(grant, "POST", "/claim", {"executorId":key, "operationId":uid()})
            job = result["execution"]
            self.assertEqual(status, 200)
            status, _ = await self.runner(grant, "POST", "/executions/" + job["id"], {
                "executorId":key,"operationId":uid(),"epoch":job["epoch"],"action":"complete",
                "content":[{"type":"text","text":"Completed "+key}]})
            self.assertEqual(status, 200)
        events = self.cli("list-host-events", self.project)["items"]
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0]["operator"])

    async def test_native_host_reports_local_limits_and_legacy_event_replays(self):
        folder = self.path.parent
        role, config, token = (folder / name for name in ("local-role.json", "host.json", "token"))
        role.write_text(json.dumps({"harness":"codex","role":"Local project reviewer"}))
        config.write_text(json.dumps({"base_url":self.origin,"max_workers":2,"templates":{"engineering":str(role)}}))
        token.write_text(self.token_b)
        for path in (role, config, token):
            path.chmod(0o600)
        process = await asyncio.create_subprocess_exec(
            sys.executable, str(CHAT.parent/"runner"/"template_host.py"), "--once", "--config", str(config),
            "--state", str(folder/"host-state"), "--token-file", str(token),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        output, error = await asyncio.wait_for(process.communicate(), 30)
        self.assertEqual(process.returncode, 0, error.decode())
        self.assertEqual(json.loads(output)["status"], "idle")
        host = self.cli("show-host", self.project, self.host_b)
        self.assertEqual((host["slots"],host["reportedMaxWorkers"],host["available"]), (1,2,1))
        self.assertEqual(host["reportedTemplates"],{"engineering":{"harness":"codex","role":"Local project reviewer"}})
        self.assertEqual(self.cli("check-handover",self.project,"engineering",self.host_b)["reason"],
                         "STANDBY_CAPABILITY_UNVERIFIED")
        with self.store.transaction(True):
            self.store.db.execute(
                """INSERT INTO recruit_host_events(id,project,template,from_host,to_host,created)
                   VALUES(?,?,?,?,?,?)""", (uid(),self.project,"engineering",self.host_a,self.host_b,0))
        replay = self.cli("assign-host",self.project,"engineering",self.host_b)
        self.assertTrue(replay["replayed"])
        self.assertFalse(replay["changed"])
        self.assertEqual(self.cli("show-template",self.project,"engineering")["hostId"], self.host_a)

    async def test_concurrent_duplicate_handover_settles_once(self):
        await self.do_recruit(self.room, self.lead_token, ["engineering"])
        await self.host(self.token_b, "host-b", ["engineering"])
        command = [
            sys.executable,
            str(CHAT / "recruit_admin.py"),
            "--db",
            str(self.path),
            "assign-host",
            self.project,
            "engineering",
            self.host_b,
            "--operation-id",
            "move-1",
        ]
        first = await asyncio.create_subprocess_exec(
            *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        second = await asyncio.create_subprocess_exec(
            *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        outputs = await asyncio.gather(first.communicate(), second.communicate())
        self.assertEqual((first.returncode, second.returncode), (0, 0))
        results = [json.loads(output[0]) for output in outputs]
        self.assertEqual(sorted(result["changed"] for result in results), [False, True])
        events = self.cli("list-host-events", self.project, "--key", "engineering")["items"]
        self.assertEqual(len(events), 1)


if __name__ == "__main__":
    unittest.main()
