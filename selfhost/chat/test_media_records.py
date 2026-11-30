import tempfile
import time
import unittest
from pathlib import Path

from media import LINK_SECONDS, UPLOAD_SECONDS
from store import ApiError, Store, uid


class AttachmentRecords(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name)/"fixture.sqlite")
        self.addCleanup(self.store.db.close)
        self.owner = self.store.create_user("Owner")["actorId"]
        self.bot = self.store.register_bot(self.owner,{"kind":"bot","name":"Engineer","externalId":uid()})["id"]
        self.room = self.store.create_room(self.owner,{"kind":"group","name":"Media","participants":[self.bot]})["id"]
        self.other = self.store.create_room(self.owner,{"kind":"group","name":"Other"})["id"]
        self.now = int(time.time())
        self.body = {"operationId":uid(),"name":"small.txt","type":"text/plain","size":10}

    def reserve(self, body=None, quota=20, stamp=None):
        with self.store.transaction(True):
            return self.store.media.reserve(self.room,self.owner,body or self.body,quota,stamp or self.now)

    def test_retry_limits_and_expiry(self):
        first = self.reserve()
        self.assertEqual(self.reserve()["id"],first["id"])
        for body, quota, stamp, code in (
                (dict(self.body, size=9),20,self.now,"OPERATION_CONFLICT"),
                (dict(self.body, operationId=uid()),19,self.now,"MEDIA_QUOTA_EXCEEDED"),
                (self.body,20,self.now+UPLOAD_SECONDS,"UPLOAD_EXPIRED")):
            with self.assertRaises(ApiError) as error:
                self.reserve(body,quota,stamp)
            self.assertEqual(error.exception.code,code)

    def test_unlinked_bytes_stay_private_and_stale_reservations_cannot_be_revived(self):
        media_id = self.reserve()["id"]
        data = {"content":[{"type":"media","mediaId":media_id,"caption":"Test"}]}
        with self.store.transaction(True):
            self.store.db.execute("UPDATE chat_media SET version='test-version' WHERE id=?",(media_id,))
        for room, actor, expected in ((self.room,self.bot,403),(self.other,self.owner,404)):
            with self.assertRaises(ApiError) as error, self.store.transaction(True):
                self.store.post(room,actor,data)
            self.assertEqual(error.exception.status,expected)
        # Linking and posting roll back together if another content block is invalid.
        with self.assertRaises(ApiError), self.store.transaction(True):
            self.store.post(self.room,self.owner,{"content":[*data["content"],{"type":"unknown"}]})
        self.assertFalse(self.store.media.get(self.room,media_id)["linked"])
        self.store.db.execute("UPDATE chat_media SET created=created-? WHERE id=?",(LINK_SECONDS+1,media_id))
        with self.assertRaises(ApiError) as error, self.store.transaction(True):
            self.store.post(self.room,self.owner,data)
        self.assertEqual(error.exception.code,"UPLOAD_EXPIRED")
