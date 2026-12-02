"""Synthetic goal auto-resume across a quota interruption and a real process crash.

This runs the real chat service (`server.py serve`), the real queue/lease and
`Milestones` path, and the real `text_runner.py` worker. The only synthetic
parts are the native CLI (fake_claude.c: first turn = recognizable usage-limit
error, later turns succeed) and the model route (a private settings file that
points at an unreachable `.invalid` host). No real model is called and no real
quota is consumed. Both the service and the runner are killed with SIGKILL,
then restarted; the goal must resume the same task and the same native
session with no manual resume.
"""

import argparse
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request

HERE = Path(__file__).resolve()
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "chat"))

from delivery import Delivery, config as delivery_config  # noqa: E402
from milestones import Milestones  # noqa: E402
from recruitment import Recruitment  # noqa: E402
from runner_api import RunnerAPI  # noqa: E402
from store import Store, uid  # noqa: E402
from supervisor import Supervisor  # noqa: E402

LEAD = "Project lead"
MODEL = "synthetic-goal-model"


def http(base, token, method, path, body=None):
    request = urllib.request.Request(
        base + path,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        raise RuntimeError(error.code, error.read().decode()) from None


def wait_for(check, timeout, what):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.2)
    raise RuntimeError("timed out waiting for " + what)


