"""Targeted regression: an imported media record can be linked only by its uploader."""
import asyncio
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "chat"))

from aiohttp.test_utils import TestClient, TestServer
from server import build_app
from store import Store, uid


class FakeObjects:
    quota = 1024 * 1024


async def main():
    with tempfile.TemporaryDirectory() as root:
        db = os.path.join(root, "chat.sqlite")
        store = Store(db)
        try:
            owner = store.create_user("S10 import owner")
            other = store.create_user("S10 unrelated account")
            with store.transaction(True):
                bot = store.register_bot(owner["actorId"], {"kind": "bot", "name": "Partner",
                                                             "externalId": uid()})["id"]
                room = store.create_room(owner["actorId"], {"kind": "group", "name": "Attachments",
                                                            "participants": [bot]})["id"]
                row = store.media.reserve(room, owner["actorId"],
                                          {"operationId": "link-op", "name": "note.txt",
                                           "type": "text/plain", "size": 4}, 1024 * 1024,
                                          int(__import__("time").time()))
                store.db.execute("UPDATE chat_media SET version='v1' WHERE id=?", (row["id"],))
        finally:
            store.db.close()
        app = build_app(db, objects=FakeObjects())
        async with TestClient(TestServer(app)) as client:
            headers = {"Authorization": "Bearer " + owner["token"]}
            wrong = await client.post(f"/v1/conversations/{room}/media/{row['id']}/link",
                                      json={"operationId": "wrong-op"}, headers=headers)
            assert wrong.status == 409, await wrong.text()
            linked = await client.post(f"/v1/conversations/{room}/media/{row['id']}/link",
                                       json={"operationId": "link-op"}, headers=headers)
            assert linked.status == 200, await linked.text()
            check = Store(db)
            try:
                assert check.db.execute("SELECT linked FROM chat_media WHERE id=?",
                                        (row["id"],)).fetchone()[0] == 1
            finally:
                check.db.close()
            other_headers = {"Authorization": "Bearer " + other["token"]}
            denied = await client.post(f"/v1/conversations/{room}/media/{row['id']}/link",
                                       json={"operationId": "link-op"}, headers=other_headers)
            assert denied.status == 403, await denied.text()
        print("media link wrong-op=409 owner=200 outsider=403 linked=1")


asyncio.run(main())
