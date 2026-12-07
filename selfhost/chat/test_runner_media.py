"""Real Chat Server media grants for the image-understanding runner.

The test uses the production media, message, supervisor and runner routes with
an in-memory S3-compatible fixture.  It covers the positive attachment path and
the permission/error counterexamples required for P0.
"""

import io
from pathlib import Path
import tempfile
import unittest
from urllib.parse import urlsplit

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from media import install_media
from runner_api import RUNNER_ROUTE, RunnerAPI
from server import build_app
from store import Store, uid
from supervisor import Supervisor

PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic-image"
TEXT = b"synthetic text"


class FakeObjects:
    public = "https://media.example.invalid"
    quota = 1024 * 1024
    bucket = "fixture-bucket"

    def __init__(self):
        self.bytes = {}

    def upload(self, row, now):
        return "https://upload.example.invalid/" + row["id"]

    def seal(self, row):
        return "version-1"

    def open(self, row, byte_range):
        data = self.bytes[row["id"]]
        if byte_range:
            raise AssertionError("runner test does not use ranges")
        return {"Body": io.BytesIO(data), "ContentLength": len(data), "ContentType": row["mime"]}


class RunnerMediaHTTP(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "test.sqlite"
        self.store = Store(self.path)
        self.addCleanup(self.store.db.close)
        self.control = Supervisor(self.store)
        self.runners = RunnerAPI(self.store)
        self.owner = self.store.create_user("Owner")
        owner = self.owner["actorId"]
        with self.store.transaction(True):
            self.bot = self.store.register_bot(owner, {"kind": "bot", "externalId": "engineer", "name": "Engineer"})["id"]
            self.other_bot = self.store.register_bot(owner, {"kind": "bot", "externalId": "reviewer", "name": "Reviewer"})["id"]
            self.project = self.control.create_project(owner, "Media project", [self.bot, self.other_bot])["projectId"]
            self.room = self.control.create_room(self.control.project(self.project), {
                "name": "Image room", "leaderId": self.bot, "memberIds": [self.bot, self.other_bot],
            })["roomId"]
            self.grant, self.token = self.runners.grant(self.project, self.bot)
        self.objects = FakeObjects()
        # Install the same additive runner_media helper on the test's Store so
        # direct grant checks can share the production MediaRecords logic.
        install_media(web.Application(), self.store, self.objects)
        self.client = await self.open_service()
        self.auth = {"Authorization": "Bearer " + self.owner["token"]}

    async def open_service(self):
        client = TestClient(TestServer(build_app(self.path, objects=self.objects)))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def request(self, method, path, *, status=200, headers=None, body=None, params=None):
        kwargs = {"headers": headers or self.auth}
        if body is not None:
            kwargs["json"] = body
        if params is not None:
            kwargs["params"] = params
        async with self.client.request(method, path, **kwargs) as response:
            value = await response.json()
            self.assertEqual(response.status, status, value)
            return value

    async def upload(self, name, mime, data):
        reserved = await self.request("POST", f"/v1/conversations/{self.room}/media", body={
            "operationId": uid(), "name": name, "type": mime, "size": len(data),
        })
        self.objects.bytes[reserved["id"]] = data
        await self.request("POST", f"/v1/conversations/{self.room}/media/{reserved['id']}/complete", body={
            "operationId": "seal:" + reserved["id"],
        })
        return reserved["id"]

    async def post_image(self, media_id, text="Read the image"):
        return await self.request("POST", f"/v1/conversations/{self.room}/messages", body={
            "operationId": uid(),
            "content": [{"type": "text", "text": text},
                        {"type": "media", "mediaId": media_id, "caption": "synthetic.png"}],
            "mentions": [self.bot],
        })

    async def claim_and_context(self):
        claimed = await self.request("POST", RUNNER_ROUTE + "/claim", headers={"Authorization": "Bearer " + self.token},
                                     body={"executorId": "worker", "operationId": "claim-1"})
        execution = claimed["execution"]
        context = await self.request(
            "GET", RUNNER_ROUTE + "/executions/" + execution["id"] + "/context",
            headers={"Authorization": "Bearer " + self.token},
            body=None,
            params={"executorId": "worker", "epoch": str(execution["epoch"])},
        )
        return execution, context

    async def test_image_grant_is_room_scoped_and_readable(self):
        image = await self.upload("synthetic.png", "image/png", PNG)
        message = await self.post_image(image)
        _execution, context = await self.claim_and_context()
        self.assertEqual(context["message"]["id"], message["id"])
        media = context["message"]["media"]
        self.assertEqual(len(media), 1)
        self.assertEqual((media[0]["mediaId"], media[0]["type"], media[0]["size"]),
                         (image, "image/png", len(PNG)))
        self.assertNotIn("error", media[0])
        parsed = urlsplit(media[0]["url"])
        self.assertEqual(parsed.hostname, "media.example.invalid")
        path = parsed.path + ("?" + parsed.query if parsed.query else "")
        async with self.client.get(path) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(await response.read(), PNG)
            self.assertEqual(response.headers["Content-Type"], "image/png")
        # Removing the companion invalidates the old signed grant on the next read.
        self.store.db.execute("DELETE FROM members WHERE room=? AND actor=?", (self.room, self.bot))
        async with self.client.get(path) as response:
            self.assertEqual(response.status, 403)

    async def test_tampered_expired_and_cross_room_grants_are_refused(self):
        image = await self.upload("synthetic.png", "image/png", PNG)
        await self.post_image(image)
        _, context = await self.claim_and_context()
        parsed = urlsplit(context["message"]["media"][0]["url"])
        path = parsed.path + "?" + parsed.query
        async with self.client.get(path.replace("signature=", "signature=bad")) as response:
            self.assertEqual(response.status, 403)
        # The media row belongs to this room; a different room cannot look it up.
        async with self.client.get(path.replace(f"/{self.room}/", "/" + uid() + "/")) as response:
            self.assertEqual(response.status, 403)
        # A correctly signed grant whose expiry has passed is still refused.
        expired = self.store.media.runner_media(
            self.room, self.bot, [context["message"]], now=int(__import__("time").time()) - 120
        )[0]
        expired_path = urlsplit(expired["url"]).path + "?" + urlsplit(expired["url"]).query
        async with self.client.get(expired_path) as response:
            self.assertEqual(response.status, 403)

    async def test_non_image_is_reported_without_a_grant_and_unsupported_image_fails(self):
        text = await self.upload("synthetic.txt", "text/plain", TEXT)
        await self.post_image(text)
        _, context = await self.claim_and_context()
        media = context["message"]["media"]
        self.assertEqual(len(media), 1)
        self.assertEqual(media[0]["type"], "text/plain")
        self.assertNotIn("error", media[0])
        self.assertNotIn("url", media[0])

        # An unsupported image is a stable error, not a silent mention-only turn.
        media_id = "77777777-7777-4777-8777-777777777777"
        self.objects.bytes[media_id] = b"<svg></svg>"
        self.store.db.execute(
            "INSERT INTO chat_media(id,room,actor,op,fingerprint,name,mime,bytes,created,version,linked) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,1)",
            (media_id, self.room, self.owner["actorId"], uid(), "f", "image.svg",
             "image/svg+xml", 11, int(__import__("time").time()), "v1"))
        unsupported = self.store.media.runner_media(
            self.room, self.bot, [{"content": [{"type": "media", "mediaId": media_id}]}]
        )
        self.assertEqual(unsupported[0]["error"], "MEDIA_UNSUPPORTED")

    async def test_unavailable_storage_fails_closed(self):
        image = await self.upload("synthetic.png", "image/png", PNG)
        await self.post_image(image)
        # Rebuild the same database without an object store; the media row and
        # message still exist, but the runner context cannot mint a readable grant.
        await self.client.close()
        self.client = TestClient(TestServer(build_app(self.path, objects=None)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        _, context = await self.claim_and_context()
        media = context["message"]["media"]
        self.assertEqual(media[0]["error"], "MEDIA_STORAGE_UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()
