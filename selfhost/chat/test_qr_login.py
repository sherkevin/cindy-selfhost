"""QR session expiry, revocation and isolation across restarts."""
import secrets
import tempfile
import unittest
from pathlib import Path

from auth import REFRESH_SECONDS
from qr_login import QrLogin, TTL, verifier_hash
from store import ApiError, Store, uid


class QrState(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "chat.sqlite"
        self.clock = 1_900_000_000
        self.connect()
        self.addCleanup(lambda: self.store.db.close())
        self.actor = self.store.auth.enroll("qr@example.invalid", "Owner")["actorId"]
        self.owner = self.session("desktop")
        self.secret = secrets.token_urlsafe(32)

    def connect(self):
        self.store = Store(self.path)
        self.store.auth.clock = lambda: self.clock
        self.flow = QrLogin(self.store.auth, "cn")

    def session(self, client):
        return self.store.auth.issue(uid(),self.actor,uid(),self.clock,self.clock+REFRESH_SECONDS,
                                     client=client,method="email")["accessToken"]

    def begin(self):
        result = self.flow.create(self.owner,self.clock)
        self.assertEqual(result["region"],"cn")
        return result

    def claim(self, created):
        row = self.flow.row(created["handoffId"])
        self.flow.claim(row,{"scanToken":created["scanToken"],"pollSecretHash":verifier_hash(self.secret),
                             "clientType":"mobile","deviceId":"mobile"},self.clock)
        return self.flow.row(created["handoffId"])

    def test_expiry_across_restart_and_same_account_other_desktop(self):
        created = self.begin()
        row = self.claim(created)
        with self.assertRaises(ApiError):
            self.flow.issuer_action(self.session("desktop"),row,"decision",{"approve":True},self.clock)
        self.store.db.close()
        self.connect()
        row = self.flow.row(created["handoffId"])
        self.assertEqual(self.flow.issuer_action(self.owner,row,"state",{},self.clock)["status"],"claimed")
        self.clock += TTL
        self.assertEqual(self.flow.issuer_action(self.owner,row,"state",{},self.clock),{"status":"expired"})
        self.assertEqual(self.flow.poll(row,{"deviceId":"mobile","pollSecret":self.secret},self.clock),{"status":"expired"})
        with self.assertRaises(ApiError):
            self.flow.issuer_action(self.owner,row,"decision",{"approve":True},self.clock)

    def test_revoke_desktop_between_approval_and_redemption(self):
        created = self.begin()
        row = self.claim(created)
        self.flow.issuer_action(self.owner,row,"decision",{"approve":True},self.clock)
        self.store.auth.logout(self.owner)
        self.assertIsNone(self.flow.row(created["handoffId"]))
        self.assertEqual(self.flow.poll(None,{},self.clock),{"status":"expired"})

    def test_older_sessions_must_prove_desktop_signin_before_issuing_qr(self):
        legacy = self.store.auth.issue(uid(),self.actor,"legacy",self.clock,self.clock+REFRESH_SECONDS)
        with self.assertRaises(ApiError):
            self.flow.create(legacy["accessToken"],self.clock)
        with self.assertRaises(ApiError):
            self.flow.create(self.session("web"),self.clock)
