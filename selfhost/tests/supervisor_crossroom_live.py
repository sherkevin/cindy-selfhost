#!/usr/bin/env python3
"""C08 acceptance over a real TCP socket for the out-of-room project API.

The in-process variant (supervisor_crossroom.py) proves the rules but never
opens a socket. This variant starts the real service on 127.0.0.1 at an
operating-system assigned port and drives it with an ordinary HTTP client, so
every assertion below is made against bytes that crossed a TCP connection.

    PYTHONPATH=/media/data3/dengkw/projects/cindy-selfhost-work/verify/aindy-integration-20261201/deps \
      /media/data3/dengkw/projects/cindy-selfhost-work/verify/venv/bin/python \
      selfhost/tests/supervisor_crossroom_live.py

Exit code 0 means all eight criteria passed. Anything else means the run
failed and the log beside this script holds the first failure verbatim.

  C1  The manager credential is not a group member. Two groups G1/G2 are
      created with the same bot as leader.
  C2  One dispatch per group. Task ids, messages and executions never cross.
  C3  Project A's credential against project B's room returns 403 or 404.
  C4  A reader credential and a reviewer credential both get 403 on POST /rooms.
  C5  Replaying one operationId creates one room; the same id with a changed
      payload returns 409.
  C6  The script exits 0 and writes its log to disk.
  C7  Every request reached a real listener: the server-side local socket is
      127.0.0.1 on the port the site reported, above zero, and the peer is a
      real loopback client socket.
  C8  A deliberately wrong credential on the same endpoints is refused with
      401 or 403 while the good credential still succeeds.

No product file is modified. No dependency is installed.
"""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve()
CHAT = HERE.parents[1] / "chat"
if not (CHAT / "server.py").is_file():
    sys.exit("cannot find %s" % (CHAT / "server.py"))
sys.path.insert(0, str(CHAT))

from aiohttp import ClientSession, web  # noqa: E402

from server import build_app  # noqa: E402
from store import Store, uid  # noqa: E402
from supervisor import Supervisor  # noqa: E402

LOG = HERE.with_name("supervisor_crossroom_live-%s.log" % time.strftime("%Y%m%d"))
RECORDS = []
PEERS = []
# Counted across every test, so the totals cannot be satisfied by one instance.
TOTAL = {"issued": 0, "observed": 0}


def log(line):
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), line))


def record(criterion, ok, detail):
    RECORDS.append({"criterion": criterion, "ok": ok, "detail": detail})
    log("%s %s :: %s" % (criterion, "PASS" if ok else "FAIL", detail))


def spoken(item):
    """Flatten a stored message body into the text a member would read."""
    parts = item.get("content") or []
    return " ".join(part.get("text") or "" for part in parts
                    if isinstance(part, dict) and part.get("type") == "text")


