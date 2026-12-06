"""Real HTTP and disk with synthetic roles. The file service requires POSIX ownership."""

import json
import os
import unittest

from delivery import config
from store import uid
import test_recruitment as existing


@unittest.skipUnless(
    os.name == "posix", "A private POSIX directory is required on the chat server"
)
class DeliveryTest(unittest.IsolatedAsyncioTestCase):
    peer = existing.RecruitmentTests
    bot = peer.bot
    new_room = peer.new_room
    api = peer.api
    claim = peer.claim
    trigger = peer.trigger
    assignment = peer.assignment
    do_recruit = peer.do_recruit
    finish = peer.finish

    async def asyncSetUp(self):
        await self.peer.asyncSetUp(self)
        self.root = self.path.parent / "objects"
        self.root.mkdir(mode=0o700)
        self.manifest = {
            "files": ["index.html", "review.md"],
            "roles": {
                "engineering": {
                    "read": ["index.html"],
                    "write": ["index.html"],
                    "check": False,
                },
                "review": {
                    "read": ["index.html", "review.md"],
                    "write": ["review.md"],
                    "check": True,
                },
            },
            "checks": [{"name": "Title", "file": "index.html", "contains": "Handoff"}],
        }
        with self.store.transaction(True):
            config(self.store.db, self.project, self.room, self.root, self.manifest)
        leader = await self.trigger(self.room, self.leader, self.lead_token)
        await self.do_recruit(self.lead_token, leader, ["engineering"])
        slot = await self.assignment(self.host)
        self.token = slot["runnerToken"]
        self.job = await self.claim(self.token)
        access, revision = self.store.access(self.room, self.job["bot_id"])
        if access != "tools":
            self.store.set_bot_access(self.room, self.owner, self.job["bot_id"], {
                "operationId": uid(), "actorId": self.job["bot_id"],
                "access": "tools", "expectedRevision": revision})
        self.route = "runner/executions/" + self.job["id"] + "/files"
        self.getter = "projects/" + self.project + "/rooms/" + self.room + "/delivery"
        _, self.reader = self.ctl.grant(self.project, "outside", "reader", 1)

    async def call(self, tool, args, *, status=200, op=None):
        return await self.api(
            self.token,
            self.route,
            {
                "operationId": op or uid(),
                "executorId": "worker",
                "epoch": self.job["epoch"],
                "tool": tool,
                "arguments": args,
            },
            status=status,
        )

    async def test_replay_conflict_export_and_scoped_read(self):
        value = {"name": "index.html", "previousSha256": None, "text": "Handoff"}
        op = uid()
        v = await self.call("write_file", value, op=op)
        self.assertEqual(v, await self.call("write_file", value, op=op))
        await self.call("write_file", {**value, "text": "new"}, op=op, status=409)
        await self.call("write_file", {**value, "text": "new"}, status=409)
        readop = uid()
        original = await self.call("read_file", {"name": "index.html"}, op=readop)
        changed = await self.call(
            "write_file", {**value, "previousSha256": v["sha256"], "text": "Handoff 2"}
        )
        self.assertEqual(
            original, await self.call("read_file", {"name": "index.html"}, op=readop)
        )
        data = await self.api(self.reader, self.getter)
        self.assertEqual(data["files"], [dict(changed, text="Handoff 2")])
        self.assertEqual(len(data["receipts"]), 3)
        older = await self.api(self.reader, self.getter + "/index.html/" + v["sha256"])
        self.assertEqual(older, original)
        await self.api(
            self.reader, self.getter + "/review.md/" + v["sha256"], status=404
        )
        self.assertEqual(
            (self.root / (v["sha256"] + "-index.html")).read_text(), "Handoff"
        )
        await self.api(
            self.reader, self.getter.replace(self.room, self.outside), status=404
        )
        await self.api(self.token, self.getter, status=401)
        await self.api(
            self.reader, self.getter.replace(self.room, self.second), status=404
        )

    async def test_role_stale_and_unknown_operations(self):
        await self.call(
            "write_file",
            {"name": "../secret", "text": "x", "previousSha256": None},
            status=403,
        )
        await self.call("read_file", {"name": "review.md"}, status=403)
        await self.call(
            "write_file",
            {"name": "review.md", "text": "x", "previousSha256": None},
            status=403,
        )
        await self.call("check_delivery", {}, status=403)
        await self.call("run_shell", {"command": "echo"}, status=400)
        await self.finish(self.token, self.job)
        await self.call("list_files", {}, status=409)

    async def test_disk_integrity_and_policy(self):
        v = await self.call(
            "write_file",
            {"name": "index.html", "text": "Handoff", "previousSha256": None},
        )
        (self.root / (v["sha256"] + "-index.html")).write_text("tampered")
        await self.call("read_file", {"name": "index.html"}, status=409)
        outside = self.root.parent / "other"
        outside.mkdir(mode=0o700)
        wrong = json.loads(json.dumps(self.manifest))
        wrong["roles"]["engineering"]["check"] = True
        wrong["checks"][0]["file"] = "review.md"
        with (
            self.assertRaisesRegex(Exception, "INVALID_FILE_POLICY"),
            self.store.transaction(True),
        ):
            config(self.store.db, self.project, self.second, outside, wrong)
