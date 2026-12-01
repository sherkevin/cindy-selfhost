"""Native group settings HTTP contract, scoped lifecycle and persistent recovery."""
import unittest
from importlib.util import find_spec

from aiohttp.test_utils import TestClient, TestServer
import test_contract as existing
import test_milestones as stages
from server import build_app
from store import Store, uid


class GroupManagement(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = existing.ChatContract.asyncSetUp
    request = existing.ChatContract.request
    bot = existing.ChatContract.bot
    room = existing.ChatContract.room
    text = staticmethod(existing.ChatContract.text)

    async def snapshot(self, room, **kw):
        return await self.request("GET", f"/conversations/{room}/snapshot", **kw)

    async def patch(self, room, rev, op=None, **fields):
        return await self.request("PATCH", f"/conversations/{room}", {"operationId":op or uid(),"expectedRevision":rev,**fields})

    async def test_metadata_revision_idempotency_isolation_and_reopen(self):
        bot = await self.bot()
        room = await self.room("Initial", [bot])
        second = await self.room("Separate", [bot])
        before = await self.snapshot(room)
        self.assertEqual(before["room"]["topic"], "")
        rev = before["room"]["revision"]
        form = {"operationId":"native-update","expectedRevision":rev,"name":"Updated","topic":"Project progress","description":"Complete one feature before review","responseMode":"mentioned","speakingMode":"auto"}
        route = f"/conversations/{room}"
        await self.request("PATCH",route,form,actor=bot,status=403)
        await self.request("PATCH",route,form,user=self.other,status=403)
        first = await self.request("PATCH",route,form)
        self.assertEqual(first,{"revision":rev+1})
        self.assertEqual(await self.request("PATCH",route,form),first)
        await self.request("PATCH",route,dict(form,name="Conflicting replay"),status=409)
        await self.request("PATCH",route,dict(form,operationId="stale-update"),status=409)
        updated = await self.snapshot(room)
        self.assertEqual((updated["room"]["name"],updated["room"]["topic"],updated["room"]["description"]),(form["name"],form["topic"],form["description"]))
        changes = await self.request("GET",f"/changes?scope=conversation:{room}&after={before['cursor']}")
        self.assertEqual([c["type"] for c in changes["changes"]],["conversation.updated"])
        self.assertEqual((await self.snapshot(second))["room"]["name"],"Separate")
        await self.client.close()
        self.client = TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.assertEqual((await self.snapshot(room))["room"]["topic"],form["topic"])
        self.assertEqual(await self.patch(room,rev+1,topic="",description=""),{"revision":rev+2})
        self.assertEqual((await self.snapshot(room))["room"]["description"],"")

    async def test_invalid_native_controls_fail_without_mutation(self):
        bot = await self.bot()
        room = await self.room("Controls", [bot])
        before = (await self.snapshot(room))["room"]
        path = f"/conversations/{room}"
        for fields in ({"name":""},{"topic":"x"*251},{"archived":1},{"responseMode":"everyone"},{"speakingMode":"sequential"},{"allowMentionAllBots":True},{"allowMemberInvites":True},{"organizerId":bot}):
            await self.request("PATCH",path,{"operationId":uid(),"expectedRevision":before["revision"],**fields},status=400)
        self.assertEqual((await self.snapshot(room))["room"],before)
        await self.request("PATCH",path+"/messages",{"operationId":uid(),"expectedRevision":before["revision"],"name":"bad"},status=405)
        direct = await self.request("POST","/conversations",{"operationId":uid(),"kind":"direct","sourceId":bot,"participants":[bot],"name":"Private companion"})
        await self.request("PATCH",f"/conversations/{direct['id']}",{"operationId":uid(),"expectedRevision":1,"archived":True},status=403)

    async def test_archive_stops_jobs_preserves_history_and_restores_only_new_work(self):
        bot = await self.bot()
        room, other = await self.room("Archive",[bot]),await self.room("Unaffected",[bot])
        path = f"/conversations/{room}"
        def message(text):
            return {"operationId":uid(),"content":[{"type":"text","text":text}],"mentions":[bot]}
        first = await self.request("POST",path+"/messages",message("first"))
        claim = {"operationId":uid(),"executorId":"worker"}
        job = (await self.request("POST","/executions/claim",claim,actor=bot))["execution"]
        self.assertEqual(job["conversation_id"],room)
        await self.request("POST",path+"/messages",message("second"))
        await self.request("POST",f"/conversations/{other}/messages",message("separate"))
        before = await self.snapshot(room)
        rev = before["room"]["revision"]
        await self.patch(room,rev,archived=True)
        archived = await self.snapshot(room)
        self.assertTrue(archived["room"]["archived"])
        self.assertEqual(len(archived["messages"]),2)
        self.assertIn(room,{r["id"] for r in await self.request("GET","/conversations")})
        jobs = await self.request("GET",path+"/executions")
        self.assertEqual({j["status"] for j in jobs},{"cancelled"})
        await self.request("POST",path+"/messages",message("blocked"),status=409)
        await self.request("POST",path+"/messages/"+first["id"]+"/reactions",{"operationId":uid(),"emoji":"👍","present":True},status=409)
        await self.request("POST",path+"/members",{"operationId":uid(),"actorId":bot,"action":"invite"},status=409)
        await self.request("POST","/executions/claim",claim,actor=bot,status=409)
        await self.request("POST",path+"/executions/"+job["id"],{"operationId":uid(),"executorId":"worker","epoch":job["epoch"],"action":"complete","content":[{"type":"text","text":"late result"}]},actor=bot,status=409)
        next_job = (await self.request("POST","/executions/claim",{"operationId":uid(),"executorId":"worker"},actor=bot))["execution"]
        self.assertEqual(next_job["conversation_id"],other)
        await self.client.close()
        self.client = TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        state = await self.snapshot(room)
        self.assertTrue(state["room"]["archived"])
        await self.patch(room,state["room"]["revision"],archived=False)
        self.assertFalse((await self.snapshot(room))["room"]["archived"])
        self.assertIsNone((await self.request("POST","/executions/claim",{"operationId":uid(),"executorId":"new-worker","executionId":job["id"]},actor=bot))["execution"])
        await self.request("POST",path+"/messages",message("new after restore"))
        restored = (await self.request("POST","/executions/claim",{"operationId":uid(),"executorId":"new-worker"},actor=bot))["execution"]
        self.assertEqual(restored["conversation_id"],room)
        self.assertNotEqual(restored["id"],job["id"])


class ArchivedMilestones(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = stages.StageTests.asyncSetUp
    fixture = stages.StageTests.fixture
    bot = stages.StageTests.bot
    new_room = stages.StageTests.new_room
    api = stages.StageTests.api
    claim = stages.StageTests.claim
    trigger = stages.StageTests.trigger
    do_recruit = stages.StageTests.do_recruit
    cmd = stages.StageTests.cmd
    role = stages.StageTests.role
    done = stages.StageTests.done

    async def test_archive_pauses_active_plan_and_revokes_only_its_scoped_worker(self):
        await self.cmd("start")
        lead = await self.claim(self.lead_token)
        await self.do_recruit(self.lead_token,lead,["engineering"])
        eng, job = await self.role("engineering")
        route = f"/v1/conversations/{self.room}"
        headers = {"Authorization":"Bearer "+self.owner_token}
        async with self.client.get(route+"/snapshot",headers=headers) as res:
            self.assertEqual(res.status,200)
            rev=(await res.json())["room"]["revision"]
        async with self.client.patch(route,headers=headers,json={"operationId":uid(),"expectedRevision":rev,"archived":True}) as res:
            self.assertEqual(res.status,200,await res.text())
        result = await self.api(self.reader,self.route)
        self.assertEqual(result["state"],"paused")
        self.assertEqual(result["reason"],"conversation archived")
        await self.cmd("resume",status=409)
        await self.api(eng,"runner/executions/"+job["id"]+"/context?executorId=worker&epoch="+str(job["epoch"]),status=401)
        self.assertIsNone(await self.claim(self.lead_token))
        async with self.client.patch(route,headers=headers,json={"operationId":uid(),"expectedRevision":rev+1,"archived":False}) as res:
            self.assertEqual(res.status,200,await res.text())
        resumed = await self.cmd("resume")
        self.assertEqual(resumed["state"],"active")
        self.assertNotEqual((await self.claim(self.lead_token))["id"],lead["id"])


@unittest.skipUnless(find_spec("cryptography"), "Install requirements-invitations.txt for real invitation integration")
class InvitationAndArchive(unittest.IsolatedAsyncioTestCase):
    request = GroupManagement.request
    room = GroupManagement.room
    snapshot = GroupManagement.snapshot
    patch = GroupManagement.patch

    async def asyncSetUp(self):
        import secrets
        await existing.ChatContract.asyncSetUp(self)
        await self.client.close()
        self.client = TestClient(TestServer(build_app(self.path,share_config=(secrets.token_bytes(32),{"global":"https://127.0.0.1:3018"}))))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_invitation_policy_and_archived_link_admission(self):
        room=await self.room("Invitations")
        path=f"/conversations/{room}"
        token=(await self.request("POST",path+"/invite-links",{"operationId":uid()}))["token"]
        await self.request("POST","/invite-links/accept",{"token":token,"operationId":uid()},user=self.other)
        await self.request("POST",path+"/invite-links",{"operationId":uid()},user=self.other,status=403)
        before=await self.snapshot(room)
        await self.patch(room,before["room"]["revision"],allowMemberInvites=True,topic="Shared project")
        self.assertTrue((await self.snapshot(room))["room"]["allow_member_invites"])
        other_token=(await self.request("POST",path+"/invite-links",{"operationId":uid()},user=self.other))["token"]
        current=await self.snapshot(room)
        await self.patch(room,current["room"]["revision"],allowMemberInvites=False)
        await self.request("POST","/invite-links/preview",{"token":other_token},status=404)
        current=await self.snapshot(room)
        await self.patch(room,current["room"]["revision"],archived=True)
        await self.request("POST","/invite-links/preview",{"token":token},status=404)
        await self.request("POST",path+"/invite-links",{"operationId":uid()},status=409)
        current=await self.snapshot(room)
        await self.patch(room,current["room"]["revision"],archived=False)
        self.assertEqual((await self.request("POST","/invite-links/preview",{"token":token}))["groupId"],room)
        self.assertFalse((await self.snapshot(room))["room"]["allow_member_invites"])
