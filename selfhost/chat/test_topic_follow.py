"""Topic follow state and read positions are independent and durable."""
import unittest
from aiohttp.test_utils import TestClient, TestServer
import test_contract as contract
from server import build_app
from store import Store, uid

class TopicFollow(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = contract.ChatContract.asyncSetUp
    request = contract.ChatContract.request
    room = contract.ChatContract.room
    text = staticmethod(contract.ChatContract.text)

    async def make_topic(self, room):
        p = f"/conversations/{room}/messages"
        root = await self.request("POST", p, self.text(uid(), "topic"))
        reply = await self.request("POST", p, self.text(uid(), "reply", threadRootId=root["id"]))
        return root, reply

    async def follow(self, room, root, **kwargs):
        user = kwargs.pop("user", None)
        status = kwargs.pop("status", 200)
        body = dict(operationId=uid(), threadRootId=root, readSeq="0", following=True)
        body.update(kwargs)
        return await self.request("POST", f"/conversations/{room}/read", body, user=user, status=status)

    async def states(self, room, user=None):
        snap = await self.request("GET", f"/conversations/{room}/snapshot", user=user)
        return {r["thread_key"]:r for r in snap["reads"]}, snap

    async def test_follow_read_restart_and_member_isolation(self):
        room = await self.room("Topic state")
        root, reply = await self.make_topic(room)
        st = Store(self.path)
        try:
            with st.transaction(True):
                st.db.execute("INSERT INTO members VALUES(?,?,'member')", (room,self.other["actorId"]))
        finally:
            st.db.close()
        key = root["id"]
        await self.follow(room,key,user=self.other,readSeq=reply["seq"])
        reads,snap = await self.states(room,self.other)
        self.assertEqual(reads[key],dict(thread_key=key,read_seq="0",following=True))
        self.assertIn(reply["id"], {m["id"] for m in snap["messages"]})
        own,_ = await self.states(room)
        self.assertNotIn(key,own)
        path = f"/conversations/{room}/read"
        await self.request("POST",path,dict(operationId=uid(),threadRootId=key,readSeq=reply["seq"]),user=self.other)
        await self.follow(room,key,user=self.other,following=False)
        await self.client.close()
        self.client=TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        reads,_ = await self.states(room,self.other)
        self.assertEqual(reads[key],dict(thread_key=key,read_seq=reply["seq"],following=False))
        await self.follow(room,key,user=self.other)
        reads,_ = await self.states(room,self.other)
        self.assertEqual(reads[key],dict(thread_key=key,read_seq=reply["seq"],following=True))
        await self.request("POST",f"/conversations/{room}/members",dict(operationId=uid(),action="remove",actorId=self.other["actorId"]))
        await self.follow(room,key,user=self.other,status=403)
        await self.request("GET",f"/conversations/{room}/snapshot",user=self.other,status=403)

    async def test_follow_rejects_invalid_root_and_nonmember(self):
        room = await self.room("Allowed")
        other_room = await self.room("Separate")
        root,reply = await self.make_topic(room)
        foreign,_ = await self.make_topic(other_room)
        await self.follow(room,root["id"],user=self.other,status=403)
        await self.follow(room,foreign["id"],status=404)
        await self.follow(room,reply["id"],status=400)
        await self.follow(room,root["id"],following="yes",status=400)
        await self.follow(room,None,status=400)
        reads,_ = await self.states(room)
        self.assertEqual(reads,{})
