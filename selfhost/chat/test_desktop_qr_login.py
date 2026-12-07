"""Protocol checks for the P0 desktop sign-in approved from the mobile web page."""
import secrets
import sys
import tempfile
import types
import unittest
from pathlib import Path

# The focused protocol tests do not need aiohttp.  Keep them runnable on a
# developer machine that only has the standard library plus the repository's
# existing PyJWT dependency; the repository test environment imports the real
# module because it is already installed there.
try:  # pragma: no cover - exercised by the repository test environment
    import aiohttp  # noqa: F401
except ModuleNotFoundError:  # pragma: no cover - focused local run
    aiohttp = types.ModuleType("aiohttp")
    aiohttp.web = types.SimpleNamespace()
    sys.modules["aiohttp"] = aiohttp

import jwt

from auth import REFRESH_SECONDS
from desktop_qr_login import DesktopQrLogin, TTL, verifier_hash
from store import ApiError, Store, uid


class DesktopQrState(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "chat.sqlite"
        self.clock = 1_900_000_000
        self.connect()
        self.addCleanup(lambda: self.store.db.close())
        self.actor = self.store.auth.enroll("desktop-qr@example.invalid", "Owner")["actorId"]
        self.web = self.web_session("web-device")

    def connect(self):
        self.store = Store(self.path)
        self.store.auth.clock = lambda: self.clock
        self.flow = DesktopQrLogin(self.store.auth, "cn")

    def web_session(self, device="web-device", actor=None):
        with self.store.transaction(True):
            return self.store.auth.issue(
                uid(),
                actor or self.actor,
                device,
                self.clock,
                self.clock + REFRESH_SECONDS,
                client="web",
                method="email",
            )

    def desktop_session(self, device="desktop-1"):
        with self.store.transaction(True):
            return self.store.auth.issue(
                uid(),
                self.actor,
                device,
                self.clock,
                self.clock + REFRESH_SECONDS,
                client="desktop",
                method="email",
            )

    def begin(self, device="desktop-1", secret=None):
        secret = secret or secrets.token_urlsafe(32)
        with self.store.transaction(True):
            created = self.flow.create(
                {
                    "pollSecretHash": verifier_hash(secret),
                    "clientType": "desktop",
                    "deviceId": device,
                    "deviceName": "Workstation",
                    "platform": "linux",
                },
                self.clock,
            )
        return created, secret

    def claim(self, created, token=None):
        with self.store.transaction(True):
            return self.flow.claim(
                created["handoffId"],
                token if token is not None else self.web["accessToken"],
                {"scanToken": created["scanToken"]},
                self.clock,
            )

    def decide(self, created, approve=True, token=None):
        with self.store.transaction(True):
            return self.flow.decide(
                created["handoffId"],
                token if token is not None else self.web["accessToken"],
                {"scanToken": created["scanToken"], "approve": approve},
                self.clock,
            )

    def poll(self, created, secret):
        with self.store.transaction(True):
            return self.flow.poll(
                created["handoffId"],
                {"pollSecret": secret},
                self.clock,
            )

    def cancel(self, created, secret):
        with self.store.transaction(True):
            return self.flow.cancel(
                created["handoffId"],
                {"pollSecret": secret},
                self.clock,
            )

    def test_official_mobile_page_assets_are_present_and_do_not_embed_a_token(self):
        deploy = Path(__file__).resolve().parents[1] / "deploy"
        from desktop_qr_login import PAGE_FILES
        for path, (filename, _content_type) in PAGE_FILES.items():
            self.assertTrue((deploy / filename).is_file(), path)
        html = (deploy / "device-sign-in.html").read_text(encoding="utf-8")
        self.assertIn("扫码登录", html)
        self.assertNotIn("cindy_desktop=", html)
        self.assertIn('/device-sign-in/app.mjs', html)
        for filename in ("device-sign-in-app.mjs", "device-sign-in-core.mjs"):
            source = (deploy / filename).read_text(encoding="utf-8")
            self.assertNotIn("scanToken=", source)

    def test_success_is_single_use_and_duplicate_claim_is_rejected(self):
        created, secret = self.begin()
        inspected = self.flow.inspect(
            created["handoffId"], {"scanToken": created["scanToken"]}, self.clock
        )
        self.assertEqual(inspected["status"], "pending")
        self.assertEqual(inspected["deviceName"], "Workstation")
        self.assertEqual(inspected["platform"], "linux")

        self.assertEqual(self.claim(created)["status"], "claimed")
        with self.assertRaises(ApiError) as duplicate:
            self.claim(created)
        self.assertEqual((duplicate.exception.status, duplicate.exception.code),
                         (409, "QR_LOGIN_STATE_CONFLICT"))
        other_web = self.web_session("second-web", self.store.auth.enroll(
            "second@example.invalid", "Second")["actorId"])
        with self.assertRaises(ApiError) as duplicate_other:
            self.claim(created, token=other_web["accessToken"])
        self.assertEqual((duplicate_other.exception.status, duplicate_other.exception.code),
                         (409, "QR_LOGIN_STATE_CONFLICT"))

        self.assertEqual(self.decide(created)["status"], "approved")
        outcome = self.poll(created, secret)
        self.assertEqual(outcome["status"], "approved")
        pair = outcome["outcome"]
        self.assertEqual(pair["membership"]["id"], self.actor)
        claims = jwt.decode(pair["accessToken"], options={"verify_signature": False})
        self.assertEqual(claims["amr"], ["qr"])
        self.assertEqual(self.store.auth.access(pair["accessToken"])["actor"], self.actor)

        self.assertEqual(self.poll(created, secret), {"status": "expired"})
        with self.assertRaises(ApiError):
            self.claim(created)

        rotated = self.store.auth.refresh(
            {"refreshToken": pair["refreshToken"], "deviceId": "desktop-1"}
        )
        self.assertEqual(rotated["membership"]["id"], self.actor)

    def test_real_web_email_session_claims_and_approves(self):
        created, secret = self.begin()
        job = self.store.auth.request_code("desktop-qr@example.invalid", "127.0.0.1")
        self.assertIsNotNone(job)
        _, _, code = job
        pair = self.store.auth.verify(
            {
                "email": "desktop-qr@example.invalid",
                "code": code,
                "deviceId": "phone-web",
                "clientType": "web",
                "capabilities": ["signup_confirmation_v1"],
            },
            "127.0.0.1",
        )
        self.assertEqual(pair["status"], "ok")
        self.assertEqual(pair["membership"]["email"], "desktop-qr@example.invalid")
        with self.store.transaction(True):
            self.assertEqual(
                self.flow.claim(
                    created["handoffId"],
                    pair["accessToken"],
                    {"scanToken": created["scanToken"]},
                    self.clock,
                )["status"],
                "claimed",
            )
        with self.store.transaction(True):
            self.assertEqual(
                self.flow.decide(
                    created["handoffId"],
                    pair["accessToken"],
                    {"scanToken": created["scanToken"], "approve": True},
                    self.clock,
                )["status"],
                "approved",
            )
        self.assertEqual(self.poll(created, secret)["outcome"]["membership"]["email"],
                         "desktop-qr@example.invalid")

    def test_timeout_cancel_and_wrong_proofs_are_rejected(self):
        created, secret = self.begin()
        self.clock += TTL
        self.assertEqual(
            self.flow.inspect(created["handoffId"], {"scanToken": created["scanToken"]}, self.clock)["status"],
            "expired",
        )
        with self.assertRaises(ApiError) as expired:
            self.claim(created)
        self.assertEqual((expired.exception.status, expired.exception.code), (410, "QR_LOGIN_EXPIRED"))
        self.assertEqual(self.poll(created, secret), {"status": "expired"})

        other, other_secret = self.begin("desktop-2")
        self.assertEqual(self.cancel(other, other_secret)["status"], "cancelled")
        self.assertEqual(self.poll(other, other_secret), {"status": "cancelled"})
        with self.assertRaises(ApiError):
            self.claim(other)

        fresh, fresh_secret = self.begin("desktop-3")
        with self.assertRaises(ApiError) as wrong_scan:
            self.flow.inspect(fresh["handoffId"], {"scanToken": "x" * 43}, self.clock)
        self.assertEqual((wrong_scan.exception.status, wrong_scan.exception.code), (401, "INVALID_QR_LOGIN"))
        with self.assertRaises(ApiError):
            self.poll(fresh, "y" * 43)
        with self.assertRaises(ApiError):
            self.cancel(fresh, "z" * 43)

    def test_unauthorized_and_wrong_session_requests_are_rejected(self):
        created, secret = self.begin()
        with self.assertRaises(ApiError) as no_token:
            self.claim(created, token="")
        self.assertEqual((no_token.exception.status, no_token.exception.code), (401, "INVALID_TOKEN"))

        desktop = self.desktop_session()
        with self.assertRaises(ApiError) as wrong_client:
            self.claim(created, token=desktop["accessToken"])
        self.assertEqual((wrong_client.exception.status, wrong_client.exception.code),
                         (403, "QR_LOGIN_WEB_REQUIRED"))
        with self.assertRaises(ApiError) as wrong_token:
            self.claim(created, token="not-a-session")
        self.assertEqual((wrong_token.exception.status, wrong_token.exception.code),
                         (401, "INVALID_TOKEN"))

        # A second browser account cannot decide a request claimed by the first.
        other_actor = self.store.auth.enroll("other@example.invalid", "Other")["actorId"]
        other_web = self.web_session("other-web", other_actor)
        with self.assertRaises(ApiError) as wrong_actor:
            self.decide(created, token=other_web["accessToken"])
        self.assertEqual((wrong_actor.exception.status, wrong_actor.exception.code),
                         (409, "QR_LOGIN_STATE_CONFLICT"))

        self.assertEqual(self.claim(created)["status"], "claimed")
        with self.assertRaises(ApiError):
            self.decide(created, token=other_web["accessToken"])

    def test_revoked_approving_session_never_issues_a_desktop_token(self):
        created, secret = self.begin()
        self.claim(created)
        self.decide(created, approve=True)
        self.store.auth.logout(self.web["accessToken"])
        self.assertEqual(self.poll(created, secret), {"status": "expired"})


if __name__ == "__main__":
    unittest.main()
