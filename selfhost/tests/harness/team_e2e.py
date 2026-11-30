"""Three resident text workers complete a bounded review loop after the dispatcher exits."""
import argparse
import asyncio
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time

from aiohttp import ClientSession
from aiohttp.test_utils import TestServer
from codex_loopback import Responses

SELFHOST = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SELFHOST / "chat"))
from runner_api import RunnerAPI
from server import build_app
from store import Store, uid
from supervisor import Supervisor


LEAD = "Project lead"
BUILD = "Implementation engineer"
REVIEW = "Review engineer"
ROLES = (LEAD, BUILD, REVIEW)


class LeadFixture(Responses):
    def reply(self, messages):
        content = messages[-1]
        if isinstance(content, list):
            content = "\n".join(block.get("text", "") for block in content if isinstance(block, dict))
        task = json.loads(content.rsplit("CURRENT_TASK\n", 1)[1])["text"]
        if "BEGIN_FIXTURE" in task:
            return json.dumps({"text":"Please deliver REV_ONE 41 to the review engineer.", "mentions":[BUILD]})
        if "PASS_CHECK" in task:
            return json.dumps({"text":"TEAM_DONE", "mentions":[]})
        raise ValueError("Mock leader received an unexpected task")


def configure(path, settings):
    path.write_text(json.dumps(settings, ensure_ascii=True), encoding="utf-8")
    path.chmod(0o600)


async def request(base, grant, method, path, data=None):
    async with ClientSession(headers={"Authorization":"Bearer "+grant}) as session:
        async with session.request(method, base+path, json=data) as response:
            response.raise_for_status()
            return await response.json()


async def observe(process, records):
    async for line in process.stdout:
        if len(line) < 16_384:
            try:
                event = json.loads(line)
            except (UnicodeError, ValueError):
                continue
            if isinstance(event, dict) and event.get("jobId"):
                records.append({k:event[k] for k in ("role","jobId","nativeSessionId","heartbeatCount") if k in event})