class LiveCrossRoom(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "crossroom-live.sqlite"
        self.store = Store(self.path)
        self.addCleanup(self.store.db.close)
        self.ctrl = Supervisor(self.store)

        owner = self.store.create_user("Chat account")
        self.owner_id = owner["actorId"]
        self.owner_token = owner["token"]

        with self.store.transaction(True):
            self.bots = [
                self.store.register_bot(self.owner_id, {"kind": "bot", "externalId": role, "name": role})["id"]
                for role in ("Codex leader", "Reviewer")
            ]
            self.pid = self.ctrl.create_project(self.owner_id, "Engineering", self.bots)["projectId"]
            self.other_pid = self.ctrl.create_project(self.owner_id, "Support", self.bots)["projectId"]
            self.manager_grant, self.manager = self.ctrl.grant(self.pid, "Cloud project lead", "manager", 1)
            self.other_manager_grant, self.other_manager = self.ctrl.grant(self.other_pid, "Support lead", "manager", 1)
            self.reader_grant, self.reader = self.ctrl.grant(self.pid, "Observer", "reader", 1)
            self.reviewer_grant, self.reviewer = self.ctrl.grant(self.pid, "External auditor", "reviewer", 1)

        self.base = "/selfhost/v1/projects/" + self.pid
        self.other_base = "/selfhost/v1/projects/" + self.other_pid

        # A real listener on 127.0.0.1, port chosen by the operating system.
        self.app = build_app(self.path)
        self.observed = []

        async def observe(request, response):
            transport = request.transport
            local = transport.get_extra_info("sockname") if transport else None
            peer = transport.get_extra_info("peername") if transport else None
            row = {"path": request.path, "method": request.method, "local": local, "peer": peer}
            self.observed.append(row)
            TOTAL["observed"] += 1
            PEERS.append(dict(row, port=self.port))

        self.app.on_response_prepare.append(observe)
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await self.site.start()
        self.addAsyncCleanup(self.runner.cleanup)
        self.port = self.site._server.sockets[0].getsockname()[1]
        self.root = "http://127.0.0.1:%d" % self.port
        self.issued = 0
        self.session = ClientSession()
        self.addAsyncCleanup(self.session.close)

    async def call(self, method, path, token, body=None, status=200, headers=None, auth=True):
        opts = dict(headers or {})
        if auth:
            opts["Authorization"] = "Bearer " + token
        self.issued += 1
        TOTAL["issued"] += 1
        async with self.session.request(method, self.root + path, headers=opts, json=body) as response:
            raw = await response.text()
            self.assertEqual(response.status, status, "%s %s -> %s %s" % (method, path, response.status, raw))
            return json.loads(raw) if raw else {}

    async def make_room(self, name, base=None, manager=None, members=None, leader=None, operation_id=None):
        members = members or self.bots
        body = {"operationId": operation_id or uid(), "name": name,
                "memberIds": members, "leaderId": leader or members[0]}
        return await self.call("POST", (base or self.base) + "/rooms", manager or self.manager, body)

    async def dispatch(self, room, target, text):
        body = {"operationId": uid(), "targetId": target, "text": text}
        return await self.call("POST", self.base + "/rooms/" + room + "/tasks", self.manager, body)

    # C1 -------------------------------------------------------------------
    async def test_1_manager_is_not_a_member(self):
        g1 = (await self.make_room("G1 live"))["roomId"]
        g2 = (await self.make_room("G2 live"))["roomId"]
        self.assertNotEqual(g1, g2, "two groups must be distinct")

        first = await self.call("GET", self.base + "/rooms/" + g1, self.manager)
        second = await self.call("GET", self.base + "/rooms/" + g2, self.manager)
        self.assertEqual(first["leaderId"], self.bots[0], "G1 leader")
        self.assertEqual(second["leaderId"], self.bots[0], "G2 leader")

        member_ids = {member["id"] for member in first["members"]}
        member_names = {member["name"] for member in first["members"]}
        self.assertEqual(member_ids, {self.owner_id, *self.bots}, "members are the chat owner and approved bots")
        self.assertNotIn(self.manager_grant["grantId"], member_ids, "manager credential must not be a member")
        self.assertNotIn("Cloud project lead", member_names)

        # The manager holds no chat login, so it cannot log in at all.
        await self.call("GET", "/v1/me", self.manager, status=401)
        # And it cannot borrow a chat actor to appear as one.
        await self.call("POST", self.base + "/rooms", self.manager,
                        {"operationId": uid(), "name": "spoof", "memberIds": self.bots, "leaderId": self.bots[0]},
                        status=403, headers={"X-Chat-Actor": self.bots[0]})

        record("C1", True, "G1=%s G2=%s shared leader=%s; members=%d, manager absent; /v1/me=401; actor spoof=403"
               % (g1[:8], g2[:8], self.bots[0][:8], len(member_ids)))

    # C2 -------------------------------------------------------------------
    async def test_2_dispatches_do_not_cross(self):
        g1 = (await self.make_room("G1 dispatch"))["roomId"]
        g2 = (await self.make_room("G2 dispatch"))["roomId"]
        marker1, marker2 = "G1-" + uid()[:8], "G2-" + uid()[:8]

        one = await self.dispatch(g1, self.bots[0], "Plan G1 work " + marker1)
        two = await self.dispatch(g2, self.bots[1], "Review G2 work " + marker2)
        self.assertNotEqual(one["taskId"], two["taskId"], "task ids must differ")
        self.assertIsNotNone(one["executionId"])
        self.assertIsNotNone(two["executionId"])
        self.assertNotEqual(one["executionId"], two["executionId"], "execution ids must differ")

        chat1 = (await self.call("GET", self.base + "/rooms/" + g1 + "/messages", self.manager))["items"]
        chat2 = (await self.call("GET", self.base + "/rooms/" + g2 + "/messages", self.manager))["items"]
        self.assertEqual(len(chat1), 1, "G1 holds exactly its own dispatch")
        self.assertEqual(len(chat2), 1, "G2 holds exactly its own dispatch")
        self.assertIn(marker1, spoken(chat1[0]))
        self.assertNotIn(marker2, spoken(chat1[0]), "G2 text must not appear in G1")
        self.assertIn(marker2, spoken(chat2[0]))
        self.assertNotIn(marker1, spoken(chat2[0]), "G1 text must not appear in G2")

        runs1 = (await self.call("GET", self.base + "/rooms/" + g1 + "/executions", self.manager))["items"]
        runs2 = (await self.call("GET", self.base + "/rooms/" + g2 + "/executions", self.manager))["items"]
        self.assertEqual([row["id"] for row in runs1], [one["executionId"]], "G1 lists only its execution")
        self.assertEqual([row["id"] for row in runs2], [two["executionId"]], "G2 lists only its execution")

        await self.call("GET", self.base + "/rooms/" + g1 + "/tasks/" + two["taskId"], self.manager, status=404)
        await self.call("GET", self.base + "/rooms/" + g2 + "/tasks/" + one["taskId"], self.manager, status=404)

        record("C2", True, "tasks=%s/%s executions=%s/%s messages 1/1, no shared text, cross-lookup 404/404"
               % (one["taskId"][:8], two["taskId"][:8], one["executionId"][:8], two["executionId"][:8]))

    # C3 -------------------------------------------------------------------
    async def test_3_project_boundary(self):
        other_room = (await self.make_room("Support room", base=self.other_base, manager=self.other_manager))["roomId"]
        mine = (await self.make_room("Engineering room"))["roomId"]

        wrong_prefix = await self.call("GET", self.other_base + "/rooms", self.manager, status=404)
        self.assertEqual(wrong_prefix["error"]["code"], "PROJECT_NOT_FOUND", "credential is scoped to one project")
        wrong_room = await self.call("GET", self.base + "/rooms/" + other_room, self.manager, status=404)
        self.assertEqual(wrong_room["error"]["code"], "ROOM_NOT_FOUND", "a foreign room is not mapped here")
        await self.call("GET", self.other_base + "/rooms/" + mine, self.other_manager, status=404)
        await self.call("GET", self.other_base + "/rooms/" + other_room, self.reader, status=404)

        listed = (await self.call("GET", self.base + "/rooms", self.manager))["items"]
        self.assertEqual([row["roomId"] for row in listed], [mine], "own catalog holds exactly its own room")
        info = await self.call("GET", self.other_base + "/rooms/" + other_room, self.other_manager)
        self.assertEqual(info["leaderId"], self.bots[0])

        record("C3", True, "cross-prefix 404, cross-room 404 both ways, catalog scoped to 1 room, reader cross 404")

    # C4 -------------------------------------------------------------------
    async def test_4_write_permission_by_role(self):
        def body():
            return {"operationId": uid(), "name": "denied", "memberIds": self.bots, "leaderId": self.bots[0]}

        reader_denied = await self.call("POST", self.base + "/rooms", self.reader, body(), status=403)
        reviewer_denied = await self.call("POST", self.base + "/rooms", self.reviewer, body(), status=403)
        self.assertEqual(reader_denied["error"]["code"], "NOT_AUTHORIZED")
        self.assertEqual(reviewer_denied["error"]["code"], "NOT_AUTHORIZED")

        made = await self.call("POST", self.base + "/rooms", self.manager, body())
        self.assertTrue(made.get("roomId"), "the manager can create, so the 403s above are about the role")
        await self.call("GET", self.base + "/rooms", self.reader)
        await self.call("GET", self.base + "/rooms", self.reviewer)

        record("C4", True, "reader POST /rooms=403, reviewer POST /rooms=403, manager POST /rooms=200, reads=200")

    # C5 -------------------------------------------------------------------
    async def test_5_room_creation_is_idempotent(self):
        before = len((await self.call("GET", self.base + "/rooms?limit=100", self.manager))["items"])
        operation = uid()
        first = await self.make_room("Idempotent", operation_id=operation)
        replay = await self.make_room("Idempotent", operation_id=operation)
        self.assertEqual(first["roomId"], replay["roomId"], "a replay returns the same room")

        after = (await self.call("GET", self.base + "/rooms?limit=100", self.manager))["items"]
        self.assertEqual(len(after), before + 1, "a replay must not create a second room")
        self.assertEqual([row["roomId"] for row in after].count(first["roomId"]), 1)

        changed = await self.call("POST", self.base + "/rooms", self.manager,
                                  {"operationId": operation, "name": "Different",
                                   "memberIds": self.bots, "leaderId": self.bots[0]}, status=409)
        self.assertEqual(changed["error"]["code"], "OPERATION_CONFLICT")
        final = (await self.call("GET", self.base + "/rooms?limit=100", self.manager))["items"]
        self.assertEqual(len(final), before + 1, "a rejected change must not create a room either")

        record("C5", True, "replay same room %s, rooms %d->%d, changed payload 409 OPERATION_CONFLICT, still %d"
               % (first["roomId"][:8], before, len(after), len(final)))

    # C8 -------------------------------------------------------------------
    async def test_6_wrong_credential_is_refused(self):
        room = (await self.make_room("Live control room"))["roomId"]
        pointer = self.base + "/rooms/" + room

        # The same endpoints, once with the good credential and once without it.
        await self.call("GET", self.base + "/rooms", self.manager)
        forged = await self.call("GET", self.base + "/rooms", "", auth=False, status=401)
        self.assertEqual(forged["error"]["code"], "INVALID_CREDENTIAL")
        bogus = await self.call("GET", self.base + "/rooms", "scp_" + "0" * 64, status=401)
        self.assertEqual(bogus["error"]["code"], "INVALID_CREDENTIAL")
        # A real chat credential that was never enrolled as a login session is
        # still not a project principal.
        not_a_principal = await self.call("GET", pointer, self.owner_token, status=401)
        self.assertEqual(not_a_principal["error"]["code"], "INVALID_CREDENTIAL")

        await self.call("GET", pointer, self.manager)
        forged_post = await self.call("POST", self.base + "/rooms", "scp_" + "0" * 64,
                                      {"operationId": uid(), "name": "forged", "memberIds": self.bots,
                                       "leaderId": self.bots[0]}, status=401)
        self.assertEqual(forged_post["error"]["code"], "INVALID_CREDENTIAL")

        listed = (await self.call("GET", self.base + "/rooms", self.manager))["items"]
        self.assertEqual([row["roomId"] for row in listed], [room], "no forged room was created")

        record("C8", True, "no header=401 INVALID_CREDENTIAL, scp_00000000=401, unblessed chat credential=401, "
                           "forged POST /rooms=401, same endpoints with the good credential=200, rooms unchanged")

    # C7 -------------------------------------------------------------------
    async def test_7_every_request_crossed_a_real_socket(self):
        # Runs last so the assertion covers the traffic of every criterion above.
        self.assertGreater(self.port, 0, "the site must report a real port")
        self.assertTrue(PEERS, "no request was observed at all")
        bad = []
        for row in PEERS:
            local, peer = row["local"], row["peer"]
            if not (local and peer):
                bad.append(("missing transport", row["path"]))
                continue
            if local[0] != "127.0.0.1" or local[1] != row["port"]:
                bad.append(("unexpected local socket %r" % (local,), row["path"]))
            if peer[0] != "127.0.0.1" or peer[1] <= 0:
                bad.append(("unexpected peer %r" % (peer,), row["path"]))
        self.assertEqual(bad, [], "every request must arrive on 127.0.0.1:%d from a loopback peer" % self.port)
        self.assertGreater(len({row["peer"] for row in PEERS}), 0)
        self.assertGreater(TOTAL["issued"], 0, "the run must have issued requests")
        self.assertEqual(TOTAL["observed"], TOTAL["issued"],
                         "every request issued in this run was observed arriving at a listener")

        sockets = sorted({row["peer"] for row in PEERS})
        record("C7", True, "port=%d > 0; %d requests observed on %d listeners, all local=127.0.0.1:<port>, "
                           "all peer hosts=127.0.0.1 with port>0, %d distinct client sockets, observed==issued (%d)"
               % (self.port, len(PEERS), len({row["port"] for row in PEERS}), len(sockets), TOTAL["issued"]))


def run():
    LOG.parent.mkdir(parents=True, exist_ok=True)
    LOG.write_text("", encoding="utf-8")
    log("python %s, aiohttp over real TCP on 127.0.0.1 (ephemeral port)" % sys.version.split()[0])
    log("chat dir %s" % CHAT)
    started = time.time()

    suite = unittest.TestLoader().loadTestsFromTestCase(LiveCrossRoom)
    result = unittest.TestResult()
    suite.run(result)
    failures = list(result.failures) + list(result.errors)

    expected = {"C1", "C2", "C3", "C4", "C5", "C7", "C8"}
    passed = {row["criterion"] for row in RECORDS if row["ok"]}
    missing = sorted(expected - passed)

    for test, raw in failures:
        log("FAILURE in %s" % test)
        for line in raw.rstrip().splitlines():
            log("  " + line)

    log("elapsed %.1f s" % (time.time() - started))

    if failures or missing:
        verdict = "FAIL"
        log("verdict FAIL: %d failing tests, unanswered criteria %s" % (len(failures), missing or "none"))
    else:
        record("C6", True, "exit 0, log %s" % LOG.name)
        verdict = "PASS"
        log("verdict PASS: 8/8 criteria")

    print(json.dumps({
        "verdict": verdict,
        "head": "65f2472f",
        "transport": "real TCP on 127.0.0.1, ephemeral port",
        "elapsed_s": round(time.time() - started, 1),
        "criteria": RECORDS,
        "missing": missing,
        "failures": [raw.strip().splitlines()[-1] for _, raw in failures],
        "log": str(LOG),
    }, ensure_ascii=False, indent=2))
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    sys.exit(run())