def fake_calls(state):
    logs = list(Path(state).glob("sessions/*/home/fake-calls.log"))
    if not logs:
        return []
    lines = logs[0].read_text(encoding="ascii").splitlines()
    return [dict(part.split("=", 1) for part in line.split()) for line in lines if line]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    folder = args.dir.resolve()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = folder / "goal.sqlite"
    objects = folder / "objects"
    objects.mkdir(mode=0o700)
    settings = folder / "model.json"
    settings.write_text(
        json.dumps(
            {
                "model": MODEL,
                "env": {
                    "ANTHROPIC_BASE_URL": "https://model.invalid",
                    "ANTHROPIC_API_KEY": "synthetic-no-real-credential",
                },
            }
        ),
        encoding="utf-8",
    )
    settings.chmod(0o600)
    fake = folder / "fake-claude"
    subprocess.run(
        ["cc", "-O2", "-o", str(fake), str(HERE.with_name("fake_claude.c"))],
        check=True,
    )
    fake.chmod(0o700)
    store = Store(db)
    control, api = Supervisor(store), RunnerAPI(store)
    Delivery(store, api)
    hire = Recruitment(store, api, initialize=False)
    Milestones(store)
    owner = store.create_user("Synthetic goal owner")["actorId"]
    with store.transaction(True):
        leader = store.register_bot(
            owner, {"kind": "bot", "externalId": uid(), "name": LEAD}
        )["id"]
        project = control.create_project(owner, "Synthetic continuation", [leader])[
            "projectId"
        ]
        _, manager = control.grant(project, "Outside manager", "manager", 1)
        _, reader = control.grant(project, "Outside reader", "reader", 1)
        _, lead_grant = api.grant(project, leader, 1)
        hire.limit(project, 4)
        host = hire.add_host(project, "Synthetic workers", 2)[0]
        for key, role in (
            ("engineering", "Implementation engineer"),
            ("review", "Review engineer"),
        ):
            hire.add_template(project, key, role, host, "claude")
    port = socket.socket()
    port.bind(("127.0.0.1", 0))
    number = port.getsockname()[1]
    port.close()
    origin = f"http://127.0.0.1:{number}"
    base = origin + "/selfhost/v1/projects/" + project
    server_log = (folder / "server.log").open("ab")
    runner_log = (folder / "runner.log").open("ab")

    def serve():
        process = subprocess.Popen(
            [sys.executable, str(ROOT / "chat" / "server.py"), "--db", str(db), "serve", "--port", str(number)],
            stdout=server_log,
            stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        wait_for(lambda: probe(base, manager), 20, "chat service")
        return process

    server = serve()
    room = http(base, manager, "POST", "/rooms",
                {"operationId": uid(), "name": "Goal room", "memberIds": [leader], "leaderId": leader})["roomId"]
    route = "/rooms/" + room
    manifest = {
        "files": ["guide.md"],
        "roles": {
            "engineering": {"read": ["guide.md"], "write": ["guide.md"], "check": False},
            "review": {"read": ["guide.md"], "write": [], "check": True},
        },
        "checks": [{"name": "Guide", "file": "guide.md", "mustContain": ["Operator"], "mustOmit": []}],
    }
    part = {
        "objective": "Deliver the operator guide.",
        "writers": {"guide.md": "engineering"},
        "reviewer": "review",
        "checks": ["Guide"],
    }
    stages = Milestones(store)
    with store.transaction(True):
        delivery_config(store.db, project, room, objects, manifest)
        stages.configure(
            project,
            room,
            {
                "maxStarts": 15,
                "maxSeconds": 600,
                "maxResumes": 3,
                "autoResume": {"enabled": True, "delaySeconds": 1, "backoffSeconds": 1, "maxAttempts": 2},
                "stages": [{**part, "key": "draft"}],
            },
        )
    runner_config = folder / "runner.json"
    runner_config.write_text(
        json.dumps(
            {
                "base_url": origin,
                "actor_id": leader,
                "members": {},
                "harness": "claude",
                "model": MODEL,
                "binary": str(fake),
                "settings_file": str(settings),
                "role": LEAD,
                "instructions": "Return DONE after the synthetic probe resumes.",
                "project_files": False,
            }
        ),
        encoding="utf-8",
    )
    runner_config.chmod(0o600)
    runner_grant = folder / "runner.grant"
    runner_grant.write_text(lead_grant, encoding="ascii")
    runner_grant.chmod(0o600)
    state = folder / "runner-state"
    state.mkdir(mode=0o700)

    def runner(*extra):
        return subprocess.Popen(
            [sys.executable, str(ROOT / "runner" / "text_runner.py"),
             "--config", str(runner_config), "--state", str(state),
             "--token-file", str(runner_grant), *extra],
            stdout=runner_log,
            stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )

    def status():
        return http(base, reader, "GET", route + "/milestones")

    first_runner = runner()
    started = http(base, manager, "POST", route + "/milestones/start", {"operationId": uid()})
    assert started["state"] == "active"
    wait_for(lambda: status()["state"] == "usage_limited", 30, "synthetic quota wait")
    waiting = status()
    origin_id = waiting["attempts"][0]["origin"]
    resume_at = waiting["resumeAt"]
    calls = fake_calls(state)
    assert len(calls) == 1 and calls[0]["mode"] == "session-id", calls
    session = calls[0]["session"]
    # Real process crash: kill both the chat service and the runner.
    first_runner.kill()
    first_runner.wait(timeout=10)
    server.kill()
    server.wait(timeout=10)
    time.sleep(max(0.0, resume_at - time.time()) + 0.3)
    # Restart only the chat service. Its startup sweep must continue the goal
    # without any resume command or new dispatch.
    server = serve()
    row = wait_for(
        lambda: store.db.execute(
            "SELECT state,auto_resumes FROM milestone_plans "
            "WHERE room=? AND state='active' AND auto_resumes=1",
            (room,),
        ).fetchone(),
        20,
        "startup auto-resume",
    )
    assert (row["state"], row["auto_resumes"]) == ("active", 1)
    # Restart the runner with the persisted session. It resumes the same task.
    second_runner = runner("--once")
    wait_for(lambda: status()["state"] == "needs_attention", 30, "resumed task completion")
    second_runner.wait(timeout=10)
    calls = fake_calls(state)
    assert len(calls) == 2, calls
    assert calls[1]["mode"] == "resume" and calls[1]["session"] == session, calls
    ended = status()
    assert ended["autoResumes"] == 1, ended
    assert len(ended["attempts"]) == 1 and ended["attempts"][0]["origin"] == origin_id
    work = store.db.execute(
        "SELECT c.work FROM work_chain c JOIN milestone_attempts a ON a.origin=c.origin WHERE a.room=?",
        (room,),
    ).fetchall()
    assert len(work) == 1, work
    work_id = work[0]["work"]
    charges = store.db.execute(
        "SELECT COUNT(*) AS n FROM milestone_charges WHERE work=?", (work_id,)
    ).fetchone()["n"]
    assert charges == 2, charges
    # Repeated wakeups stay single-shot: extra status reads and another idle
    # runner claim do not execute or write again.
    for _ in range(3):
        assert status()["state"] == "needs_attention"
    idle = runner("--once")
    idle.wait(timeout=10)
    time.sleep(1)
    calls = fake_calls(state)
    assert len(calls) == 2, calls
    assert store.db.execute(
        "SELECT COUNT(*) AS n FROM milestone_charges WHERE work=?", (work_id,)
    ).fetchone()["n"] == 2
    server.kill()
    server.wait(timeout=10)
    server_log.close()
    runner_log.close()
    result = {
        "ok": True,
        "state": ended["state"],
        "autoResumes": ended["autoResumes"],
        "attempts": len(ended["attempts"]),
        "sameTaskId": work_id,
        "leases": 2,
        "fakeCalls": calls,
        "session": session,
        "quotaFault": "synthetic fake_claude.c usage-limit text; no real model call",
        "processCrashes": [
            "SIGKILL text_runner.py after the quota interruption",
            "SIGKILL server.py serve before restart",
        ],
    }
    print(json.dumps(result, indent=2))


def probe(base, manager):
    try:
        http(base, manager, "GET", "/rooms")
        return True
    except Exception:
        return None


if __name__ == "__main__":
    main()
