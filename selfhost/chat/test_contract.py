import asyncio
import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from server import build_app
from store import Store


class ChatContract(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)/"test.sqlite"
        store = Store(self.path)
        self.owner = store.create_user("Example owner")
        self.other = store.create_user("Other account")
        store.db.close()
        self.client = TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def request(self, method, path, body=None, *, user=None, actor=None, status=200):
        user = self.owner if user is None else user
        headers = {"Authorization":"Bearer "+user["token"]}
        if actor:
            headers["X-Chat-Actor"] = actor
        async with self.client.request(method, "/v1"+path, json=body, headers=headers) as response:
            data = await response.json()
            self.assertEqual(response.status,status,data)
            if status != 200:
                self.assertIsInstance(data["error"]["code"],str)
            return data

    async def bot(self):
        return (await self.request("POST","/actors",{"operationId":"register-1","kind":"bot",
                                    "externalId":"example-agent", "name":"Example engineer"}))["id"]

    async def room(self, suffix, bots=()):
        return (await self.request("POST","/conversations",{"operationId":"create-"+suffix,
                "name":suffix,"kind":"group","participants":list(bots)}))["id"]

    @staticmethod
    def text(op, text, **options):
        return dict(operationId=op,content=[{"type":"text","text":text}],mentions=[],**options)

    async def test_desktop_profile_refresh_and_one_bot_name_across_two_rooms(self):
        bot = await self.bot()
        rooms = [await self.room(name,[bot]) for name in ("Planning","Review")]
        outsider = self.other
        refreshed = await self.request("POST","/profile/refresh")
        self.assertEqual(refreshed["actor"]["id"],self.owner["actorId"])
        target = "/actors/"+bot+"/profile"
        form = {"name":"Independent reviewer","avatar":"cindy://avatar/preset/cindy","avatarSource":None}
        result = await self.request("POST",target,form)
        self.assertEqual(result["id"], bot)
        for room in rooms:
            scope = "conversation:"+room
            state = await self.request("GET","/conversations/"+room+"/snapshot")
            member = next(m for m in state["members"] if m["id"] == bot)
            self.assertEqual((member["displayName"],member["avatar"]),(form["name"],form["avatar"]))
            before = state["cursor"]
            await self.request("POST",target,form)
            changes = await self.request("GET","/changes?scope="+scope+"&after="+before)
            self.assertEqual(changes["changes"],[])
        await self.request("POST",target,form,user=outsider,status=403)
        await self.request("POST",target,form,actor=bot,status=403)
        await self.request("POST",target,dict(form,avatar="https://other.example/portrait.png"),status=400)
        empty = await self.request("POST",target,dict(form,avatar=None))
        self.assertIsNone(empty["avatar"])

    async def test_identity_and_cross_account_boundaries(self):
        bot = await self.bot()
        room = await self.room("example",[bot])
        self.assertEqual((await self.request("GET","/me"))["actor"]["id"],self.owner["actorId"])
        actors = await self.request("GET","/actors",user=self.other)
        self.assertEqual([a["id"] for a in actors],[self.other["actorId"]])
        self.assertEqual(await self.request("GET","/conversations",user=self.other),[])
        for resource in ("snapshot","members","messages","plans","executions"):
            await self.request("GET",f"/conversations/{room}/{resource}",user=self.other,status=403)
        await self.request("GET",f"/changes?scope=conversation:{room}",user=self.other,status=403)
        await self.request("POST",f"/conversations/{room}/messages",self.text("foreign","blocked"),
                           user=self.other,actor=bot,status=403)
        await self.request("GET","/actors",user={"token":"invalid"},status=401)

    async def test_reactions_by_actor_persist_and_remain_scoped_to_the_room(self):
        bot = await self.bot()
        room = await self.room("with reactions", [bot])
        other_room = await self.room("different room")
        messages = f"/conversations/{room}/messages"
        posted = await self.request("POST", messages, self.text("post", "Review"))
        path = f"{messages}/{posted['id']}"
        reacts = path + "/reactions"
        add = {"operationId": "add", "emoji": "👍", "present": True}
        await self.request("POST", reacts, add, actor=bot)
        await self.request("POST", reacts, add, actor=bot)
        await self.request("POST", reacts, dict(add, operationId="same-state"), actor=bot)
        await self.request("GET", reacts+"?emoji=👍", user=self.other, status=403)
        await self.request("GET", reacts.replace(room, other_room)+"?emoji=👍", status=404)
        self.assertEqual((await self.request("GET", path))["reactions"], [{"emoji":"👍","count":1,"me":False}])
        await self.request("POST", reacts, add)
        snapshot = await self.request("GET", f"/conversations/{room}/snapshot")
        self.assertEqual(snapshot["messages"][0]["reactions"], [{"emoji":"👍","count":2,"me":True}])
        ids = sorted([bot, self.owner["actorId"]])
        first = await self.request("GET", reacts+"?emoji=👍&limit=1")
        self.assertEqual(first, [{"actor_id":ids[0]}])
        second = await self.request("GET", reacts+"?emoji=👍&limit=1&after="+ids[0])
        self.assertEqual(second, [{"actor_id":ids[1]}])
        await self.request("POST", reacts, dict(add, operationId="remove", present=False))
        events = await self.request("GET", f"/changes?scope=conversation:{room}")
        self.assertEqual(sum(c["type"] == "reaction.changed" for c in events["changes"]), 3)
        store = Store(self.path)
        try:
            self.assertEqual(store.page(room, {}, bot)[0]["reactions"], [{"emoji":"👍","count":1,"me":True}])
        finally:
            store.db.close()

    async def test_membership_and_two_groups(self):
        bot = await self.bot()
        first,second = await self.room("first",[bot]),await self.room("second")
        members = f"/conversations/{second}/members"
        self.assertEqual(len(await self.request("GET",members)),1)
        await self.request("POST",members,{"operationId":"add","actorId":bot,"action":"invite"})
        roster = await self.request("GET",members)
        self.assertEqual({r["id"] for r in roster},{self.owner["actorId"],bot})
        msg = await self.request("POST",f"/conversations/{first}/messages",self.text("one","first only"),actor=bot)
        self.assertEqual(msg["authorId"],bot)
        await self.request("GET",f"/conversations/{second}/messages/{msg['id']}",status=404)
        await self.request("POST",f"/conversations/{second}/messages",
                           self.text("invalid-thread","cross-room root",threadRootId=msg["id"]),status=404)
        await self.request("POST",members,{"operationId":"remove","actorId":bot,"action":"remove"})
        await self.request("POST",f"/conversations/{second}/messages",self.text("late","late"),actor=bot,status=403)
        self.assertEqual(len(await self.request("GET",f"/conversations/{first}/messages")),1)

    async def test_concurrent_retries_and_reopen(self):
        room = await self.room("retry")
        path = f"/conversations/{room}/messages"
        body = self.text("same-send","run once")
        same = await asyncio.gather(*(self.request("POST",path,body) for _ in range(8)))
        self.assertEqual(len({m["id"] for m in same}),1)
        await self.request("POST",path,self.text("same-send","changed"),status=409)
        await asyncio.gather(*(self.request("POST",path,self.text(f"other-{i}",str(i))) for i in range(8)))
        page = await self.request("GET",path+"?limit=2")
        self.assertEqual([m["seq"] for m in page],["9","8"])
        self.assertEqual([m["seq"] for m in await self.request("GET",path+"?limit=2&before=8")],["7","6"])
        await self.client.close()
        self.client = TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.assertEqual((await self.request("POST",path,body))["id"],same[0]["id"])
        self.assertEqual(len(await self.request("GET",path)),9)

    async def test_ws_delivery_reconnect_and_snapshots(self):
        room = await self.room("wire")
        base = f"/conversations/{room}"
        before = await self.request("GET",base+"/snapshot")
        scope = "conversation:"+room
        async def subscribe(after):
            socket = await self.client.ws_connect("/v1/ws")
            await socket.send_json({"type":"auth","token":self.owner["token"]})
            ready = await socket.receive_json(timeout=2)
            self.assertEqual(ready, {"type":"ready", "actorId":self.owner["actorId"]})
            await socket.send_json({"type":"subscribe","scope":scope,"after":after})
            return socket
        ws = await subscribe(before["cursor"])
        first = await self.request("POST",base+"/messages",self.text("shared-message","hello"))
        update = await ws.receive_json(timeout=3)
        self.assertEqual(update["changes"][0]["data"]["message"]["id"],first["id"])
        await ws.send_json({"type":"ack","scope":scope,"cursor":update["cursor"]})
        await ws.close()
        reply = await self.request("POST",base+"/messages",self.text("reply","thread only",threadRootId=first["id"]))
        ws = await subscribe(update["cursor"])
        replay = await ws.receive_json(timeout=3)
        self.assertIn(reply["id"],[c["entityId"] for c in replay["changes"]])
        await ws.close()
        persisted = await self.request("GET",f"/changes?scope={scope}&after={update['cursor']}")
        self.assertEqual(persisted["changes"],replay["changes"])
        self.assertEqual([m["id"] for m in await self.request("GET",base+"/messages")],[first["id"]])
        self.assertEqual([m["id"] for m in await self.request("GET",base+"/messages?threadRootId="+first["id"])],[reply["id"]])
        await self.request("POST",base+"/read",{"operationId":"read-1","readSeq":"1"})
        self.assertEqual((await self.request("GET",base+"/snapshot"))["reads"],[{"thread_key":"main","read_seq":"1"}])

    async def test_unsupported_or_malformed_payloads_fail_closed(self):
        room = await self.room("validation")
        base = f"/conversations/{room}/messages"
        await self.request("POST",base,{"operationId":"a","content":[{"type":"media","mediaId":"unknown"}]},status=400)
        # The parity hint is understood now; only its documented values are allowed.
        accepted = await self.request("POST",base,self.text("b","plan",planningMode="auto"))
        self.assertEqual(accepted["content"][0]["text"],"plan")
        await self.request("POST",base,self.text("b2","plan",planningMode="manual"),status=400)
        await self.request("POST",base,self.text("d","plan",deferExecution="yes"),status=400)
        await self.request("POST",base,{"operationId":"c","content":[{"type":"text","text":"x"}],"mentions":[{}]},status=400)
        await self.request("GET",base+"?before=foo",status=400)
        # Only the accepted parity message is stored; every malformed payload left nothing.
        self.assertEqual([m["content"][0]["text"] for m in await self.request("GET",base)],["plan"])

    async def test_stock_runner_optional_locator_fallback_and_text_limit(self):
        bot = await self.bot()
        room = await self.room("fallback",[bot])
        path = f"/conversations/{room}/messages"
        body = self.text("reply-with-locator","x"*16000)
        card = {"type":"card","namespace":"cindy.work-record","schemaRevision":1}
        body["content"].append(card)
        error = await self.request("POST",path,body,actor=bot,status=400)
        self.assertEqual(error["error"]["code"],"INVALID_PARAMS")
        body["content"].pop()
        accepted = await self.request("POST",path,body,actor=bot)
        self.assertEqual(accepted["seq"],"1")
        await self.request("POST",path,self.text("exceeds-human-limit","x"*8001),status=400)


if __name__ == "__main__":
    unittest.main()
