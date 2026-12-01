"""The personal group notification setting is durable and independent of read state."""
import unittest
import test_contract as contract
from aiohttp.test_utils import TestClient, TestServer
from server import build_app
from store import Store, uid

class GroupNotifications(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = contract.ChatContract.asyncSetUp
    request = contract.ChatContract.request
    room = contract.ChatContract.room
    bot = contract.ChatContract.bot
    text = staticmethod(contract.ChatContract.text)

    async def restart(self):
        await self.client.close()
        self.client = TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def set_mode(self, room, mode, status=200, **options):
        return await self.request("POST",f"/conversations/{room}/read",
            dict(operationId=uid(),readSeq="0",notificationMode=mode,**options),status=status)

    async def read_state(self, room, user=None):
        return await self.request("GET",f"/conversations/{room}/snapshot",user=user)

    async def test_restart_and_legacy_read_migration(self):
        room = await self.room("Old read store")
        p = f"/conversations/{room}"
        msg = await self.request("POST",p+"/messages",self.text(uid(),"Before upgrade"))
        await self.request("POST",p+"/read",dict(operationId=uid(),readSeq=msg["seq"]))
        await self.client.close()
        import sqlite3
        with sqlite3.connect(self.path) as db:
            db.execute("ALTER TABLE reads DROP COLUMN notification_mode")
        await self.restart()
        self.assertEqual((await self.read_state(room))["reads"],[dict(thread_key="main",read_seq=msg["seq"])])
        r = await self.set_mode(room,"none")
        self.assertEqual(r["readSeq"],msg["seq"])
        self.assertTrue(r["muted"])
        await self.restart()
        self.assertEqual((await self.read_state(room))["reads"],[
            dict(thread_key="main",read_seq=msg["seq"],muted=True,notification_scope=None)])
        await self.request("POST",p+"/read",dict(operationId=uid(),readSeq="0"))
        self.assertTrue((await self.read_state(room))["reads"][0]["muted"])
        r = await self.set_mode(room,"all")
        self.assertFalse(r["muted"])
        self.assertEqual(r["notificationScope"],"all")

    async def test_notification_never_advances_read_or_mutates_topic(self):
        room = await self.room("Independent cursors")
        p = f"/conversations/{room}"
        root = await self.request("POST",p+"/messages",self.text(uid(),"Root"))
        reply = await self.request("POST",p+"/messages",self.text(uid(),"Reply",threadRootId=root["id"]))
        await self.request("POST",p+"/read",dict(operationId=uid(),readSeq="0",threadRootId=root["id"],following=True))
        r = await self.request("POST",p+"/read",dict(operationId=uid(),readSeq=reply["seq"],notificationMode="mentions"))
        self.assertEqual(r["readSeq"],"0")
        self.assertEqual({r["thread_key"]:r for r in (await self.read_state(room))["reads"]}[root["id"]],
            dict(thread_key=root["id"],read_seq="0",following=True))
        await self.set_mode(room,"none",status=400,threadRootId=root["id"])
        await self.set_mode(room,"none",status=400,following=True)
        await self.set_mode(room,None,status=400)
        await self.set_mode(room,["all"],status=400)

    async def test_direct_and_revoked_member_rejected(self):
        bot = await self.bot()
        direct = (await self.request("POST","/conversations",dict(operationId=uid(),kind="direct",
            name="Direct",participants=[bot],sourceId=bot)))["id"]
        await self.set_mode(direct,"none",status=400)
        room = await self.room("Revocation")
        st = Store(self.path)
        try:
            with st.transaction(True):
                st.db.execute("INSERT INTO members VALUES(?,?,'member')",(room,self.other["actorId"]))
        finally:
            st.db.close()
        p = f"/conversations/{room}"
        await self.request("POST",p+"/read",dict(operationId=uid(),readSeq="0",notificationMode="none"),user=self.other)
        self.assertEqual((await self.read_state(room))["reads"],[])
        await self.request("POST",p+"/members",dict(operationId=uid(),action="remove",actorId=self.other["actorId"]))
        await self.request("POST",p+"/read",dict(operationId=uid(),readSeq="0",notificationMode="all"),user=self.other,status=403)
        await self.request("GET",p+"/snapshot",user=self.other,status=403)