async def run(args, work, model_url):
    db_path = work / "team.sqlite"
    store = Store(db_path)
    processes, observers, records = [], [], []
    server = TestServer(build_app(db_path), host="127.0.0.1")
    first_seen = time.monotonic()
    try:
        control, runners = Supervisor(store), RunnerAPI(store)
        owner = store.create_user("Synthetic group owner")
        with store.transaction(True):
            bots = {role:store.register_bot(owner["actorId"], {"kind":"bot","name":role,"externalId":uid()})["id"]
                    for role in ROLES}
            project = control.create_project(owner["actorId"], "Offline handoff test", bots.values())["projectId"]
            _, manager = control.grant(project, "External dispatcher", "manager", 1)
            grants = {role:runners.grant(project, bot, days=1)[1] for role,bot in bots.items()}
        await server.start_server()
        origin = str(server.make_url("/")).rstrip("/")
        base = origin+"/selfhost/v1/projects/"+project
        room = (await request(base, manager, "POST", "/rooms", {
            "operationId":uid(),"name":"Specification check","memberIds":list(bots.values()),"leaderId":bots[LEAD]}))["roomId"]
        room_url = "/rooms/"+room
        dispatch = await request(base, manager, "POST", room_url+"/tasks", {
            "operationId":uid(),"targetId":bots[LEAD],"text":"BEGIN_FIXTURE. Deliver the requested review cycle."})
        # The manager connection is closed. The only live actors below use scoped bot credentials.
        policies = {
            LEAD: 'On receiving BEGIN_FIXTURE, ask the Implementation engineer to submit REV_ONE 41 and mention only Implementation engineer. On receiving PASS_CHECK from the reviewer, reply with text exactly TEAM_DONE and an empty mentions array.',
            BUILD: 'On your first assignment reply with text exactly "REV_ONE 41". If the CURRENT_TASK asks for REWORK, reply with text exactly "REV_TWO 42". In both cases mention only Review engineer.',
            REVIEW: 'Inspect CURRENT_TASK only. If it contains REV_ONE, reply with text exactly "REWORK: please correct the value to 42." and mention only Implementation engineer. If it contains REV_TWO and 42, reply with text exactly "PASS_CHECK: confirmed 42." and mention only Project lead.',
        }
        for i, role in enumerate(ROLES):
            folder = work / str(i)
            folder.mkdir(mode=0o700)
            token_file = folder / "credential"
            token_file.write_text(grants[role], encoding="utf-8")
            token_file.chmod(0o600)
            config = {"base_url":origin,"actor_id":bots[role],"role":role,"members":bots,"instructions":policies[role]}
            if role == LEAD:
                config.update(harness="codex", binary=str(args.codex))
                if args.real_lead:
                    config.update(model=args.model, settings_file=str(args.settings))
                else:
                    config.update(model="fixture", codex_base_url=model_url)
            else:
                config.update(harness="claude", model=args.model, binary=str(args.claude), settings_file=str(args.settings))
            config_file = folder / "worker.json"
            configure(config_file, config)
            child = await asyncio.create_subprocess_exec(
                sys.executable, str(args.worker), "--config", str(config_file), "--token-file", str(token_file),
                "--state", str(folder/"state"), stdout=asyncio.subprocess.PIPE, env=dict(os.environ, PYTHONUNBUFFERED="1"))
            processes.append(child)
            observers.append(asyncio.create_task(observe(child, records)))
        deadline = time.monotonic()+args.timeout
        while time.monotonic() < deadline:
            if any(p.returncode is not None for p in processes):
                raise RuntimeError("A resident worker exited before completion")
            with store.transaction():
                timeline = list(reversed(store.page(room, {"all":"true"})))
                work_items = store.work.list_room(room)
            if any(row["status"] in ("failed","cancelled") for row in work_items):
                raise RuntimeError("A fixture job failed or was cancelled")
            if len(timeline) >= 7 and work_items and all(row["status"] == "completed" for row in work_items):
                break
            await asyncio.sleep(0.5)
        else:
            raise TimeoutError(f"Timed out with {len(timeline)} messages and {len(work_items)} work items")
        authors = [m["author"]["name"] for m in timeline[1:]]
        assert authors == [LEAD,BUILD,REVIEW,BUILD,REVIEW,LEAD], authors
        texts = [m["content"][0]["text"] for m in timeline[1:]]
        assert all(marker in text for marker, text in zip(
            ("REV_ONE","REV_ONE 41","REWORK","REV_TWO 42","PASS_CHECK","TEAM_DONE"), texts, strict=True))
        assert len(work_items) == 6
        task_url = room_url + "/tasks/" + dispatch["taskId"]
        audit = await request(base, manager, "POST", task_url+"/reviews", {
            "operationId":uid(),"decision":"accepted","note":"Verified six turns, including a correction.",
            "evidenceMessageId":timeline[-1]["id"]})
        assert audit["reviewerKind"] == "service"
        receipt_deadline = time.monotonic() + 8
        while len(records) < len(work_items) and time.monotonic() < receipt_deadline:
            await asyncio.sleep(0.1)
        assert len(records) == len(work_items) == len({record["jobId"] for record in records})
        sessions = {}
        for role in ROLES:
            turns = [record for record in records if record["role"] == role]
            assert len(turns) == 2 and all(record["heartbeatCount"] >= 1 for record in turns)
            sessions[role] = {record["nativeSessionId"] for record in turns}
            assert len(sessions[role]) == 1
        assert len(set.union(*sessions.values())) == len(ROLES)
        result = {"result":"PASS","workerHost":"Linux","leader":("native Codex / operator model" if args.real_lead else "native Codex / mock model"),
                  "teammates":"two native Claude Code / operator model","model":args.model,
                  "messages":len(timeline),"jobsCompleted":len(work_items),"roleOrder":authors,
                  "managerOfflineDuringExecution":True,"finalReview":audit["decision"],
                  "elapsedSeconds":round(time.monotonic()-first_seen,1),"workerReceipts":records}
    finally:
        for child in processes:
            if child.returncode is None:
                child.terminate()
        for child in processes:
            try:
                await asyncio.wait_for(child.wait(), timeout=8)
            except asyncio.TimeoutError:
                child.kill()
                await child.wait()
        await asyncio.gather(*observers, return_exceptions=True)
        await server.close()
        store.db.close()
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("worker", "claude", "codex", "settings", "lab"):
        parser.add_argument("--"+field, type=lambda p:Path(p).resolve(strict=True), required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--real-lead", action="store_true", help="Use the approved model through native Codex for two additional calls.")
    parser.add_argument("--timeout", type=int, default=480)
    args = parser.parse_args()
    os.umask(0o077)
    fixture = ThreadingHTTPServer(("127.0.0.1",0), LeadFixture)
    thread = threading.Thread(target=fixture.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory(dir=args.lab, prefix="team-") as temporary:
            print(json.dumps(asyncio.run(run(args, Path(temporary),
                             f"http://127.0.0.1:{fixture.server_port}/v1")), ensure_ascii=True))
    finally:
        fixture.shutdown()
        fixture.server_close()
        thread.join()
