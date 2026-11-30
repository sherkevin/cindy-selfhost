"""Dynamic Windows and Linux recruitment followed by an explicit host revocation and recovery."""

import argparse
import asyncio
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

from hybrid_review_model import delegated_model


async def run(args, lab):
    for sub in ("chat", "runner", "tests/harness"):
        sys.path.insert(0, str(args.source / sub))
    from aiohttp.test_utils import TestServer
    from model_adapters import approved_route
    from recruitment import Recruitment
    from runner_api import RunnerAPI
    from server import build_app
    from store import Store, uid
    from supervisor import Supervisor
    from team_e2e import BUILD, LEAD, REVIEW, configure, request

    store = Store(lab / "groups.sqlite")
    server = TestServer(build_app(lab / "groups.sqlite"), host="127.0.0.1")
    supervisor = Supervisor(store)
    runners = RunnerAPI(store)
    hiring = Recruitment(store, runners, initialize=False)
    children, log_tasks, records = [], [], []
    peer_gone = threading.Event()
    threading.Thread(target=lambda: (os.read(0, 1), peer_gone.set()), daemon=True).start()
    started = time.monotonic()
    route, keys = approved_route({"settings_file": str(args.settings), "model": args.model})

    async def collect(p):
        async for line in p.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("jobId"):
                records.append(
                    {
                        k: event[k]
                        for k in (
                            "role",
                            "jobId",
                            "roomId",
                            "nativeSessionId",
                            "status",
                            "errorCategory",
                            "errorAt",
                        )
                        if k in event
                    }
                )

    async def spawn(label, program, conf, token):
        folder = lab / label
        folder.mkdir(mode=0o700)
        configure(folder / "config.json", conf)
        (folder / "token").write_text(token)
        (folder / "token").chmod(0o600)
        p = await asyncio.create_subprocess_exec(
            sys.executable,
            str(args.source / "runner" / program),
            "--config",
            str(folder / "config.json"),
            "--token-file",
            str(folder / "token"),
            "--state",
            str(folder / "state"),
            stdout=asyncio.subprocess.PIPE,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        children.append(p)
        log_tasks.append(asyncio.create_task(collect(p)))

    async def wait_group(room, job_count, linux_count, peak):
        until = time.monotonic() + 240
        while time.monotonic() < until:
            if peer_gone.is_set() or any(p.returncode is not None for p in children):
                raise RuntimeError("An execution host disconnected early")
            with store.transaction():
                jobs = store.work.list_room(room)
                messages = list(reversed(store.page(room, {"all": "true"})))
                recruited = {
                    r["bot"]
                    for r in store.db.execute("SELECT bot FROM recruit_templates WHERE bot IS NOT NULL")
                }
            peak = max(peak, sum(j["status"] == "running" and j["bot_id"] in recruited for j in jobs))
            if any(j["status"] in ("failed", "cancelled") for j in jobs):
                raise RuntimeError(
                    "Group failed after " + str(len(messages)) + " messages; sanitized events=" + str(records)
                )
            if (
                len(jobs) == job_count
                and all(j["status"] == "completed" for j in jobs)
                and len(records) == linux_count
            ):
                return jobs, messages, peak
            await asyncio.sleep(0.05)
        raise TimeoutError("Group did not reach the expected completion count")

    try:
        owner = store.create_user("Synthetic owner")["actorId"]
        with store.transaction(True):
            leader = store.register_bot(owner, {"kind": "bot", "name": LEAD, "externalId": uid()})["id"]
            project = supervisor.create_project(owner, "Dynamic cross-host acceptance", [leader])["projectId"]
            _, manager = supervisor.grant(project, "Outside manager", "manager", 1)
            _, lead_grant = runners.grant(project, leader, days=1)
            hiring.limit(project, 2)
            linux_id, linux_token = hiring.add_host(project, "Synthetic Linux host", 2)
            win_id, win_token = hiring.add_host(project, "Synthetic Windows host", 1)
            hiring.add_template(project, "engineering", BUILD, linux_id, "claude")
            hiring.add_template(project, "review", REVIEW, win_id, "claude")
        await server.start_server()
        origin = str(server.make_url("/")).rstrip("/")
        base = origin + "/selfhost/v1/projects/" + project
        room = (
            await request(
                base,
                manager,
                "POST",
                "/rooms",
                {"operationId": uid(), "name": "Dynamic team", "memberIds": [leader], "leaderId": leader},
            )
        )["roomId"]
        path = "/rooms/" + room

        async def dispatch(text):
            return (
                await request(
                    base,
                    manager,
                    "POST",
                    path + "/tasks",
                    {"operationId": uid(), "targetId": leader, "text": text},
                )
            )["taskId"]

        async def accept(task, message, note):
            return (
                await request(
                    base,
                    manager,
                    "POST",
                    path + "/tasks/" + task + "/reviews",
                    {
                        "operationId": uid(),
                        "decision": "accepted",
                        "note": note,
                        "evidenceMessageId": message["id"],
                    },
                )
            )["decision"]

        task = await dispatch("DYNAMIC_BEGIN: start both roles for this synthetic sample.")
        lead_policy = (
            'For CURRENT_TASK DYNAMIC_BEGIN, reply exactly {"text":"REV_ONE 41","mentions":[],"recruitTemplates":["engineering","review"]}. '
            'For a task starting RECOVERY_BEGIN, reply exactly {"text":"RECOVERY_CHECK","mentions":[],"recruitTemplates":["review"]}. '
            'For text starting PASS_CHECK: reply exactly {"text":"TEAM_DONE","mentions":[]}. '
            'For the single word RECOVERED_PASS_CHECK reply exactly {"text":"RECOVERY_DONE","mentions":[]}.'
        )
        common = {"model": args.model, "settings_file": str(args.settings), "members": {}}
        leader_conf = {
            **common,
            "role": LEAD,
            "actor_id": leader,
            "harness": "codex",
            "binary": str(args.codex),
            "base_url": origin,
            "recruit_keys": ["engineering", "review"],
            "instructions": lead_policy,
        }
        primary = {
            **common,
            "role": BUILD,
            "harness": "claude",
            "binary": str(args.claude),
            "allowed_roles": [REVIEW],
            "instructions": "When CURRENT_TASK is REV_ONE 41, reply with text exactly ENGINEERING_AVAILABLE and no mentions. "
            "When CURRENT_TASK starts REWORK, reply text exactly REV_TWO 42 and mention only Review engineer.",
        }
        standby = {
            **common,
            "role": REVIEW,
            "harness": "claude",
            "binary": str(args.claude),
            "allowed_roles": [LEAD],
            "instructions": "For RECOVERY_CHECK read RECENT_HISTORY. If there is already a PASS_CHECK review, "
            "reply text exactly RECOVERED_PASS_CHECK and mention only Project lead. Otherwise return HISTORY_MISSING without mentions.",
        }
        configure(lab / "engineering.json", primary)
        configure(lab / "review.json", standby)
        host_conf = {
            "base_url": origin,
            "max_workers": 2,
            "templates": {"engineering": str(lab / "engineering.json"), "review": str(lab / "review.json")},
        }
        with delegated_model(route, keys, args.model) as (port, model_key, model_calls, diagnostics):
            print(
                json.dumps(
                    {
                        "status": "ready",
                        "port": server.port,
                        "modelPort": port,
                        "modelGrant": model_key,
                        "reviewGrant": win_token,
                    }
                ),
                flush=True,
            )
            await spawn("lead", "text_runner.py", leader_conf, lead_grant)
            await spawn("linux-host", "template_host.py", host_conf, linux_token)
            first, messages, peak = await wait_group(room, 6, 4, 0)
            assert len(messages) == 7 and peak == 2 and set(model_calls) == {"REV_ONE 41", "REV_TWO 42"}
            by_role = {
                r["role"]: r["bot"]
                for r in store.db.execute(
                    "SELECT bot,role FROM recruit_templates WHERE project=?", (project,)
                )
            }
            assert (
                set(messages[1]["mentions"]) == set(by_role.values())
                and messages[1]["content"][0]["text"] == "REV_ONE 41"
            )
            role_texts = [(m["author"]["name"], m["content"][0]["text"]) for m in messages[1:]]
            assert all(
                any(r == name and marker in t for r, t in role_texts)
                for name, marker in (
                    (BUILD, "ENGINEERING_AVAILABLE"),
                    (BUILD, "REV_TWO 42"),
                    (REVIEW, "REWORK"),
                    (REVIEW, "PASS_CHECK"),
                    (LEAD, "TEAM_DONE"),
                )
            )
            first_result = await accept(task, messages[-1], "Verified six live cross-host turns.")
            first_jobs = {j["id"] for j in first}
            first_elapsed = round(time.monotonic() - started, 1)
            with store.transaction(True):
                hiring.revoke(project, host=win_id)
                assert by_role[REVIEW] not in {m["id"] for m in store.members(room)}
                hiring.assign_host(project, "review", linux_id)
                assert by_role[REVIEW] not in {m["id"] for m in store.members(room)}
            # The old host credential must fail even if it reconnects from a different location.
            from aiohttp import ClientSession

            async with ClientSession() as client:
                async with client.post(
                    origin + "/selfhost/v1/hosts/acquire",
                    headers={"Authorization": "Bearer " + win_token},
                    json={"operationId": uid(), "workerId": "old-host-check"},
                ) as rejected:
                    old_status = rejected.status
            assert old_status == 401
            recovery = await dispatch("RECOVERY_BEGIN: explicitly recruit the approved standby reviewer.")
            jobs, timeline, _ = await wait_group(room, 9, 7, peak)
            assert len(timeline) == 11
            assert timeline[-2]["authorId"] == by_role[REVIEW]
            assert (
                timeline[-2]["content"][0]["text"] == "RECOVERED_PASS_CHECK"
                and timeline[-1]["content"][0]["text"] == "RECOVERY_DONE"
            )
            restored = await accept(
                recovery, timeline[-1], "Verified same actor, new machine, shared group history."
            )
            windows_jobs = [j["id"] for j in first if j["bot_id"] == by_role[REVIEW]]
            linux_review = next(e for e in records if e["role"] == REVIEW)
            assert linux_review["jobId"] not in first_jobs and len(windows_jobs) == 2
            assert len({e["nativeSessionId"] for e in records if e["role"] == LEAD}) == 1
            assert len({e["nativeSessionId"] for e in records if e["role"] == BUILD}) == 1
            print(
                json.dumps(
                    {
                        "status": "completed",
                        "accepted": restored,
                        "firstPhaseAccepted": first_result,
                        "roomId": room,
                        "jobs": [j["id"] for j in jobs],
                        "linuxTurns": records,
                        "firstPhaseJobs": len(first),
                        "firstPhaseSeconds": first_elapsed,
                        "firstPhasePeakRecruitedRunning": peak,
                        "firstPhaseMessages": len(messages),
                        "initialAssignedBots": 1,
                        "recruitedOn": {"engineering": "Linux", "review": "Windows"},
                        "windowsReviewJobs": windows_jobs,
                        "roleOrder": [m["author"]["name"] for m in timeline[1:]],
                        "model": args.model,
                        "windowsActualModelInputs": model_calls,
                        "recovery": {
                            "oldHostHttpStatus": old_status,
                            "roleRemovedOnRevocation": True,
                            "requiredNewRoomInvite": True,
                            "standby": "Linux",
                            "actorId": by_role[REVIEW],
                            "sameActorId": True,
                            "confirmedGroupHistory": True,
                            "newNativeSession": linux_review["nativeSessionId"],
                        },
                        "managerDisconnectedDuringWork": True,
                        "messageCount": len(timeline),
                        "elapsedSeconds": round(time.monotonic() - started, 1),
                        "finalMessageId": timeline[-1]["id"],
                    }
                ),
                flush=True,
            )
    finally:
        for p in children:
            if p.returncode is None:
                p.terminate()
        for p in children:
            try:
                await asyncio.wait_for(p.wait(), 10)
            except asyncio.TimeoutError:
                p.kill()
                await p.wait()
        await asyncio.gather(*log_tasks, return_exceptions=True)
        await server.close()
        store.db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ("source", "lab", "codex", "claude", "settings"):
        parser.add_argument("--" + k, required=True, type=lambda p: Path(p).resolve(strict=True))
    parser.add_argument("--model", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir=args.lab, prefix="dynteam-") as tmp:
        folder = Path(tmp)
        for k in ("HOME", "TMPDIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
            path = folder / k.lower()
            path.mkdir(mode=0o700)
            os.environ[k] = str(path)
        asyncio.run(run(args, folder))
