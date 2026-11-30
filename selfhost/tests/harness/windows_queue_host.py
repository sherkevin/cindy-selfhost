"""Linux side of the cross-host positive test. stdout is a private SSH control pipe."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time


async def run(chat, work):
    sys.path.insert(0, str(chat))
    from aiohttp import ClientSession
    from aiohttp.test_utils import TestServer
    from runner_api import RunnerAPI
    from server import build_app
    from store import Store, uid
    from supervisor import Supervisor
    path = work / "fixture.sqlite"
    store = Store(path)
    server = TestServer(build_app(path), host="127.0.0.1")
    challenge = "CROSS_" + secrets.token_hex(8).upper()
    try:
        control, runners = Supervisor(store), RunnerAPI(store)
        owner = store.create_user("Local fixture owner")
        with store.transaction(True):
            actor = store.register_bot(owner["actorId"], {"kind":"bot","name":"Review engineer",
                                                         "externalId":uid()})["id"]
            project = control.create_project(owner["actorId"], "Isolated cross-host test", [actor])["projectId"]
            _, manager = control.grant(project, "Fixture supervisor", "manager", 1)
            _, worker = runners.grant(project, actor, days=1)
        await server.start_server()
        url = str(server.make_url("/")).rstrip("/") + "/selfhost/v1/projects/" + project
        async with ClientSession(headers={"Authorization":"Bearer " + manager}) as client:
            async with client.post(url + "/rooms", json={"operationId":uid(),"name":"Cross-host sample",
                                                        "memberIds":[actor],"leaderId":actor}) as response:
                response.raise_for_status()
                room = (await response.json())["roomId"]
            async with client.post(url + "/rooms/" + room + "/tasks", json={
                    "operationId":uid(),"targetId":actor,"text":"Return the receipt for " + challenge}) as response:
                response.raise_for_status()
                await response.json()
        # The supervisor disconnects before the runner sees the task.
        print(json.dumps({"status":"ready","token":worker,"port":server.port,"actor":actor}), flush=True)
        limit = time.monotonic() + 130
        while time.monotonic() < limit:
            with store.transaction():
                jobs = store.work.list_room(room)
                messages = store.page(room, {"all":"true"})
            if jobs and jobs[0]["status"] == "failed":
                raise RuntimeError("The scoped worker reported a failed turn")
            if len(jobs) == 1 and jobs[0]["status"] == "completed":
                final = [m for m in messages if m["authorId"] == actor]
                assert len(final) == 1
                assert final[0]["content"] == [{"type":"text","text":"RECEIVED " + challenge}]
                print(json.dumps({"status":"completed","platform":sys.platform,"jobId":jobs[0]["id"],
                                  "roomId":room,"finalMessageId":final[0]["id"],"messageCount":len(messages),
                                  "matchedChallenge":True,"challenge":challenge}), flush=True)
                return
            await asyncio.sleep(0.25)
        raise TimeoutError("No cross-host receipt before deadline")
    finally:
        await server.close()
        store.db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chat", type=Path, required=True)
    parser.add_argument("--parent", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir=args.parent, prefix="queue-") as scratch:
        root = Path(scratch)
        for key in ("HOME", "TMPDIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME"):
            dest = root / key.lower()
            dest.mkdir(mode=0o700)
            os.environ[key] = str(dest)
        asyncio.run(run(args.chat.resolve(strict=True), root))
