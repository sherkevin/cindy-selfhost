"""Exercise normal history import and replay for an isolated companion."""
import json,unittest
import test_discussion_parity as parity
class PartnerHistory(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=parity.DiscussionParity.asyncSetUp
    bot,request,direct=parity.DiscussionParity.bot,parity.DiscussionParity.request,parity.DiscussionParity.direct
    async def test_history_stream(self):
        room=await self.direct(await self.bot())
        path='/conversations/'+room+'/import'
        messages=[dict(sourceId='history-'+str(i),authorId=self.owner['actorId'],
                       createdAt='2026-01-04T08:12:00+00:00',content=[{'type':'text','text':'record '+str(i)+' x'*2450}]) for i in range(40)]
        body=dict(operationId='history-first',messages=messages)
        raw=json.dumps(body).encode()
        self.assertTrue(190*1024<len(raw)<220*1024)
        async def stream():
            for i in range(0,len(raw),16384):yield raw[i:i+16384]
        async with self.client.post('/v1'+path,data=stream(),headers={'Content-Type':'application/json','Authorization':'Bearer '+self.owner['token']}) as res:
            self.assertEqual(res.status,200)
            self.assertEqual((await res.json())['imported'],len(messages))
        body['operationId']='history-repeat'
        self.assertEqual((await self.request('POST',path,body))['imported'],0)
if __name__=='__main__':unittest.main(defaultTest='PartnerHistory')
