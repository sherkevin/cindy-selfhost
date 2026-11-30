import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from server import build_app
from store import Store, uid
from supervisor import Supervisor


class ExternalControl(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)/"control.sqlite"
        self.store = Store(self.path)
        self.addCleanup(self.store.db.close)
        self.ctrl = Supervisor(self.store)
        self.owner = self.store.create_user("Chat account")
        self.owner_id = self.owner["actorId"]
        self.tokens = {}
        self.ids = {}
        for label in ("owner","reviewer","outsider"):
            email = label+"@example.test"
            enroll = self.store.auth.enroll(email,actor=self.owner_id) if label=="owner" else self.store.auth.enroll(email,label)
            self.ids[label] = enroll["actorId"]
            _,_,code = self.store.auth.request_code(email,"local")
            self.tokens[label] = self.store.auth.verify({"code":code,"email":email,"deviceId":"local","clientType":"web"},
                                                       "local")["accessToken"]
        with self.store.transaction(True):
            self.bots = [self.store.register_bot(self.owner_id,{"kind":"bot","externalId":r,"name":r})["id"]
                         for r in ("Codex leader","Reviewer")]
            self.pid = self.ctrl.create_project(self.owner_id,"A",self.bots)["projectId"]
            self.other = self.ctrl.create_project(self.owner_id,"B",self.bots)["projectId"]
            self.ctrl.add_reviewer(self.pid,self.ids["reviewer"])
            self.grant,self.manager = self.ctrl.grant(self.pid,"External lead","manager",1)
            _,self.other_manager = self.ctrl.grant(self.other,"Different lead","manager",1)
            _,self.reader = self.ctrl.grant(self.pid,"Observer","reader",1)
        self.base = "/selfhost/v1/projects/"+self.pid
        self.client = TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def call(self, method, path, token, body=None, status=200, headers=None):
        opts = {"Authorization":"Bearer "+token,**(headers or {})}
        async with self.client.request(method,path,headers=opts,json=body) as response:
            raw = await response.text()
            self.assertEqual(response.status,status,raw)
            return json.loads(raw)

    async def create(self, project=None, manager=None):
        base = "/selfhost/v1/projects/"+(project or self.pid)
        created = await self.call("POST",base+"/rooms",manager or self.manager,
            {"operationId":uid(),"name":"Test","memberIds":self.bots,"leaderId":self.bots[0]})
        return created["roomId"]

    async def test_outside_assignment_runner_completion_and_independent_review(self):
        rid = await self.create()
        url = self.base+"/rooms/"+rid
        info = await self.call("GET",url,self.manager)
        self.assertEqual(info["leaderId"],self.bots[0])
        members = {m["id"] for m in info["members"]}
        self.assertEqual(members,{self.owner_id,*self.bots})
        assigned = {"operationId":uid(),"targetId":self.bots[1],"text":"Review the specification"}
        first,second = await asyncio.gather(*(self.call("POST",url+"/tasks",self.manager,assigned) for _ in range(2)))
        self.assertEqual(first,second)
        tid = first["taskId"]
        task_url = url+"/tasks/"+tid
        chat = (await self.call("GET",url+"/messages",self.manager))["items"]
        self.assertEqual(len(chat),1)
        self.assertEqual(chat[0]["author"]["name"],"External project dispatch")
        self.assertNotIn(chat[0]["authorId"],members)
        self.assertNotIn(self.grant["grantId"],members)
        actor_headers = {"X-Chat-Actor":self.bots[1]}
        claim = {"executorId":"Test worker","operationId":uid(),"executionId":tid}
        job = (await self.call("POST","/v1/executions/claim",self.owner["token"],claim,headers=actor_headers))["execution"]
        self.assertEqual(first["executionId"],job["id"])
        review = {"decision":"accepted","note":"Compared the report to the requirement","operationId":uid()}
        await self.call("POST",task_url+"/reviews",self.tokens["reviewer"],review,409)
        # The manager can disappear after assigning. An ordinary bot runner finishes the job.
        await self.call("POST","/v1/conversations/"+rid+"/executions/"+tid,self.owner["token"],
            {"operationId":uid(),"epoch":job["epoch"],"executorId":"Test worker","action":"complete",
             "content":[{"type":"text","text":"Reviewed; the specification covers this case."}]},headers=actor_headers)
        records = (await self.call("GET",url+"/executions",self.manager))["items"]
        self.assertEqual([(row["id"],row["status"]) for row in records],[(tid,"completed")])
        page1 = await self.call("GET",url+"/messages?limit=1",self.reader)
        page2 = await self.call("GET",url+"/messages?limit=1&after="+page1["after"],self.reader)
        self.assertTrue(page1["hasMore"])
        self.assertFalse(page2["hasMore"])
        review["evidenceMessageId"] = page2["items"][0]["id"]
        signed = await self.call("POST",task_url+"/reviews",self.tokens["reviewer"],review)
        self.assertEqual((signed["reviewerId"],signed["reviewerKind"]),(self.ids["reviewer"],"human"))
        machine = await self.call("POST",task_url+"/reviews",self.manager,dict(review,operationId=uid()))
        self.assertEqual(machine["reviewerKind"],"service")
        rows = (await self.call("GET",task_url+"/reviews",self.manager))["items"]
        self.assertEqual([r["reviewerKind"] for r in rows],["human","service"])
        self.assertEqual((await self.call("GET",task_url,self.manager))["status"],"completed")

    async def test_project_scope_grants_and_receipts_cannot_cross_boundaries(self):
        rid, other = await self.create(),await self.create(self.other,self.other_manager)
        route = self.base+"/rooms/"+rid+"/tasks"
        body = {"operationId":uid(),"targetId":self.bots[0],"text":"Plan"}
        await self.call("POST",route,self.reader,body,403)
        await self.call("GET",self.base+"/rooms/"+other,self.manager,status=404)
        await self.call("GET",self.base+"/rooms/"+rid,self.other_manager,status=404)
        await self.call("GET",self.base+"/rooms",self.tokens["outsider"],status=404)
        await self.call("GET",self.base+"/rooms",self.owner["token"],status=401)
        await self.call("GET","/v1/me",self.manager,status=401)
        await self.call("POST",route,self.manager,dict(body,authorId=self.owner_id),400)
        await self.call("POST",route,self.manager,body,403,headers={"X-Chat-Actor":self.bots[0]})
        await self.call("POST",route,self.manager,dict(body,targetId=self.ids["outsider"]),403)
        await self.call("POST",route,self.manager,body)
        await self.call("POST",route,self.manager,dict(body,text="changed"),409)
        self.store.db.execute("UPDATE control_grants SET expires=? WHERE id=?",(int(time.time())-1,self.grant["grantId"]))
        await self.call("POST",route,self.manager,body,401)

    async def test_manual_assignee_and_room_reviewer_separation(self):
        rid = await self.create()
        path = self.base+"/rooms/"+rid+"/tasks"
        assigned = await self.call("POST",path,self.manager,{"operationId":uid(),"targetId":self.owner_id,"text":"Check UI"})
        self.assertIsNone(assigned["executionId"])
        task = path+"/"+assigned["taskId"]
        resolved = {"operationId":uid(),"status":"completed"}
        await self.call("GET",self.base+"/rooms",self.tokens["owner"],status=403)
        await self.call("POST",task+"/resolve",self.manager,resolved,403)
        await self.call("POST",task+"/resolve",self.tokens["reviewer"],resolved,403)
        await self.call("POST",task+"/resolve",self.tokens["owner"],resolved)
        self.assertEqual((await self.call("GET",task,self.reader))["status"],"completed")
        self.ctrl.add_reviewer(self.pid,self.owner_id)
        review = {"decision":"accepted","note":"Self-review","operationId":uid()}
        await self.call("POST",task+"/reviews",self.tokens["owner"],review,403)
        await self.call("POST",task+"/reviews",self.tokens["reviewer"],review)

    async def test_preapproved_roster_and_ordinary_rooms_are_isolated(self):
        with self.store.transaction(True):
            extra = self.store.register_bot(self.owner_id,{"kind":"bot","externalId":"other","name":"Other role"})["id"]
            existing = self.store.create_room(self.owner_id,{"kind":"group","name":"Separate room","participants":[]})["id"]
        await self.call("POST",self.base+"/rooms",self.manager,
            {"operationId":uid(),"name":"Test","memberIds":[extra],"leaderId":extra},403)
        await self.call("GET",self.base+"/rooms/"+existing,self.manager,status=404)
        self.assertEqual({v["id"] for v in (await self.call("GET",self.base+"/actors",self.manager))["items"]},set(self.bots))

    async def test_restart_recovers_outside_assignment_and_thread_history(self):
        rid = await self.create()
        url = self.base+"/rooms/"+rid
        root = await self.call("POST","/v1/conversations/"+rid+"/messages",self.owner["token"],
            {"operationId":uid(),"content":[{"type":"text","text":"Requirements"}]})
        args = {"operationId":uid(),"targetId":self.bots[0],"text":"Plan from this thread","threadRootId":root["id"]}
        assigned = await self.call("POST",url+"/tasks",self.manager,args)
        await self.client.close()
        self.client = TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.assertEqual(await self.call("POST",url+"/tasks",self.manager,args),assigned)
        transcript = (await self.call("GET",url+"/messages",self.reader))["items"]
        self.assertEqual([(m["seq"],m["threadRootId"]) for m in transcript],[("1",None),("2",root["id"])])
        task = url+"/tasks/"+assigned["taskId"]
        self.assertEqual((await self.call("GET",task,self.manager))["status"],"queued")
        other = await self.create(self.other,self.other_manager)
        other_msg = await self.call("POST","/v1/conversations/"+other+"/messages",self.owner["token"],
            {"operationId":uid(),"content":[{"type":"text","text":"Separate conversation"}]})
        await self.call("POST",task+"/reviews",self.manager,{"operationId":uid(),"decision":"needs_changes",
                       "note":"unrelated evidence","evidenceMessageId":other_msg["id"]},404)
        self.assertEqual((await self.call("GET",task+"/reviews",self.manager))["items"],[])

    async def test_cli_keeps_secret_out_of_output_and_cannot_replace_files(self):
        token_file = self.path.parent/"manager.key"
        command = [sys.executable,str(Path(__file__).with_name("supervisor.py")),"--db",str(self.path),
                   "grant",self.pid,"Reader","--role","reader","--token-file",str(token_file)]
        result = await asyncio.to_thread(subprocess.run,command,capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        secret = token_file.read_text().strip()
        self.assertNotIn(secret,result.stdout+result.stderr)
        if os.name == "posix":
            self.assertEqual(token_file.stat().st_mode & 0o777,0o600)
        created = json.loads(result.stdout)
        await self.call("GET",self.base+"/rooms",secret)
        repeat = await asyncio.to_thread(subprocess.run,command,capture_output=True,text=True)
        self.assertNotEqual(repeat.returncode,0)
        self.assertEqual(token_file.read_text().strip(),secret)
        revoke = command[:4]+["revoke",self.pid,created["grantId"]]
        result = await asyncio.to_thread(subprocess.run,revoke,capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        await self.call("GET",self.base+"/rooms",secret,status=401)
