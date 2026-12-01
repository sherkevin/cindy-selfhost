"""Native member-management contract and scoped revocation regressions."""
import unittest
from importlib.util import find_spec

from aiohttp.test_utils import TestClient, TestServer
import test_contract as existing
from server import build_app
from store import Store, uid
from supervisor import Supervisor


class MemberManagement(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = existing.ChatContract.asyncSetUp
    request = existing.ChatContract.request
    room = existing.ChatContract.room

    async def register_bot(self, user, name):
        return (await self.request("POST","/actors",{"operationId":uid(),"kind":"bot","externalId":uid(),"name":name},user=user))["id"]

    def join_fixture(self, room, user):
        store = Store(self.path)
        try:
            with store.transaction(True):
                store.db.execute("INSERT INTO members VALUES(?,?,'member')",(room,user["actorId"]))
        finally:
            store.db.close()

    async def member(self, room, action, target, *, user=None, actor=None, status=200, **extra):
        return await self.request("POST",f"/conversations/{room}/members",{"operationId":uid(),"action":action,"actorId":target,**extra},user=user,actor=actor,status=status)

    async def transfer(self, room, target, *, user=None, actor=None, status=200):
        return await self.request("POST",f"/conversations/{room}/transfer",{"operationId":uid(),"actorId":target},user=user,actor=actor,status=status)

    async def roles(self, room, **kw):
        return {m["id"]:m["role"] for m in await self.request("GET",f"/conversations/{room}/members",**kw)}

    async def test_own_bot_role_and_human_owner_transfer(self):
        owner, guest = self.owner["actorId"],self.other["actorId"]
        first=await self.register_bot(self.owner,"Owner engineer")
        second=await self.register_bot(self.other,"Guest engineer")
        third=await self.register_bot(self.other,"Guest reviewer")
        room=await self.room("Members",[first])
        await self.member(room,"invite",second,user=self.other,status=403)
        self.join_fixture(room,self.other)
        await self.member(room,"invite",second,status=403)
        await self.member(room,"invite",second,user=self.other)
        await self.member(room,"invite",third,user=self.other)
        self.assertEqual(await self.roles(room),{owner:"owner",guest:"member",first:"member",second:"member",third:"member"})
        await self.member(room,"role",first,user=self.other,role="admin",status=403)
        await self.member(room,"role",guest,role="admin")
        await self.member(room,"role",first,user=self.other,role="admin")
        await self.member(room,"role",owner,user=self.other,role="member",status=403)
        await self.member(room,"role",guest,user=self.other,role="member",status=403)
        await self.member(room,"remove",owner,user=self.other,status=403)
        await self.transfer(room,owner,user=self.other,status=403)
        await self.transfer(room,second,status=403)
        await self.transfer(room,guest)
        self.assertEqual((await self.roles(room,user=self.other))[guest],"owner")
        self.assertEqual((await self.roles(room))[owner],"member")
        await self.member(room,"role",second,role="admin",status=403)
        await self.member(room,"leave",owner)
        self.assertEqual(await self.roles(room,user=self.other),{guest:"owner",second:"member",third:"member"})
        await self.request("GET",f"/conversations/{room}/snapshot",status=403)
        await self.request("GET",f"/conversations/{room}/snapshot",actor=first,status=403)
        await self.member(room,"leave",guest,user=self.other,status=403)
        await self.member(room,"remove",third,user=self.other)
        await self.client.close()
        self.client=TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.assertEqual(await self.roles(room,user=self.other),{guest:"owner",second:"member"})

    async def test_human_departure_revokes_only_its_room_jobs(self):
        guest=self.other["actorId"]
        bot=await self.register_bot(self.other,"Reusable engineer")
        a,b=await self.room("Departed"),await self.room("Retained")
        for room in (a,b):
            self.join_fixture(room,self.other)
            await self.member(room,"invite",bot,user=self.other)
        for room in (a,b):
            await self.request("POST",f"/conversations/{room}/messages",{"operationId":uid(),"content":[{"type":"text","text":"Do this"}],"mentions":[bot]})
        claim=(await self.request("POST","/executions/claim",{"operationId":uid(),"executorId":"member-worker"},user=self.other,actor=bot))["execution"]
        self.assertEqual(claim["conversation_id"],a)
        await self.member(a,"leave",guest,user=self.other)
        self.assertNotIn(bot,await self.roles(a))
        self.assertIn(bot,await self.roles(b,user=self.other))
        jobs=await self.request("GET",f"/conversations/{a}/executions")
        self.assertEqual({j["status"] for j in jobs},{"cancelled"})
        await self.request("POST",f"/conversations/{a}/executions/{claim['id']}",{"operationId":uid(),"executorId":"member-worker","epoch":claim["epoch"],"action":"complete","content":[{"type":"text","text":"late"}]},user=self.other,actor=bot,status=403)
        next_job=(await self.request("POST","/executions/claim",{"operationId":uid(),"executorId":"member-worker"},user=self.other,actor=bot))["execution"]
        self.assertEqual(next_job["conversation_id"],b)
        await self.member(b,"remove",guest)
        self.assertNotIn(bot,await self.roles(b))
        self.assertIn(bot,{a["id"] for a in await self.request("GET","/actors",user=self.other)})

    async def test_project_roster_and_owner_boundary(self):
        owner,guest=self.owner["actorId"],self.other["actorId"]
        leader=await self.register_bot(self.owner,"Project leader")
        approved=await self.register_bot(self.owner,"Approved engineer")
        unapproved=await self.register_bot(self.owner,"Other project engineer")
        store=Store(self.path)
        try:
            service=Supervisor(store)
            with store.transaction(True):
                project=service.create_project(owner,"Protected project",[leader,approved])["projectId"]
                room=service.create_room(service.project(project),{"name":"Project room","memberIds":[leader],"leaderId":leader})["roomId"]
        finally:
            store.db.close()
        await self.member(room,"invite",unapproved,status=403)
        await self.member(room,"invite",approved)
        self.join_fixture(room,self.other)
        await self.transfer(room,guest,status=409)
        await self.member(room,"remove",leader,status=409)
        await self.member(room,"leave",leader,actor=leader,status=409)
        self.assertEqual(await self.roles(room),{owner:"owner",leader:"member",approved:"member",guest:"member"})
        await self.member(room,"remove",approved)
        self.assertNotIn(approved,await self.roles(room))


@unittest.skipUnless(find_spec("cryptography"),"Install requirements-invitations.txt")
class RevokedInvitation(unittest.IsolatedAsyncioTestCase):
    request=existing.ChatContract.request
    room=existing.ChatContract.room
    member=MemberManagement.member

    async def asyncSetUp(self):
        import secrets
        await existing.ChatContract.asyncSetUp(self)
        await self.client.close()
        self.client=TestClient(TestServer(build_app(self.path,share_config=(secrets.token_bytes(32),{"global":"https://127.0.0.1:3018"}))))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_old_inviter_link_never_revives_after_rejoin(self):
        room=await self.room("Guest links")
        path=f"/conversations/{room}"
        token=(await self.request("POST",path+"/invite-links",{"operationId":uid()}))["token"]
        await self.request("POST","/invite-links/accept",{"token":token,"operationId":uid()},user=self.other)
        rev=(await self.request("GET",path+"/snapshot"))["room"]["revision"]
        await self.request("PATCH",path,{"operationId":uid(),"expectedRevision":rev,"allowMemberInvites":True})
        guest_token=(await self.request("POST",path+"/invite-links",{"operationId":uid()},user=self.other))["token"]
        await self.member(room,"leave",self.other["actorId"],user=self.other)
        await self.request("POST","/invite-links/preview",{"token":guest_token},status=404)
        await self.request("POST","/invite-links/accept",{"token":token,"operationId":uid()},user=self.other)
        await self.request("POST","/invite-links/preview",{"token":guest_token},status=404)
        replacement=(await self.request("POST",path+"/invite-links",{"operationId":uid()},user=self.other))["token"]
        self.assertNotEqual(replacement,guest_token)
