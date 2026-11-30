"""Exercise the actual MCP client, its stdio server, and an independently running chat service."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile

from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "chat"))
from server import build_app
from store import Store, uid
from supervisor import Supervisor


async def probe(env, *args):
    child = await asyncio.create_subprocess_exec(
        "node", str(ROOT / "supervisor-mcp" / "smoke.mjs"), *args, env=env, stdout=asyncio.subprocess.PIPE)
    try:
        output, _ = await asyncio.wait_for(child.communicate(), timeout=40)
    finally:
        if child.returncode is None:
            child.kill()
            await child.wait()
    if child.returncode:
        raise RuntimeError(f"MCP client exited with status {child.returncode}")
    return json.loads(output)


async def exercise(folder):
    path = folder / "fixture.sqlite"
    store = Store(path)
    try:
        owner = store.create_user("Fixture owner")
        control = Supervisor(store)
        with store.transaction(True):
            bots = [store.register_bot(owner["actorId"], {"kind":"bot", "name":name, "externalId":uid()})["id"]
                    for name in ("Technical lead", "Quality reviewer")]
            pid = control.create_project(owner["actorId"], "Test project", bots)["projectId"]
            _, secret = control.grant(pid, "Outside project manager", "manager", 1)
    finally:
        store.db.close()
    grant = folder / "grant"
    grant.write_text(secret, encoding="utf-8")
    async with TestClient(TestServer(build_app(path), host="127.0.0.1")) as http:
        env = dict(os.environ, CINDY_SELFHOST_ORIGIN=str(http.make_url("/")),
                   CINDY_SELFHOST_PROJECT=pid, CINDY_SELFHOST_GRANT_FILE=str(grant))
        dispatched = await probe(env, "dispatch")
        headers = {"Authorization":"Bearer "+owner["token"], "X-Chat-Actor":dispatched["targetId"]}
        job = {"operationId":uid(), "executorId":"Synthetic reviewer", "executionId":dispatched["executionId"]}
        async with http.post("/v1/executions/claim", json=job, headers=headers) as response:
            response.raise_for_status()
            claimed = (await response.json())["execution"]
        url = f"/v1/conversations/{dispatched['roomId']}/executions/{claimed['id']}"
        async with http.post(url, headers=headers, json={
                "operationId":uid(), "executorId":job["executorId"], "action":"complete",
                "epoch":claimed["epoch"], "content":[{"type":"text", "text":"Fixture checked."}]}) as response:
            response.raise_for_status()
        print(json.dumps(await probe(env, "verify", dispatched["roomId"], dispatched["taskId"])))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="selfhost-mcp-") as folder:
        asyncio.run(exercise(Path(folder)))
