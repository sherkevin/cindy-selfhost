"""Consent, compatibility and pre-enrollment migration for personal signup."""
from pathlib import Path
import tempfile
import unittest

from auth import CODE_SECONDS
from store import ApiError, Store


class PersonalSignup(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.file = Path(temp.name) / "identity.sqlite"
        self.store = Store(self.file)
        self.addCleanup(lambda: self.store.db.close())
        self.auth = self.store.auth
        self.email = "new-user@example.invalid"
        self.clock = 1_800_000_000
        self.auth.clock = lambda: self.clock

    def prove(self, confirm=True):
        _,_,code = self.auth.request_code(self.email,"peer")
        return self.auth.verify({"email":self.email,"code":code,"deviceId":"mobile","clientType":"mobile",
                                 "capabilities":["signup_confirmation_v1"] if confirm else []},"peer")

    def test_opt_in_and_abandoned_confirmation(self):
        self.assertIsNone(self.auth.request_code(self.email,"unregistered"))
        self.clock += 61
        self.auth.public_signup = True
        request = self.prove()
        self.assertEqual(request["status"],"signup_required")
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM actors").fetchone()[0],0)
        self.clock += CODE_SECONDS
        with self.assertRaises(ApiError):
            self.auth.signup({"deviceId":"mobile","signupTicket":request["signupTicket"]})
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM login_emails").fetchone()[0],0)

    def test_concurrent_enrollment_reuses_the_existing_identity(self):
        self.auth.public_signup = True
        result = self.prove()
        created = self.auth.enroll(self.email,"Invited engineer")
        pair = self.auth.signup({"deviceId":"mobile","signupTicket":result["signupTicket"]})
        self.assertEqual(pair["membership"]["id"],created["actorId"])
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM actors").fetchone()[0],1)

    def test_old_client_gets_existing_success_shape(self):
        self.auth.public_signup = True
        pair = self.prove(confirm=False)
        self.assertEqual(pair["status"],"ok")
        self.assertEqual(self.store.authenticate(pair["accessToken"]),pair["membership"]["id"])

    def test_old_schema_opens_with_previously_issued_sessions(self):
        self.auth.enroll(self.email,"Existing person")
        previous = self.prove()
        self.store.db.executescript("""DROP TABLE login_codes;
            CREATE TABLE login_codes(email TEXT PRIMARY KEY REFERENCES login_emails(email),nonce TEXT NOT NULL,
              proof BLOB NOT NULL,expires INTEGER NOT NULL,attempts INTEGER NOT NULL DEFAULT 0);""")
        self.store.db.close()
        self.store = Store(self.file)
        self.store.auth.clock = lambda: self.clock
        self.assertEqual(self.store.authenticate(previous["accessToken"]),previous["membership"]["id"])
        self.assertEqual(self.store.db.execute("PRAGMA foreign_key_list(login_codes)").fetchall(),[])


class SignupHttpContract(unittest.IsolatedAsyncioTestCase):
    """Exercise the same public HTTP request shape used by the v0.1.150 clients."""

    async def asyncSetUp(self):
        import os
        import queue
        from unittest.mock import patch
        from aiohttp.test_utils import TestClient, TestServer
        from server import build_app

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.mail = queue.Queue()
        self.email = "new@example.invalid"
        with patch.dict(os.environ, {"OPEN_CINDY_EMAIL_SIGNUP": "1"}):
            app = build_app(Path(directory.name) / "state.sqlite", delivery=lambda email, code: self.mail.put((email, code)))
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def call(self, method, path, body=None, token=None, status=200):
        headers = {"Authorization": "Bearer " + token} if token else {}
        async with self.client.request(method, path, json=body, headers=headers) as response:
            self.assertEqual(response.status, status, await response.text())
            if status == 200 and path.startswith("/api/"):
                self.assertEqual(response.headers.get("Cache-Control"), "no-store")
            return await response.json()

    async def proof(self, email, device):
        import asyncio
        await self.call("POST", "/api/auth/email/request-code", {"email": email})
        mailbox, code = await asyncio.to_thread(self.mail.get, True, 2)
        self.assertEqual(mailbox, email)
        return await self.call("POST", "/api/auth/email/verify-code", {
            "email": email, "code": code, "deviceId": device, "clientType": "mobile",
            "capabilities": ["signup_confirmation_v1"],
        })

    async def test_confirmed_signup_device_binding_replay_refresh_and_isolation(self):
        proof = await self.proof(self.email, "device-a")
        self.assertEqual(proof["status"], "signup_required")
        self.assertNotIn("accessToken", proof)
        self.assertNotIn("refreshToken", proof)
        ticket = proof["signupTicket"]
        await self.call("POST", "/api/auth/signup", {"signupTicket": ticket, "deviceId": "other-device"}, status=401)
        pair = await self.call("POST", "/api/auth/signup", {"signupTicket": ticket, "deviceId": "device-a"})
        self.assertEqual(pair["status"], "ok")
        await self.call("POST", "/api/auth/signup", {"signupTicket": ticket, "deviceId": "device-a"}, status=401)
        actor = pair["membership"]["id"]
        self.assertEqual((await self.call("GET", "/v1/me", token=pair["accessToken"]))["actor"]["id"], actor)
        await self.call("POST", "/v1/conversations", {"operationId": "private-room", "kind": "group", "name": "Private project", "participants": []}, token=pair["accessToken"])
        other = await self.proof("other@example.invalid", "device-b")
        second = await self.call("POST", "/api/auth/signup", {"signupTicket": other["signupTicket"], "deviceId": "device-b"})
        self.assertNotEqual(second["membership"]["id"], actor)
        self.assertEqual(await self.call("GET", "/v1/conversations", token=second["accessToken"]), [])
        refreshed = await self.call("POST", "/api/auth/refresh", {"refreshToken": pair["refreshToken"], "deviceId": "device-a"})
        await self.call("GET", "/v1/me", token=pair["accessToken"], status=401)
        self.assertEqual((await self.call("GET", "/v1/me", token=refreshed["accessToken"]))["actor"]["id"], actor)
        await self.call("POST", "/api/auth/logout", {}, token=refreshed["accessToken"])
        await self.call("GET", "/v1/me", token=refreshed["accessToken"], status=401)
