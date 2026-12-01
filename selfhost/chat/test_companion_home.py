"""Companion main-computer ownership: compare-and-set with the original client contract."""
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

import test_contract as existing
from server import build_app
from store import Store, uid


class CompanionHome(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = existing.ChatContract.asyncSetUp
    request = existing.ChatContract.request
    text = staticmethod(existing.ChatContract.text)

    async def register_bot(self, user, name):
        return (await self.request("POST","/actors",{"operationId":uid(),"kind":"bot",
                "externalId":uid(),"name":name},user=user))["id"]

    async def set_home(self, actor, home, expected, *, user=None, status=200):
        return await self.request("PATCH",f"/actors/{actor}",
            {"homeDeviceId":home,"expectedHomeDeviceId":expected},user=user,status=status)

    async def view_of(self, actor, user=None):
        actors = await self.request("GET","/actors",user=user)
        return next(a for a in actors if a["id"] == actor)

    async def test_first_registration_claims_an_empty_home(self):
        bot = await self.register_bot(self.owner,"Cloud companion")
        self.assertIsNone((await self.view_of(bot))["homeDeviceId"])
        self.assertEqual(await self.set_home(bot,"laptop",None),{"homeDeviceId":"laptop"})
        self.assertEqual((await self.view_of(bot))["homeDeviceId"],"laptop")
        # The account's own actor carries the same field.
        me = await self.request("GET","/me")
        self.assertIn("homeDeviceId",me["actor"])

    async def test_repeating_the_same_claim_is_idempotent(self):
        bot = await self.register_bot(self.owner,"Repeat")
        await self.set_home(bot,"laptop",None)
        self.assertEqual(await self.set_home(bot,"laptop","laptop"),{"homeDeviceId":"laptop"})
        self.assertEqual((await self.view_of(bot))["homeDeviceId"],"laptop")

    async def test_a_losing_device_is_told_the_winner_and_changes_nothing(self):
        bot = await self.register_bot(self.owner,"Racy")
        await self.set_home(bot,"laptop",None)
        # Second computer still believes the home is empty.
        lost = await self.set_home(bot,"desktop",None,status=409)
        self.assertEqual(lost["error"]["code"],"HOME_DEVICE_CONFLICT")
        self.assertEqual(lost["error"]["details"]["homeDeviceId"],"laptop")
        self.assertEqual((await self.view_of(bot))["homeDeviceId"],"laptop")

    async def test_a_deliberate_move_needs_the_current_value(self):
        bot = await self.register_bot(self.owner,"Movable")
        await self.set_home(bot,"laptop",None)
        self.assertEqual(await self.set_home(bot,"desktop","laptop"),{"homeDeviceId":"desktop"})
        self.assertEqual((await self.view_of(bot))["homeDeviceId"],"desktop")
        # The computer that still believes it owns the companion is refused.
        stale = await self.set_home(bot,"laptop","laptop",status=409)
        self.assertEqual(stale["error"]["details"]["homeDeviceId"],"desktop")

    async def test_a_home_can_be_released_back_to_empty(self):
        bot = await self.register_bot(self.owner,"Releasable")
        await self.set_home(bot,"laptop",None)
        self.assertEqual(await self.set_home(bot,None,"laptop"),{"homeDeviceId":None})
        self.assertIsNone((await self.view_of(bot))["homeDeviceId"])
        # Released means claimable again by whichever computer asks first.
        self.assertEqual(await self.set_home(bot,"desktop",None),{"homeDeviceId":"desktop"})

    async def test_retiring_travels_the_same_comparison(self):
        bot = await self.register_bot(self.owner,"Retirable")
        await self.set_home(bot,"laptop",None)
        # A copy on the computer that no longer owns the companion cannot retire it.
        lost = await self.request("PATCH",f"/actors/{bot}",
            {"disabled":True,"homeDeviceId":"desktop","expectedHomeDeviceId":"desktop"},status=409)
        self.assertEqual(lost["error"]["code"],"HOME_DEVICE_CONFLICT")
        self.assertFalse((await self.view_of(bot))["disabled"])
        # The home computer retires it, and the companion stops writing.
        retired = await self.request("PATCH",f"/actors/{bot}",
            {"disabled":True,"homeDeviceId":"laptop","expectedHomeDeviceId":"laptop"})
        self.assertEqual(retired,{"homeDeviceId":"laptop"})
        self.assertTrue((await self.view_of(bot))["disabled"])
        room = (await self.request("POST","/conversations",{"operationId":uid(),"name":"After retirement",
            "kind":"group","participants":[]}))["id"]
        refused = await self.request("POST",f"/conversations/{room}/messages",
            self.text(uid(),"Still here?"),actor=bot,status=403)
        self.assertEqual(refused["error"]["code"],"ACTOR_DISABLED")

    async def test_only_the_owners_companion_can_be_claimed(self):
        bot = await self.register_bot(self.owner,"Mine")
        denied = await self.set_home(bot,"hijacker",None,user=self.other,status=403)
        self.assertEqual(denied["error"]["code"],"ACTOR_NOT_OWNED")
        self.assertIsNone((await self.view_of(bot))["homeDeviceId"])
        # A human account is not a companion and carries no home.
        human = await self.set_home(self.owner["actorId"],"laptop",None,status=403)
        self.assertEqual(human["error"]["code"],"ACTOR_NOT_OWNED")

    async def test_bad_shapes_are_rejected_before_any_write(self):
        bot = await self.register_bot(self.owner,"Strict")
        for body in ({"homeDeviceId":"laptop"},
                     {"homeDeviceId":"laptop","expectedHomeDeviceId":None,"extra":1},
                     {"homeDeviceId":"","expectedHomeDeviceId":None},
                     {"homeDeviceId":5,"expectedHomeDeviceId":None}):
            rejected = await self.request("PATCH",f"/actors/{bot}",body,status=400)
            self.assertEqual(rejected["error"]["code"],"INVALID_PARAMS")
        self.assertIsNone((await self.view_of(bot))["homeDeviceId"])
        missing = await self.set_home("does-not-exist","laptop",None,status=404)
        self.assertEqual(missing["error"]["code"],"ACTOR_NOT_FOUND")

    async def test_the_account_sees_the_move_on_its_change_stream(self):
        bot = await self.register_bot(self.owner,"Tracked")
        start = int((await self.request("GET","/changes?scope=actor:"+self.owner["actorId"]))["cursor"])
        await self.set_home(bot,"laptop",None)
        batch = await self.request("GET","/changes?scope=actor:"+self.owner["actorId"]+f"&after={start}")
        moved = [c for c in batch["changes"] if c["type"] == "actor.updated" and c["entityId"] == bot]
        self.assertEqual(len(moved),1)
        self.assertEqual(moved[0]["data"]["homeDeviceId"],"laptop")
        # Another account's stream never carries it, and it cannot read this one at all.
        other = await self.request("GET","/changes?scope=actor:"+self.other["actorId"],user=self.other)
        self.assertEqual(other["changes"],[])
        await self.request("GET","/changes?scope=actor:"+self.owner["actorId"],user=self.other,status=403)


class DeviceBoundClaim(unittest.IsolatedAsyncioTestCase):
    """A first claim names the computer the caller is signed in on."""

    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)/"device.sqlite"
        store = Store(self.path)
        self.actor = store.auth.enroll("device@example.test","Device owner")["actorId"]
        self.token = store.auth.personal_login(self.actor,"laptop-a","desktop",
                                               int(time.time()))["accessToken"]
        self.key = store.create_user("Key account")
        store.db.close()
        self.client = TestClient(TestServer(build_app(self.path)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def request(self, method, path, body=None, *, token=None, status=200):
        headers = {"Authorization":"Bearer "+(token or self.token)}
        async with self.client.request(method,"/v1"+path,json=body,headers=headers) as response:
            data = await response.json()
            self.assertEqual(response.status,status,data)
            return data

    async def bot(self, token=None):
        return (await self.request("POST","/actors",{"operationId":uid(),"kind":"bot",
                "externalId":uid(),"name":"Laptop companion"},token=token))["id"]

    async def home_of(self, bot, token=None):
        return next(a for a in await self.request("GET","/actors",token=token)
                    if a["id"] == bot)["homeDeviceId"]

    async def test_me_names_the_device_and_advertises_the_capability(self):
        me = await self.request("GET","/me")
        self.assertEqual(me["deviceId"],"laptop-a")
        # The client compares this one with true, not with a version number.
        self.assertIs(me["capabilities"]["companionHome"],True)
        # An account key belongs to no device, so a client cannot mistake it for a computer.
        self.assertIsNone((await self.request("GET","/me",token=self.key["token"]))["deviceId"])

    async def test_a_first_claim_names_the_signed_in_computer(self):
        bot = await self.bot()
        self.assertIsNone(await self.home_of(bot))
        self.assertEqual(await self.request("PATCH",f"/actors/{bot}",
            {"homeDeviceId":"laptop-a","expectedHomeDeviceId":None}),{"homeDeviceId":"laptop-a"})
        self.assertEqual(await self.home_of(bot),"laptop-a")

    async def test_a_first_claim_cannot_name_another_computer(self):
        bot = await self.bot()
        refused = await self.request("PATCH",f"/actors/{bot}",
            {"homeDeviceId":"someone-elses-computer","expectedHomeDeviceId":None},status=403)
        self.assertEqual(refused["error"]["code"],"HOME_DEVICE_MISMATCH")
        self.assertIsNone(await self.home_of(bot))
        # This computer still claims it normally afterwards.
        self.assertEqual(await self.request("PATCH",f"/actors/{bot}",
            {"homeDeviceId":"laptop-a","expectedHomeDeviceId":None}),{"homeDeviceId":"laptop-a"})

    async def test_a_move_may_name_another_computer(self):
        bot = await self.bot()
        await self.request("PATCH",f"/actors/{bot}",
            {"homeDeviceId":"laptop-a","expectedHomeDeviceId":None})
        # Handing the companion to another computer quotes the home the caller saw.
        self.assertEqual(await self.request("PATCH",f"/actors/{bot}",
            {"homeDeviceId":"desktop-b","expectedHomeDeviceId":"laptop-a"}),{"homeDeviceId":"desktop-b"})
        self.assertEqual(await self.home_of(bot),"desktop-b")
        # A first claim from this computer is now a lost race, not a silent re-claim.
        lost = await self.request("PATCH",f"/actors/{bot}",
            {"homeDeviceId":"laptop-a","expectedHomeDeviceId":None},status=409)
        self.assertEqual(lost["error"]["details"]["homeDeviceId"],"desktop-b")

    async def test_an_account_key_without_a_session_device_is_unchanged(self):
        bot = await self.bot(token=self.key["token"])
        self.assertEqual(await self.request("PATCH",f"/actors/{bot}",
            {"homeDeviceId":"anywhere","expectedHomeDeviceId":None},token=self.key["token"]),
            {"homeDeviceId":"anywhere"})
        self.assertEqual(await self.home_of(bot,token=self.key["token"]),"anywhere")


class HomeColumnMigration(unittest.TestCase):
    def test_an_older_database_gains_the_column_in_place(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"old.db"
            raw = sqlite3.connect(path)
            raw.executescript("""CREATE TABLE actors (
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, kind TEXT NOT NULL,
                name TEXT NOT NULL, external TEXT, UNIQUE(owner,external));""")
            raw.execute("INSERT INTO actors VALUES('a','a','human','Owner',NULL)")
            raw.commit(); raw.close()
            store = Store(path)
            try:
                columns = {row[1] for row in store.db.execute("PRAGMA table_info(actors)")}
                self.assertIn("home_device",columns)
                self.assertIn("disabled",columns)
                self.assertIsNone(store.actor("a")["home_device"])
                self.assertEqual(store.actor("a")["disabled"],0)
            finally:
                store.db.close()


if __name__ == "__main__":
    unittest.main()
