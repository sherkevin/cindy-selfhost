import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from aiohttp.test_utils import TestClient, TestServer
from runner_api import HISTORY_LIMIT, RUNNER_ROUTE, RunnerAPI
from server import build_app
from store import Store, uid
from supervisor import Supervisor


class RunnerHTTP(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "test.sqlite"
        self.store = Store(self.path)
        self.addCleanup(self.store.db.close)
        self.control = Supervisor(self.store)
        self.runners = RunnerAPI(self.store)
        self.owner = self.store.create_user("Owner")
        owner = self.owner["actorId"]
        with self.store.transaction(True):
            self.bot, self.peer = [self.store.register_bot(owner,{"kind":"bot","externalId":role,"name":role})["id"]
                                  for role in ("Engineer","Reviewer")]
            self.a,self.b = [self.control.create_project(owner,n,[self.bot,self.peer])["projectId"] for n in ("A","B")]
            self.rooms = [self.control.create_room(self.control.project(p),
                {"name":name,"leaderId":self.bot,"memberIds":[self.bot,self.peer]})["roomId"]
                for p,name in ((self.a,"A"),(self.b,"B"))]
            self.ga,self.ta = self.runners.grant(self.a,self.bot)
            self.ga2,self.ta2 = self.runners.grant(self.a,self.bot)
            _,self.tb = self.runners.grant(self.b,self.bot)
            _,self.tp = self.runners.grant(self.a,self.peer)
        self.client = await self.open_service()

    async def open_service(self):
        client = TestClient(TestServer(build_app(self.path)))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    def post(self, room, text, mentions=(), thread=None):
        with self.store.transaction(True):
            return self.store.post(room,self.owner["actorId"],
                {"content":[{"type":"text","text":text}],"mentions":list(mentions),"threadRootId":thread})

    def post_as(self, actor, room, text, mentions=(), thread=None):
        with self.store.transaction(True):
            return self.store.post(room,actor,
                {"content":[{"type":"text","text":text}],"mentions":list(mentions),"threadRootId":thread})

    async def call(self, method, path, token, expected=200, body=None, *, query=None, headers=None, client=None):
        client = client or self.client
        auth = {"Authorization":"Bearer "+token, **(headers or {})}
        async with client.request(method,path,headers=auth,json=body,params=query) as response:
            value = await response.json()
            self.assertEqual(response.status, expected, value)
            return value

    async def claim(self, token=None, op="claim", worker="worker", status=200, client=None):
        response = await self.call("POST", RUNNER_ROUTE+"/claim",self.ta if token is None else token,status,
            {"executorId":worker,"operationId":op},client=client)
        return response.get("execution")

    async def context(self, task, token=None, status=200, worker="worker", client=None):
        return await self.call("GET",RUNNER_ROUTE+"/executions/"+task["id"]+"/context",token or self.ta,status,
                               query={"executorId":worker,"epoch":str(task["epoch"])},client=client)

    async def update(self, task, action, op, status=200, token=None, worker="worker", client=None, **params):
        return await self.call("POST",RUNNER_ROUTE+"/executions/"+task["id"],token or self.ta,status,
            {"executorId":worker,"epoch":task["epoch"],"operationId":op,"action":action,**params},client=client)

    async def test_project_is_selected_before_limit_and_grants_are_separate(self):
        other = self.post(self.rooms[1],"Older",[self.bot])
        desired = self.post(self.rooms[0],"Desired",[self.bot])
        first = await self.claim()
        self.assertEqual(first["source_message_id"],desired["id"])
        self.assertEqual(await self.claim(),first)
        second = await self.claim(self.tb)
        self.assertEqual(second["source_message_id"],other["id"])
        self.assertIsNone(await self.claim(self.tp))
        await self.context(first,self.tb,404)
        await self.context(first,self.tp,404)
        await self.context(first,self.ta2,409)
        await self.update(first,"complete","settle",409,self.ta2)
        await self.update(first,"complete","settle",404,self.tb)
        await self.update(first,"complete","settle",409,worker="wrong")
        await self.update(first,"complete","settle")
        await self.update(second,"complete","settle",token=self.tb)

    async def test_topic_context_is_bounded_to_trigger_and_excludes_other_rooms(self):
        room = self.rooms[0]
        root = self.post(room,"Root")
        sibling = self.post(room,"Sibling")
        self.post(self.rooms[1],"Other room")
        self.post(room,"Unrelated",thread=sibling["id"])
        for index in range(HISTORY_LIMIT+3):
            self.post(room,str(index),thread=root["id"])
        trigger = self.post(room,"Work",[self.bot],root["id"])
        # A later message in the topic must stay out of the trigger's history. It comes from a
        # companion: a person's next message would supersede the round this trigger opened (§4.2).
        self.post_as(self.peer,room,"Future",thread=root["id"])
        task = await self.claim()
        data = await self.context(task)
        self.assertEqual(set(data),{"room","message","execution","members","history"})
        self.assertEqual(data["room"]["id"],room)
        self.assertEqual(data["execution"],task)
        self.assertEqual(data["message"]["id"],trigger["id"])
        self.assertIn(self.bot,[m["id"] for m in data["members"]])
        history = data["history"]
        self.assertEqual(len(history),HISTORY_LIMIT)
        self.assertEqual(history[0]["id"],root["id"])
        self.assertEqual(history[-1]["id"],trigger["id"])
        self.assertTrue(all(m["threadRootId"] == root["id"] for m in history[1:]))
        self.assertEqual([int(m["seq"]) for m in history],sorted(int(m["seq"]) for m in history))
        self.post(room,"Main work",[self.peer])
        main = await self.context(await self.claim(self.tp),self.tp)
        self.assertTrue(all(m["threadRootId"] is None for m in main["history"]))

    async def test_expired_lease_cannot_read_or_settle_and_takeover_rejects_duplicate(self):
        self.post(self.rooms[0],"Work",[self.bot])
        task = await self.claim()
        await self.update(task,"heartbeat","renew")
        await self.update(task,"heartbeat","renew")
        self.store.db.execute("UPDATE group_work SET expires=0 WHERE id=?",(task["id"],))
        await self.context(task,status=409)
        await self.claim(status=409)
        await self.update(task,"heartbeat","renew",409)
        await self.update(task,"complete","finish",409)
        fresh = await self.claim(self.ta2)
        self.assertEqual(fresh["epoch"],task["epoch"]+1)
        await self.context(task,status=409)
        await self.context(fresh,self.ta2)
        await self.update(fresh,"complete","finish",409,self.ta)
        await self.update(fresh,"complete","finish",token=self.ta2)

    async def test_restart_idempotent_completion_mentions_and_conflict(self):
        self.post(self.rooms[0],"Review it",[self.bot])
        task = await self.claim()
        reply = {"content":[{"type":"text","text":"Done"}],"mentions":[self.peer]}
        await self.update(task,"complete","claim",409,**reply)
        await self.update(task,"complete","complete",**reply)
        await self.client.close()
        self.client = await self.open_service()
        await self.update(task,"complete","complete",**reply)
        await self.update(task,"fail","complete",409)
        await self.context(task,status=409)
        rows = self.store.db.execute("SELECT count(*) FROM messages WHERE room=?",(self.rooms[0],)).fetchone()[0]
        self.assertEqual(rows,2)
        followup = await self.claim(self.tp)
        self.assertEqual(followup["bot_id"],self.peer)
        self.runners.revoke(self.a,self.ga["grantId"])
        await self.update(task,"complete","complete",401,**reply)

    async def test_auth_revoke_expire_membership_and_token_families(self):
        self.post(self.rooms[0],"Work",[self.bot])
        task = await self.claim()
        await self.claim(self.owner["token"],status=401)
        with self.store.transaction(True):
            _,manager = self.control.grant(self.a,"Manager","manager",2)
        await self.claim(manager,status=401)
        await self.call("GET","/v1/me",self.ta,401)
        await self.call("GET","/selfhost/v1/projects/"+self.a+"/actors",self.ta,401)
        await self.call("POST",RUNNER_ROUTE+"/claim",self.ta,403,
            {"executorId":"x","operationId":"x"},headers={"X-Chat-Actor":self.peer})
        with self.store.transaction(True):
            self.runners.revoke(self.a,self.ga["grantId"])
        await self.context(task,status=401)
        await self.update(task,"complete","finish",401)
        self.store.db.execute("UPDATE runner_grants SET expires=? WHERE id=?",(int(time.time())-1,self.ga2["grantId"]))
        await self.claim(self.ta2,status=401)
        self.store.db.execute("DELETE FROM control_bots WHERE project=? AND bot=?",(self.b,self.bot))
        await self.claim(self.tb,status=401)
        self.post(self.rooms[0],"For reviewer",[self.peer])
        peer_task=await self.claim(self.tp)
        self.store.db.execute("DELETE FROM members WHERE room=? AND actor=?",(self.rooms[0],self.peer))
        await self.context(peer_task,self.tp,404)

    async def test_concurrent_servers_and_bad_request(self):
        self.post(self.rooms[0],"Work",[self.bot])
        another = await self.open_service()
        claimed = await asyncio.gather(self.claim(),self.claim(self.ta2,client=another))
        self.assertEqual(sum(x is not None for x in claimed),1)
        winner = 0 if claimed[0] else 1
        task,token = claimed[winner],(self.ta,self.ta2)[winner]
        await self.call("POST",RUNNER_ROUTE+"/claim",token,400,{"executorId":"x","operationId":"x","executionId":task["id"]})
        await self.call("GET",RUNNER_ROUTE+"/executions/"+task["id"]+"/context",token,400,
            query=[("epoch","1"),("epoch","1"),("executorId","worker")])
        await self.update(task,"complete","invalid",400,token=token,content=[])
        await self.update(task,"heartbeat","invalid",400,token=token,mentions=[])
        await self.update(task,"cancel","cancel",token=token)

    def test_local_credential_file_and_cli_revoke(self):
        cli = [sys.executable,str(Path(__file__).with_name("runner_api.py")),"--db",str(self.path)]
        target = self.path.with_name("grant.token")
        args = cli+["grant",self.a,self.bot,"--days","1","--token-file",str(target)]
        result = subprocess.run(args,capture_output=True,text=True,check=True)
        receipt = json.loads(result.stdout)
        secret = target.read_text("ascii").strip()
        self.assertTrue(secret.startswith("rnr_"))
        self.assertNotIn(secret,result.stdout+result.stderr)
        self.assertEqual(receipt["botId"],self.bot)
        self.assertEqual(self.runners.identify(secret)["id"],receipt["grantId"])
        if os.name != "nt":
            self.assertEqual(target.stat().st_mode & 0o077,0)
        duplicate = subprocess.run(args,capture_output=True,text=True)
        self.assertNotEqual(duplicate.returncode,0)
        self.assertEqual(target.read_text("ascii").strip(),secret)
        revoked = subprocess.run(cli+["revoke",self.a,receipt["grantId"]],capture_output=True,text=True,check=True)
        self.assertEqual(json.loads(revoked.stdout)["revokedGrantId"],receipt["grantId"])

    async def test_admin_rejects_unapproved_bot_and_native_worker_cannot_replay_with_known_labels(self):
        cli = [sys.executable,str(Path(__file__).with_name("runner_api.py")),"--db",str(self.path)]
        target = self.path.with_name("refused.token")
        stranger = self.store.register_bot(self.owner["actorId"],
            {"kind":"bot","externalId":"outsider","name":"Outside project"})["id"]
        for bot in (stranger,self.owner["actorId"]):
            result = subprocess.run(cli+["grant",self.a,bot,"--token-file",str(target)],
                                    capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0)
            self.assertIn("BOT_NOT_APPROVED",result.stderr)
            self.assertFalse(target.exists())
        self.post(self.rooms[0],"Work",[self.bot])
        first = await self.claim()
        native = "/v1/conversations/"+self.rooms[0]+"/executions/"+first["id"]
        await self.call("POST",native,self.owner["token"],409,
            {"operationId":"external","epoch":first["epoch"],"executorId":"worker","action":"complete"},
            headers={"X-Chat-Actor":self.bot})
        # A stock native worker may reclaim after expiry. Its rotation must fence off the old scoped grant.
        self.store.db.execute("UPDATE group_work SET expires=0 WHERE id=?",(first["id"],))
        owned = await self.call("POST","/v1/executions/claim",self.owner["token"],200,
            {"operationId":"claim","executorId":"worker"},headers={"X-Chat-Actor":self.bot})
        self.assertGreater(owned["execution"]["epoch"],first["epoch"])
        await self.context(owned["execution"],status=409)
        await self.update(owned["execution"],"complete","settle",409)


if __name__ == "__main__":
    unittest.main()
