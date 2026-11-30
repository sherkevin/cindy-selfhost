"""Linux group owner/leader/engineer for the cross-OS six-turn acceptance."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time

from hybrid_review_model import delegated_model


async def run(args, folder):
    for name in ("chat","runner","tests/harness"):
        sys.path.insert(0,str(args.source/name))
    from aiohttp.test_utils import TestServer
    from team_e2e import LEAD, BUILD, REVIEW, ROLES, configure, observe, request
    from model_adapters import approved_route
    from runner_api import RunnerAPI
    from server import build_app
    from store import Store, uid
    from supervisor import Supervisor
    operators = {
        LEAD:'On BEGIN_FIXTURE, ask Implementation engineer to submit REV_ONE 41 and mention only Implementation engineer. On PASS_CHECK reply with text exactly TEAM_DONE and an empty mentions array.',
        BUILD:'On your first assignment reply with text exactly "REV_ONE 41". On REWORK reply with text exactly "REV_TWO 42". Mention only Review engineer both times.',
    }
    database = folder/"team.sqlite"
    store = Store(database)
    site = TestServer(build_app(database),host="127.0.0.1")
    alive, watchers, events = [], [], []
    started = time.monotonic()
    peer_gone = threading.Event()
    threading.Thread(target=lambda:(os.read(0, 1),peer_gone.set()),daemon=True).start()
    route, credentials = approved_route({"settings_file":str(args.settings),"model":args.model})
    try:
        ctl, cap = Supervisor(store), RunnerAPI(store)
        user = store.create_user("Synthetic fixture owner")
        with store.transaction(True):
            actors = {role:store.register_bot(user["actorId"],{"kind":"bot","name":role,"externalId":uid()})["id"]
                      for role in ROLES}
            project = ctl.create_project(user["actorId"],"Cross-host text review",actors.values())["projectId"]
            _, manager = ctl.grant(project,"Outside supervisor","manager",1)
            grants = {role:cap.grant(project,bot,days=1)[1] for role,bot in actors.items()}
        await site.start_server()
        base = str(site.make_url("/")).rstrip("/") + "/selfhost/v1/projects/" + project
        room = (await request(base,manager,"POST","/rooms",{"operationId":uid(),"name":"Two-host review",
                            "memberIds":list(actors.values()),"leaderId":actors[LEAD]}))["roomId"]
        room_url = "/rooms/" + room
        task = await request(base,manager,"POST",room_url+"/tasks",{"operationId":uid(),"targetId":actors[LEAD],
                              "text":"BEGIN_FIXTURE. Complete the synthetic review and correction."})
        with delegated_model(route,credentials,args.model) as (port,token,calls,diagnostics):
            print(json.dumps({"status":"ready","port":site.port,"modelPort":port,"modelGrant":token,
                              "reviewGrant":grants[REVIEW],"actors":actors}),flush=True)
            for n,role in enumerate((LEAD,BUILD)):
                local = folder/str(n)
                local.mkdir(mode=0o700)
                cfg = {"base_url":str(site.make_url("/")).rstrip("/"),"role":role,"actor_id":actors[role],
                       "members":actors,"instructions":operators[role],"model":args.model,"settings_file":str(args.settings),
                       "binary":str(args.codex if role==LEAD else args.claude),"harness":"codex" if role==LEAD else "claude"}
                configure(local/"settings.json",cfg)
                (local/"token").write_text(grants[role])
                (local/"token").chmod(0o600)
                p = await asyncio.create_subprocess_exec(sys.executable,str(args.source/"runner/text_runner.py"),
                    "--config",str(local/"settings.json"),"--state",str(local/"state"),"--token-file",str(local/"token"),
                    stdout=asyncio.subprocess.PIPE,env={**os.environ,"PYTHONUNBUFFERED":"1"})
                alive.append(p)
                watchers.append(asyncio.create_task(observe(p,events)))
            while time.monotonic() - started < 390:
                if peer_gone.is_set():
                    raise RuntimeError("Windows controller disconnected")
                with store.transaction():
                    history = list(reversed(store.page(room,{"all":"true"})))
                    jobs = store.work.list_room(room)
                if any(job["status"] in ("failed","cancelled") for job in jobs):
                    raise RuntimeError(f"Group task failed after {len(history)} messages; model guard={diagnostics}")
                if len(history)==7 and len(jobs)==6 and all(j["status"]=="completed" for j in jobs):
                    break
                await asyncio.sleep(.25)
            else:
                raise TimeoutError(f"Six-turn deadline; messages={len(history)}, model guard={diagnostics}")
            authors = [m["author"]["name"] for m in history[1:]]
            texts = [m["content"][0]["text"] for m in history[1:]]
            assert authors==[LEAD,BUILD,REVIEW,BUILD,REVIEW,LEAD]
            assert all(mark in msg for mark,msg in zip(("REV_ONE","REV_ONE 41","REWORK","REV_TWO 42","PASS_CHECK","TEAM_DONE"),texts))
            assert calls==["REV_ONE 41","REV_TWO 42"]
            result = await request(base,manager,"POST",room_url+"/tasks/"+task["taskId"]+"/reviews",{
                                 "operationId":uid(),"decision":"accepted","note":"Confirmed real two-host correction.",
                                 "evidenceMessageId":history[-1]["id"]})
            until = time.monotonic()+6
            while len(events)<4 and time.monotonic()<until:
                await asyncio.sleep(.1)
            for role in (LEAD,BUILD):
                turns=[r for r in events if r["role"]==role]
                assert len(turns)==2 and len({r["nativeSessionId"] for r in turns})==1
                assert all(r["heartbeatCount"]>=1 for r in turns)
            print(json.dumps({"status":"completed","roomId":room,"jobs":[j["id"] for j in jobs],"roleOrder":authors,
                              "messageCount":len(history),"accepted":result["decision"],"linuxTurns":events,
                              "model":args.model,"windowsActualModelInputs":calls,"managerDisconnectedDuringWork":True,
                              "elapsedSeconds":round(time.monotonic()-started,1),"finalMessageId":history[-1]["id"]}),flush=True)
    finally:
        for p in alive:
            if p.returncode is None:
                p.terminate()
        for p in alive:
            try:
                await asyncio.wait_for(p.wait(),8)
            except asyncio.TimeoutError:
                p.kill()
                await p.wait()
        await asyncio.gather(*watchers,return_exceptions=True)
        await site.close()
        store.db.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("source","lab","codex","claude","settings"):
        parser.add_argument("--"+name,type=lambda s:Path(s).resolve(strict=True),required=True)
    parser.add_argument("--model",required=True)
    args=parser.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir=args.lab,prefix="team-") as scratch:
        workspace=Path(scratch)
        for name in ("HOME","TMPDIR","XDG_CACHE_HOME","XDG_CONFIG_HOME","XDG_STATE_HOME","XDG_DATA_HOME"):
            location=workspace/name.lower()
            location.mkdir(mode=0o700)
            os.environ[name]=str(location)
        asyncio.run(run(args,workspace))
