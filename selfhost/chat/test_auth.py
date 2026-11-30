import asyncio
import queue
import tempfile
import time
import unittest
from pathlib import Path

import jwt
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from auth import ACCESS_SECONDS, CODE_SECONDS
from auth_http import SmtpDelivery
from server import build_app
from store import ApiError, Store


class PersonalLogin(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)/"state.sqlite"
        store = Store(self.path)
        self.email, self.name = "example@example.test", "Project owner"
        self.actor = store.auth.enroll(self.email,self.name)["actorId"]
        store.db.close()
        self.mail = queue.Queue()
        self.client = TestClient(TestServer(build_app(self.path,delivery=lambda e,c:self.mail.put((e,c)))))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def call(self, method, path, body=None, token=None, status=200):
        headers = {"Authorization":"Bearer "+token} if token else {}
        async with self.client.request(method,path,json=body,headers=headers) as response:
            self.assertEqual(response.status,status,await response.text())
            if status == 200 and path.startswith("/api/"):
                self.assertEqual(response.headers.get("Cache-Control"),"no-store")
            if status == 429:
                self.assertGreater(int(response.headers["Retry-After"]),0)
            return await response.json()

    async def code(self):
        self.assertEqual(await self.call("POST","/api/auth/email/request-code",{"email":self.email}),
                         {"status":"sent"})
        email,code = await asyncio.to_thread(self.mail.get,True,2)
        self.assertEqual(email,self.email)
        self.assertRegex(code,r"^[0-9]{6}$")
        return code

    def verify(self, code, status=200, device="desktop-1"):
        return self.call("POST","/api/auth/email/verify-code",{"email":self.email, "code":code,
            "deviceId":device, "clientType":"desktop"},status=status)

    async def test_personal_lifecycle_reaches_chat_and_revokes_existing_sockets(self):
        providers = await self.call("GET","/api/auth/providers")
        self.assertEqual(providers,{"region":"global","attribution":"email","email":True,"phone":False,"social":[]})
        self.assertEqual(await self.call("POST","/api/auth/discovery",{"email":self.email}),
                         {"methods":[{"type":"email_code"}]})
        code = await self.code()
        pair = await self.verify(code)
        access,refresh = pair["accessToken"],pair["refreshToken"]
        self.assertEqual(pair["membership"]["id"],self.actor)
        info = await self.call("GET","/api/me",token=access)
        self.assertEqual(info["membership"]["id"],info["passportId"])
        self.assertEqual(info["identities"],[info["membership"]])
        self.assertGreater(jwt.decode(access,options={"verify_signature":False})["exp"],time.time())
        await self.verify(code,401)
        self.assertEqual((await self.call("GET","/v1/me",token=access))["actor"]["id"],self.actor)
        ws = await self.client.ws_connect("/v1/ws")
        await ws.send_json({"type":"auth","token":access})
        self.assertEqual(await ws.receive_json(),{"type":"ready","actorId":self.actor})
        bad = await self.call("POST","/api/auth/refresh",{"refreshToken":refresh,"deviceId":"someone-else"},status=401)
        self.assertEqual(bad["error"]["code"],"DEVICE_MISMATCH")
        new = await self.call("POST","/api/auth/refresh",{"refreshToken":refresh,"deviceId":"desktop-1"})
        self.assertNotEqual(new["accessToken"],access)
        self.assertNotEqual(new["refreshToken"],refresh)
        await self.call("POST","/api/auth/refresh",{"refreshToken":refresh,"deviceId":"desktop-1"},status=401)
        await self.call("GET","/v1/me",token=access,status=401)
        self.assertEqual((await ws.receive(timeout=2)).type,WSMsgType.CLOSE)
        await ws.close()
        ws = await self.client.ws_connect("/v1/ws")
        await ws.send_json({"type":"auth","token":new["accessToken"]})
        self.assertEqual((await ws.receive_json())["type"],"ready")
        self.assertEqual(await self.call("POST","/api/auth/logout",{},token=new["accessToken"]),{"status":"ok"})
        self.assertEqual((await ws.receive(timeout=2)).type,WSMsgType.CLOSE)
        await ws.close()
        await self.call("GET","/api/me",token=new["accessToken"],status=401)
        await self.call("POST","/api/auth/refresh",{"refreshToken":new["refreshToken"],"deviceId":"desktop-1"},status=401)

    async def test_cooldown_guess_limit_and_non_disclosure(self):
        unknown = "unregistered@example.test"
        self.assertEqual(await self.call("POST","/api/auth/email/request-code",{"email":unknown}),{"status":"sent"})
        code = await self.code()
        self.assertTrue(self.mail.empty())
        for email in (self.email,unknown):
            await self.call("POST","/api/auth/email/request-code",{"email":email},status=429)
        wrong = "000000" if code != "000000" else "999999"
        for _ in range(5):
            await self.verify(wrong,401)
        await self.verify(code,401)
        await self.call("POST","/api/auth/email/verify-code",{"email":unknown,"code":"123456",
                       "deviceId":"other","clientType":"mobile"},status=401)
        self.assertEqual(self.mail.qsize(),0)

    async def test_invalid_credentials_and_profiles(self):
        await self.call("GET","/api/me",status=401)
        await self.call("GET","/v1/me",token="unsigned.test.token",status=401)
        await self.call("POST","/api/auth/email/request-code",{"email":"invalid\nheader"},status=400)
        await self.call("POST","/api/auth/sso/discovery",{"org":"example.test"},status=404)

    async def test_refresh_survives_service_restart(self):
        pair = await self.verify(await self.code())
        await self.client.close()
        self.client = TestClient(TestServer(build_app(self.path,delivery=lambda e,c:None)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.assertEqual((await self.call("GET","/v1/me",token=pair["accessToken"]))["actor"]["id"],self.actor)
        await self.call("POST","/api/auth/refresh",{"refreshToken":pair["refreshToken"],"deviceId":"desktop-1"})


class ExpiryAndTransport(unittest.TestCase):
    def test_otp_and_access_expire_under_authoritative_clock(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        auth = store.auth
        clock = [int(time.time())]
        auth.clock = lambda:clock[0]
        addr = "fixture@example.test"
        auth.enroll(addr,"Fixture")
        _,_,old = auth.request_code(addr,"peer")
        clock[0] += CODE_SECONDS
        body = {"email":addr,"code":old,"deviceId":"test","clientType":"web"}
        with self.assertRaises(ApiError):
            auth.verify(body,"peer")
        _,_,body["code"] = auth.request_code(addr,"peer")
        tokens = auth.verify(body,"peer")
        self.assertIsNotNone(auth.access(tokens["accessToken"]))
        clock[0] += ACCESS_SECONDS
        self.assertIsNone(auth.access(tokens["accessToken"]))
        successor = auth.refresh({"refreshToken":tokens["refreshToken"],"deviceId":"test"})
        self.assertIsNotNone(auth.access(successor["accessToken"]))

    def test_existing_alpha_account_can_enroll_and_revoke_every_credential(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        legacy = store.create_user("Existing")
        actor = legacy["actorId"]
        addr = "existing@example.test"
        store.auth.enroll(addr,actor=actor)
        _,_,code = store.auth.request_code(addr,"peer")
        pair = store.auth.verify({"code":code,"email":addr,"deviceId":"test","clientType":"web"},"peer")
        self.assertEqual(store.authenticate(legacy["token"]),actor)
        self.assertEqual(store.authenticate(pair["accessToken"]),actor)
        result = store.auth.revoke_all(actor)
        self.assertEqual((result["bootstrapKeysRevoked"],result["sessionsRevoked"]),(1,1))
        for t in (legacy["token"],pair["accessToken"]):
            with self.assertRaises(ApiError):
                store.authenticate(t)

    def test_plain_smtp_is_limited_to_loopback_without_credentials(self):
        env = {"OPEN_CINDY_SMTP_HOST":"192.0.2.2","OPEN_CINDY_SMTP_FROM":"app@example.test",
               "OPEN_CINDY_SMTP_MODE":"loopback"}
        with self.assertRaises(ValueError):
            SmtpDelivery(env)
        env.update(OPEN_CINDY_SMTP_HOST="127.0.0.1",OPEN_CINDY_SMTP_USER="a",OPEN_CINDY_SMTP_PASSWORD="b")
        with self.assertRaises(ValueError):
            SmtpDelivery(env)


if __name__ == "__main__":
    unittest.main()
