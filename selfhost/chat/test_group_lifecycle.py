"""Permanent group dissolution and account-only list-state contract."""
import unittest
from importlib.util import find_spec
from aiohttp.test_utils import TestClient, TestServer
import test_contract as base
import test_group_members as members
import test_group_management as mgmt
from server import build_app
from store import Store, uid

class GroupLifecycle(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=base.ChatContract.asyncSetUp
    request=base.ChatContract.request
    room=base.ChatContract.room
    bot=base.ChatContract.bot
    join_fixture=members.MemberManagement.join_fixture
    member=members.MemberManagement.member

    async def test_personal_hide_isolated_persistent_and_allowed_after_leaving(self):
        bot=await self.bot()
        room,other=await self.room('Visible',[bot]),await self.room('Other')
        self.join_fixture(room,self.other)
        path=f'/conversations/{room}'
        before=await self.request('GET',path+'/snapshot')
        await self.request('POST',path+'/messages',{'operationId':uid(),'content':[{'type':'text','text':'Task'}],'mentions':[bot]})
        data={'operationId':uid(),'hidden':True,'expectedRevision':0}
        result=await self.request('POST',path+'/list-state',data)
        self.assertEqual(result,{'conversationId':room,'hidden':True,'revision':1})
        self.assertEqual(await self.request('POST',path+'/list-state',data),result)
        await self.request('POST',path+'/list-state',dict(data,hidden=False),status=409)
        await self.request('POST',path+'/list-state',dict(data,operationId=uid()),status=409)
        await self.request('POST',path+'/list-state',dict(data,operationId=uid()),actor=bot,status=403)
        await self.request('POST',f'/conversations/{other}/list-state',data,user=self.other,status=404)
        self.assertEqual(await self.request('GET','/conversation-list-state'),[result])
        self.assertEqual(await self.request('GET','/conversation-list-state',user=self.other),[])
        self.assertEqual((await self.request('GET',path+'/snapshot'))['room']['revision'],before['room']['revision'])
        self.assertEqual((await self.request('GET',path+'/executions'))[0]['status'],'queued')
        events=await self.request('GET',f'/changes?scope=actor:{self.owner["actorId"]}')
        self.assertEqual([e['data'] for e in events['changes'] if e['type']=='conversation.list.changed'],[result])
        await self.member(room,'leave',self.other['actorId'],user=self.other)
        await self.request('GET',path+'/snapshot',user=self.other,status=403)
        guest=await self.request('POST',path+'/list-state',dict(data,operationId=uid()),user=self.other)
        self.assertEqual(guest,result)
        await self.client.close()
        self.client=TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.assertEqual(await self.request('GET','/conversation-list-state'),[result])
        self.assertEqual(await self.request('GET','/conversation-list-state',user=self.other),[guest])
        await self.request('GET',path+'/snapshot',user=self.other,status=403)
        unhide=await self.request('POST',path+'/list-state',{'operationId':uid(),'hidden':False,'expectedRevision':1})
        self.assertEqual(unhide,{'conversationId':room,'hidden':False,'revision':2})
        self.assertEqual(await self.request('GET','/conversation-list-state',user=self.other),[guest])

    async def test_dissolve_owner_only_irreversible_preserves_authorized_history(self):
        bot=await self.bot()
        room,other=await self.room('Dissolve',[bot]),await self.room('Keep',[bot])
        self.join_fixture(room,self.other)
        path=f'/conversations/{room}'
        msg=await self.request('POST',path+'/messages',{'operationId':uid(),'content':[{'type':'text','text':'Before'}],'mentions':[bot]})
        job=(await self.request('POST','/executions/claim',{'operationId':uid(),'executorId':'worker'},actor=bot))['execution']
        await self.request('POST',path+'/messages',{'operationId':uid(),'content':[{'type':'text','text':'Queued'}],'mentions':[bot]})
        await self.request('POST',f'/conversations/{other}/messages',{'operationId':uid(),'content':[{'type':'text','text':'Separate'}],'mentions':[bot]})
        snap=await self.request('GET',path+'/snapshot')
        rev=snap['room']['revision']
        form={'operationId':uid(),'expectedRevision':rev}
        await self.request('POST',path+'/dissolve',form,user=self.other,status=403)
        await self.request('POST',path+'/dissolve',form,actor=bot,status=403)
        await self.request('POST',path+'/dissolve',dict(form,expectedRevision=rev+1),status=409)
        receipt=await self.request('POST',path+'/dissolve',form)
        self.assertEqual(receipt['revision'],rev+1)
        self.assertEqual(receipt['dissolvedBy'],self.owner['actorId'])
        self.assertEqual(await self.request('POST',path+'/dissolve',form),receipt)
        await self.request('POST',path+'/dissolve',{'operationId':uid(),'expectedRevision':rev+1},status=409)
        after=await self.request('GET',path+'/snapshot',user=self.other)
        self.assertTrue(after['room']['archived'])
        self.assertEqual(after['room']['dissolved_at'],receipt['dissolvedAt'])
        self.assertEqual(len(after['messages']),2)
        self.assertEqual({j['status'] for j in await self.request('GET',path+'/executions')},{'cancelled'})
        await self.request('PATCH',path,{'operationId':uid(),'expectedRevision':rev+1,'archived':False},status=409)
        await self.request('POST',path+'/messages',{'operationId':uid(),'content':[{'type':'text','text':'Late'}],'mentions':[]},user=self.other,status=409)
        await self.request('POST',path+'/messages/'+msg['id']+'/reactions',{'operationId':uid(),'emoji':'👍','present':True},status=409)
        await self.request('POST',path+'/executions/'+job['id'],{'operationId':uid(),'executorId':'worker','epoch':job['epoch'],'action':'complete','content':[{'type':'text','text':'Late'}]},actor=bot,status=409)
        event=(await self.request('GET',f'/changes?scope=conversation:{room}&after={snap["cursor"]}'))['changes'][-1]
        self.assertEqual((event['type'],event['data']),('conversation.updated',receipt))
        other_job=(await self.request('POST','/executions/claim',{'operationId':uid(),'executorId':'worker'},actor=bot))['execution']
        self.assertEqual(other_job['conversation_id'],other)
        await self.member(room,'leave',self.other['actorId'],user=self.other)
        await self.request('GET',path+'/snapshot',user=self.other,status=403)
        await self.request('POST',path+'/list-state',{'operationId':uid(),'expectedRevision':0,'hidden':True},user=self.other)
        await self.client.close()
        self.client=TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.assertEqual((await self.request('GET',path+'/snapshot'))['room']['dissolved_at'],receipt['dissolvedAt'])
        await self.request('GET',path+'/snapshot',user=self.other,status=403)

    async def test_migrate_previous_member_without_granting_history_access(self):
        room=await self.room('Legacy')
        self.join_fixture(room,self.other)
        store=Store(self.path)
        try:
            with store.transaction(True):
                store.emit('actor:'+self.other['actorId'],'membership.changed',room)
        finally: store.db.close()
        await self.member(room,'leave',self.other['actorId'],user=self.other)
        await self.client.close()
        store=Store(self.path)
        try:
            with store.transaction(True):
                store.db.execute('DELETE FROM room_account_history')
                store.db.execute("DELETE FROM selfhost_chat_migrations WHERE name='room-account-history-v1'")
        finally: store.db.close()
        self.client=TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        await self.request('GET',f'/conversations/{room}/snapshot',user=self.other,status=403)
        result=await self.request('POST',f'/conversations/{room}/list-state',{'operationId':uid(),'expectedRevision':0,'hidden':True},user=self.other)
        self.assertTrue(result['hidden'])

class DissolvedProject(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=mgmt.ArchivedMilestones.asyncSetUp
    fixture=mgmt.ArchivedMilestones.fixture
    bot=mgmt.ArchivedMilestones.bot
    new_room=mgmt.ArchivedMilestones.new_room
    api=mgmt.ArchivedMilestones.api
    claim=mgmt.ArchivedMilestones.claim
    trigger=mgmt.ArchivedMilestones.trigger
    do_recruit=mgmt.ArchivedMilestones.do_recruit
    cmd=mgmt.ArchivedMilestones.cmd
    role=mgmt.ArchivedMilestones.role
    done=mgmt.ArchivedMilestones.done

    async def test_dissolve_cancels_project_plan_and_retires_worker(self):
        await self.cmd('start')
        lead=await self.claim(self.lead_token)
        await self.do_recruit(self.lead_token,lead,['engineering'])
        eng,job=await self.role('engineering')
        route=f'/v1/conversations/{self.room}'
        headers={'Authorization':'Bearer '+self.owner_token}
        async with self.client.get(route+'/snapshot',headers=headers) as res:
            self.assertEqual(res.status,200)
            rev=(await res.json())['room']['revision']
        async with self.client.post(route+'/dissolve',headers=headers,json={'operationId':uid(),'expectedRevision':rev}) as res:
            self.assertEqual(res.status,200,await res.text())
        result=await self.api(self.reader,self.route)
        self.assertEqual(result['state'],'cancelled')
        self.assertEqual(result['reason'],'conversation dissolved')
        await self.cmd('resume',status=409)
        await self.api(eng,'runner/executions/'+job['id']+'/context?executorId=worker&epoch='+str(job['epoch']),status=401)
        self.assertIsNone(await self.claim(self.lead_token))

@unittest.skipUnless(find_spec('cryptography'),'Install requirements-invitations.txt')
class DissolvedInvites(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=members.RevokedInvitation.asyncSetUp
    request=base.ChatContract.request
    room=base.ChatContract.room
    member=members.MemberManagement.member

    async def test_dissolution_revokes_all_links_including_former_member(self):
        room=await self.room('Invitation')
        path=f'/conversations/{room}'
        token=(await self.request('POST',path+'/invite-links',{'operationId':uid()}))['token']
        await self.request('POST','/invite-links/accept',{'operationId':uid(),'token':token},user=self.other)
        await self.member(room,'leave',self.other['actorId'],user=self.other)
        rev=(await self.request('GET',path+'/snapshot'))['room']['revision']
        await self.request('POST',path+'/dissolve',{'operationId':uid(),'expectedRevision':rev})
        await self.request('POST','/invite-links/preview',{'token':token},user=self.other,status=404)
        await self.request('POST','/invite-links/accept',{'operationId':uid(),'token':token},user=self.other,status=404)
        await self.request('GET',path+'/snapshot',user=self.other,status=403)
        await self.request('POST',path+'/invite-links',{'operationId':uid()},status=409)
