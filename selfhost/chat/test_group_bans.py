"""Desktop v0.1.150 member ban/unban wire actions and revocation tests."""
import secrets
import unittest
from importlib.util import find_spec
from aiohttp.test_utils import TestClient, TestServer
from server import build_app
from store import uid
import test_contract
import test_group_members


@unittest.skipUnless(find_spec('cryptography'), 'Install requirements-invitations.txt')
class GroupBans(unittest.IsolatedAsyncioTestCase):
    request = test_contract.ChatContract.request
    room = test_contract.ChatContract.room
    member = test_group_members.MemberManagement.member
    register_bot = test_group_members.MemberManagement.register_bot

    async def asyncSetUp(self):
        await test_contract.ChatContract.asyncSetUp(self)
        await self.client.close()
        self.share_config = (secrets.token_bytes(32), {'global':'https://127.0.0.1'})
        await self.reopen()

    async def reopen(self):
        self.client = TestClient(TestServer(build_app(self.path, share_config=self.share_config)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def invite(self, room, user=None):
        return (await self.request('POST',f'/conversations/{room}/invite-links',{'operationId':uid()},user=user))['token']

    async def accept(self, token, status=200, operation=None):
        return await self.request('POST','/invite-links/accept',{'token':token,'operationId':operation or uid()},user=self.other,status=status)

    async def states(self, room):
        return {m['id']:m['state'] for m in await self.request('GET',f'/conversations/{room}/members')}

    async def post(self, room, bot):
        return await self.request('POST',f'/conversations/{room}/messages',{'operationId':uid(),'content':[{'type':'text','text':'Fixture work'}],'mentions':[bot]})

    async def test_human_ban_revokes_work_links_and_rejoin_until_unban(self):
        guest=self.other['actorId']; owner=self.owner['actorId']
        bot=await self.register_bot(self.other,'Guest engineer')
        first,second=await self.room('Ban target'),await self.room('Independent room')
        first_token,second_token=await self.invite(first),await self.invite(second)
        original_op=uid()
        await self.accept(first_token,operation=original_op); await self.accept(second_token)
        for room in (first,second):
            await self.member(room,'invite',bot,user=self.other)
        rev=(await self.request('GET',f'/conversations/{first}/snapshot'))['room']['revision']
        await self.request('PATCH',f'/conversations/{first}',{'operationId':uid(),'expectedRevision':rev,'allowMemberInvites':True})
        guest_link=await self.invite(first,self.other)
        await self.post(first,bot); await self.post(second,bot)
        job=(await self.request('POST','/executions/claim',{'operationId':uid(),'executorId':'ban-fixture'},user=self.other,actor=bot))['execution']
        self.assertEqual(job['conversation_id'],first)
        await self.member(first,'ban',owner,user=self.other,status=403)
        await self.member(first,'ban',owner,status=403)
        await self.member(first,'ban',guest)
        self.assertEqual(await self.states(first),{owner:'joined',guest:'banned'})
        self.assertEqual((await self.states(second))[bot],'joined')
        await self.request('GET',f'/conversations/{first}/messages',user=self.other,status=403)
        await self.request('GET',f'/conversations/{first}/snapshot',user=self.other,actor=bot,status=403)
        await self.request('GET',f'/conversations/{second}/messages',user=self.other)
        await self.request('POST',f'/conversations/{first}/executions/{job["id"]}',{'operationId':uid(),'action':'complete','executorId':'ban-fixture','epoch':job['epoch'],'continueDiscussion':False},user=self.other,actor=bot,status=403)
        jobs=await self.request('GET',f'/conversations/{first}/executions')
        self.assertEqual([j['status'] for j in jobs],['cancelled'])
        next_job=(await self.request('POST','/executions/claim',{'operationId':uid(),'executorId':'ban-fixture'},user=self.other,actor=bot))['execution']
        self.assertEqual(next_job['conversation_id'],second)
        await self.request('POST','/invite-links/preview',{'token':guest_link},status=404)
        await self.request('POST','/invite-links/preview',{'token':first_token},user=self.other,status=404)
        await self.accept(first_token,status=403,operation=original_op)
        await self.accept(first_token,status=403)
        await self.accept(await self.invite(first),status=403)
        await self.member(first,'unban',guest,user=self.other,status=403)
        await self.client.close(); await self.reopen()
        self.assertEqual((await self.states(first))[guest],'banned')
        await self.accept(first_token,status=403)
        await self.member(first,'unban',guest)
        self.assertNotIn(guest,await self.states(first))
        await self.request('GET',f'/conversations/{first}/messages',user=self.other,status=403)
        await self.accept(first_token)
        self.assertEqual((await self.states(first))[guest],'joined')
        self.assertNotIn(bot,await self.states(first))
        await self.member(first,'invite',bot,user=self.other)
        self.assertEqual((await self.states(first))[bot],'joined')
        await self.request('POST','/invite-links/preview',{'token':guest_link},status=404)
        self.assertEqual([j['status'] for j in await self.request('GET',f'/conversations/{first}/executions')],['cancelled'])

    async def test_banned_account_cannot_preview_as_own_bot(self):
        room=await self.room('Account ban boundary')
        bot=await self.register_bot(self.other,'Guest bot')
        token=await self.invite(room)
        await self.accept(token)
        await self.member(room,'ban',self.other['actorId'])
        await self.request('POST','/invite-links/preview',{'token':token},user=self.other,actor=bot,status=404)
        await self.member(room,'unban',self.other['actorId'])
        preview=await self.request('POST','/invite-links/preview',{'token':token},user=self.other,actor=bot)
        self.assertFalse(preview['joined'])

    async def test_bot_ban_requires_manager_and_does_not_disable_owner(self):
        guest=self.other['actorId']; bot=await self.register_bot(self.other,'Guest reviewer')
        room=await self.room('Bot moderation'); await self.accept(await self.invite(room))
        await self.member(room,'invite',bot,user=self.other)
        await self.member(room,'ban',bot,user=self.other,status=403)
        await self.member(room,'ban',bot)
        self.assertEqual((await self.states(room))[bot],'banned')
        self.assertEqual((await self.states(room))[guest],'joined')
        await self.member(room,'invite',bot,user=self.other,status=403)
        await self.member(room,'unban',bot,user=self.other,status=403)
        await self.member(room,'unban',bot)
        self.assertNotIn(bot,await self.states(room))
        await self.member(room,'invite',bot,user=self.other)
        self.assertEqual((await self.states(room))[bot],'joined')

    async def test_admin_ban_and_direct_room_boundary(self):
        guest=self.other['actorId']; bot=await self.register_bot(self.owner,'Owner engineer')
        room=await self.room('Admin moderation',[bot]); await self.accept(await self.invite(room))
        await self.member(room,'role',guest,role='admin')
        await self.member(room,'ban',bot,user=self.other)
        self.assertEqual((await self.states(room))[bot],'banned')
        await self.member(room,'unban',bot,user=self.other)
        await self.member(room,'invite',bot)
        self.assertEqual((await self.states(room))[bot],'joined')
        direct=(await self.request('POST','/conversations',{'operationId':uid(),'kind':'direct','name':'Direct','participants':[bot],'sourceId':bot}))['id']
        await self.member(direct,'ban',bot,status=403)
        await self.member(direct,'unban',bot,status=403)
