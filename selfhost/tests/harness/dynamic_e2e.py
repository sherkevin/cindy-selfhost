"""Live proof. A real Leader starts with no peers and selects two operator-defined roles."""

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chat"))
from aiohttp import ClientSession
from aiohttp.test_utils import TestServer
from recruitment import Recruitment
from runner_api import RunnerAPI
from server import build_app
from store import Store, uid
from supervisor import Supervisor


async def post(base, token, route, body):
    async with ClientSession(headers={"Authorization": "Bearer " + token}) as http:
        async with http.post(base + route, json=body) as rep:
            rep.raise_for_status()
            return await rep.json()


async def observe(process, events):
    async for row in process.stdout:
        try:
            rec = json.loads(row)
        except ValueError:
            continue
        events.append(
            {
                k: rec[k]
                for k in ("role", "status", "jobId", "roomId", "nativeSessionId", "errorCategory", "errorAt")
                if k in rec
            }
        )


async def verify(args, folder):
    store = Store(folder / "recruit.sqlite")
    site = TestServer(build_app(folder / "recruit.sqlite"), host="127.0.0.1")
    ctl = Supervisor(store)
    runner = RunnerAPI(store)
    hire = Recruitment(store, runner, initialize=False)
    lead_name = "Project lead"
    roles = {
        "engineering": ("Implementation engineer", "ENGINEERING_READY"),
        "review": ("Review engineer", "REVIEW_READY"),
    }
    procs, monitors, events = [], [], []
    start = time.monotonic()
    try:
        owner = store.create_user("Test owner")["actorId"]
        with store.transaction(True):
            leader = store.register_bot(owner, {"kind": "bot", "externalId": uid(), "name": lead_name})["id"]
            project = ctl.create_project(owner, "Recruitment acceptance", [leader])["projectId"]
            _, mgr = ctl.grant(project, "Outside manager", "manager", 1)
            _, lead_token = runner.grant(project, leader, days=1)
            hire.limit(project, 2)
            hid, host_token = hire.add_host(project, "Worker host", 2)
            for key, (name, _) in roles.items():
                hire.add_template(project, key, name, hid, "claude")
        await site.start_server()
        origin = str(site.make_url("/")).rstrip("/")
        base = origin + "/selfhost/v1/projects/" + project
        room = (
            await post(
                base,
                mgr,
                "/rooms",
                {
                    "operationId": uid(),
                    "name": "Fresh role recruitment",
                    "memberIds": [leader],
                    "leaderId": leader,
                },
            )
        )["roomId"]
        initial = store.members(room)
        assert {
            m["id"] for m in initial if m["kind"] == "bot" and m["id"] != ctl.project(project)["publisher"]
        } == {leader}
        route = "/rooms/" + room
        main = await post(
            base,
            mgr,
            route + "/tasks",
            {
                "operationId": uid(),
                "targetId": leader,
                "text": "DYNAMIC_BEGIN: recruit both configured teammates to report readiness.",
            },
        )
        template_dir = folder / "templates"
        template_dir.mkdir(mode=0o700)
        local_templates = {}
        for key, (name, receipt) in roles.items():
            conf = {
                "role": name,
                "harness": "claude",
                "settings_file": str(args.settings),
                "model": args.model,
                "binary": str(args.claude),
                "members": {},
                "allowed_roles": [lead_name],
                "instructions": f"Always reply with text exactly {receipt} and mention only Project lead.",
            }
            p = template_dir / (key + ".json")
            p.write_text(json.dumps(conf))
            local_templates[key] = str(p)
        leader_conf = {
            "role": lead_name,
            "harness": "codex",
            "actor_id": leader,
            "base_url": origin,
            "model": args.model,
            "binary": str(args.codex),
            "settings_file": str(args.settings),
            "members": {},
            "recruit_keys": list(roles),
            "instructions": 'When CURRENT_TASK contains DYNAMIC_BEGIN output exactly {"text":"Please report readiness.","mentions":[],"recruitTemplates":["engineering","review"]}. '
            "When CURRENT_TASK contains ENGINEERING_READY or REVIEW_READY, acknowledge it in text and produce an empty mentions array. Do not recruit again.",
        }
        host_conf = {"base_url": origin, "max_workers": 2, "templates": local_templates}
        for name, conf, token, script in (
            ("leader", leader_conf, lead_token, "text_runner.py"),
            ("host", host_conf, host_token, "template_host.py"),
        ):
            target = folder / name
            target.mkdir(mode=0o700)
            config_file, secret = target / "config.json", target / "token"
            config_file.write_text(json.dumps(conf))
            secret.write_text(token)
            secret.chmod(0o600)
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                str(ROOT / "runner" / script),
                "--config",
                str(config_file),
                "--state",
                str(target / "state"),
                "--token-file",
                str(secret),
                stdout=asyncio.subprocess.PIPE,
                env={**os.environ, "PYTHONUNBUFFERED": "1"},
            )
            procs.append(proc)
            monitors.append(asyncio.create_task(observe(proc, events)))
        peak = 0
        deadline = time.monotonic() + 210
        while time.monotonic() < deadline:
            if any(p.returncode is not None for p in procs):
                raise RuntimeError("A host or leader exited unexpectedly")
            with store.transaction():
                templates = list(
                    store.db.execute("SELECT key,role,bot FROM recruit_templates WHERE project=?", (project,))
                )
                workers = {t["bot"] for t in templates if t["bot"]}
                jobs = store.work.list_room(room)
                timeline = list(reversed(store.page(room, {"all": "true"})))
            active = sum(j["status"] == "running" and j["bot_id"] in workers for j in jobs)
            peak = max(peak, active)
            if any(j["status"] in {"failed", "cancelled"} for j in jobs):
                raise RuntimeError("A recruited task failed; sanitized events=" + str(events))
            if len(jobs) == 5 and all(j["status"] == "completed" for j in jobs) and len(events) == 5:
                break
            await asyncio.sleep(0.05)
        else:
            raise TimeoutError(
                f"Incomplete group: jobs={len(jobs)}, history={len(timeline)}, receipts={events}"
            )
        assert len(timeline) == 6 and len(workers) == 2 and peak == 2
        assert set(timeline[1]["mentions"]) == workers
        for t in templates:
            replies = [m for m in timeline if m["authorId"] == t["bot"]]
            assert (
                len(replies) == 1
                and replies[0]["content"][0]["text"] == roles[t["key"]][1]
                and replies[0]["mentions"] == [leader]
            )
        assert {e["jobId"] for e in events} == {j["id"] for j in jobs}
        sessions = {
            role: {e["nativeSessionId"] for e in events if e["role"] == role}
            for role in (lead_name, *(r[0] for r in roles.values()))
        }
        assert all(len(s) == 1 for s in sessions.values()) and len(set.union(*sessions.values())) == 3
        verify = await post(
            base,
            mgr,
            route + "/tasks/" + main["taskId"] + "/reviews",
            {
                "operationId": uid(),
                "decision": "accepted",
                "note": "Checked parallel named native roles and per-role responses.",
                "evidenceMessageId": timeline[-1]["id"],
            },
        )
        return {
            "result": "PASS",
            "model": args.model,
            "initialAssignedBots": 1,
            "dynamicallyRecruited": {t["key"]: t["role"] for t in templates},
            "peakRunningRecruitedRoles": peak,
            "roomId": room,
            "jobs": len(jobs),
            "messages": len(timeline),
            "managerDisconnectedDuringWork": True,
            "finalReview": verify["decision"],
            "turns": events,
            "durationSeconds": round(time.monotonic() - start, 1),
        }
    finally:
        for p in procs:
            if p.returncode is None:
                p.terminate()
        for p in procs:
            try:
                await asyncio.wait_for(p.wait(), 10)
            except asyncio.TimeoutError:
                p.kill()
                await p.wait()
        await asyncio.gather(*monitors, return_exceptions=True)
        await site.close()
        store.db.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for field in ("dir", "claude", "codex", "settings"):
        p.add_argument("--" + field, required=True, type=lambda x: Path(x).resolve(strict=True))
    p.add_argument("--model", required=True)
    args = p.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir=args.dir, prefix="recruit-") as tmp:
        work = Path(tmp)
        for key in ("HOME", "TMPDIR", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
            d = work / key.lower()
            d.mkdir(mode=0o700)
            os.environ[key] = str(d)
        receipt = asyncio.run(verify(args, work))
    receipt["scratchRemoved"] = True
    print(json.dumps(receipt, indent=2))
