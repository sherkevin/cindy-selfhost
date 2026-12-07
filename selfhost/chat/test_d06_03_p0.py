"""Focused D06-03 P0 audit: unified account, logout and cross-account boundaries.

This is a fast state-level regression that can run with the standard library
plus the repository's PyJWT dependency.  The authoritative HTTP/SDK evidence is
still the two-client HTTPS suite in ``selfhost/tests/upstream_auth_isolation.py``
and the endpoint/logout observations in ``selfhost/tests/edge-receipt.json``.
"""
import sys
import tempfile
import types
import unittest
from pathlib import Path

# Keep this focused audit runnable without aiohttp; the real repository test
# environment imports the installed dependency normally.
try:  # pragma: no cover - exercised when aiohttp is installed
    import aiohttp  # noqa: F401
except ModuleNotFoundError:  # pragma: no cover - lightweight local run
    aiohttp = types.ModuleType("aiohttp")
    aiohttp.web = types.SimpleNamespace()
    sys.modules["aiohttp"] = aiohttp

from store import ApiError, Store


class P0AccountBoundary(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "p0.sqlite")
        self.addCleanup(self.store.db.close)
        self.accounts = []
        for index, email in enumerate(("p0-a@example.invalid", "p0-b@example.invalid")):
            actor = self.store.auth.enroll(email, f"P0 account {index}")["actorId"]
            job = self.store.auth.request_code(email, "127.0.0.1")
            self.assertIsNotNone(job)
            _, _, code = job
            pair = self.store.auth.verify(
                {
                    "email": email,
                    "code": code,
                    "deviceId": f"p0-device-{index}",
                    "clientType": "desktop",
                },
                "127.0.0.1",
            )
            self.assertEqual(pair["status"], "ok")
            self.assertEqual(pair["membership"]["email"], email)
            self.accounts.append({"email": email, "actor": actor, "pair": pair})

    def test_login_logout_refresh_and_cross_account_credentials_are_isolated(self):
        first, second = self.accounts
        self.assertNotEqual(first["actor"], second["actor"])
        self.assertNotEqual(
            first["pair"]["membership"]["id"], second["pair"]["membership"]["id"]
        )
        self.assertEqual(
            self.store.authenticate(first["pair"]["accessToken"]), first["actor"]
        )
        self.assertEqual(
            self.store.authenticate(second["pair"]["accessToken"]), second["actor"]
        )

        with self.store.transaction(True):
            first_room = self.store.create_room(
                first["actor"],
                {"kind": "group", "operationId": "p0-a", "name": "P0 A", "participants": []},
            )["id"]
            second_room = self.store.create_room(
                second["actor"],
                {"kind": "group", "operationId": "p0-b", "name": "P0 B", "participants": []},
            )["id"]
        self.assertNotEqual(first_room, second_room)
        self.assertEqual(self.store.role(first_room, first["actor"]), "owner")
        for room, actor in ((first_room, second["actor"]), (second_room, first["actor"])):
            with self.assertRaises(ApiError) as denied:
                self.store.role(room, actor)
            self.assertEqual((denied.exception.status, denied.exception.code), (403, "NOT_MEMBER"))

        rotated = self.store.auth.refresh(
            {"refreshToken": first["pair"]["refreshToken"], "deviceId": "p0-device-0"}
        )
        self.assertEqual(rotated["membership"]["id"], first["actor"])
        self.assertNotEqual(rotated["accessToken"], first["pair"]["accessToken"])
        self.assertIsNone(self.store.auth.access(first["pair"]["accessToken"]))
        with self.assertRaises(ApiError) as old_refresh:
            self.store.auth.refresh(
                {"refreshToken": first["pair"]["refreshToken"], "deviceId": "p0-device-0"}
            )
        self.assertEqual(
            (old_refresh.exception.status, old_refresh.exception.code),
            (401, "INVALID_REFRESH_TOKEN"),
        )
        self.assertEqual(
            self.store.authenticate(second["pair"]["accessToken"]), second["actor"]
        )

        self.store.auth.logout(rotated["accessToken"])
        with self.assertRaises(ApiError) as logged_out:
            self.store.authenticate(rotated["accessToken"])
        self.assertEqual(
            (logged_out.exception.status, logged_out.exception.code),
            (401, "INVALID_TOKEN"),
        )
        self.assertEqual(
            self.store.authenticate(second["pair"]["accessToken"]), second["actor"]
        )


if __name__ == "__main__":
    unittest.main()
