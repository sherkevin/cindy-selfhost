"""Targeted acceptance for the persistent preview runner.

A user-created project, two rooms and one partner are set up through the
existing supervisor routes. Two different task prompts are dispatched through
the same task API. The persistent ``preview_agent.py`` claims them, runs the
real native Claude Code provider, reports the reply, is restarted between the
two room-A tasks, and resumes the same native session per room while the
second room keeps a separate session.

The committed receipt contains only roles, statuses, timings, content markers
and hashes. No token, raw job id, raw room id or raw native session id is
written. The only model settings file is a private reference under the test
folder; ``selfhost/models`` is not touched.
"""

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time

HARNESS = Path(__file__).resolve().parent
SELFHOST = HARNESS.parents[1]
for _part in ("runner", "chat"):
    _path = str(SELFHOST / _part)
    if _path not in sys.path:
        sys.path.insert(0, _path)

import preview_agent as preview  # noqa: E402
from aiohttp import ClientSession  # noqa: E402
from aiohttp.test_utils import TestServer  # noqa: E402
from runner_api import RunnerAPI  # noqa: E402
from server import build_app  # noqa: E402
from store import Store, uid  # noqa: E402
from supervisor import Supervisor  # noqa: E402

MODEL = preview.EXAMPLE_CONFIG["model"]
ROOM_A = "Preview alpha"
ROOM_B = "Preview beta"
TASKS = {
    "alpha_first": "Reply with text exactly PREVIEW_ALPHA_READY and use an empty mentions array.",
    "alpha_second": "Reply with text exactly PREVIEW_ALPHA_SECOND and use an empty mentions array.",
    "beta_first": "Reply with text exactly PREVIEW_BETA_READY and use an empty mentions array.",
}
INSTRUCTIONS = (
    "You are the Implementation engineer for this project. Follow CURRENT_TASK "
    "exactly. Return exactly one JSON object with two fields: text (the marker "
    "named in CURRENT_TASK) and mentions (an empty array). Do not add any other "
    "field or text."
)


def _hash(value, length=16):
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:length]


def write_private(path, text):
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return path


def model_settings(folder, model, settings=None):
    if settings is not None:
        return Path(settings)
    environment = {
        name: os.environ[name]
        for name in ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")
        if os.environ.get(name)
    }
    if "ANTHROPIC_BASE_URL" not in environment or not (
        {"ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"} & set(environment)
    ):
        raise RuntimeError("Provide --settings or the operator model environment")
    return write_private(
        folder / "model-settings.json",
        json.dumps({"model": model, "env": environment}),
    )


async def request(base, token, method, route, body=None):
    async with ClientSession(headers={"Authorization": "Bearer " + token}) as session:
        async with session.request(method, base + route, json=body) as response:
            response.raise_for_status()
            return await response.json()


async def messages(base, manager, room):
    return (await request(base, manager, "GET", "/rooms/" + room + "/messages"))[
        "items"
    ]


def reply_texts(items, actor):
    texts = []
    for item in items:
        if item.get("authorId") != actor:
            continue
        for block in item.get("content", []):
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                texts.append(block["text"])
    return texts


async def wait_completed(store, room, count, process, timeout):
    deadline = time.monotonic() + timeout
    jobs = []
    while time.monotonic() < deadline:
        if process is not None and process.returncode is not None:
            raise RuntimeError("The preview runner exited before the task completed")
        with store.transaction():
            jobs = store.work.list_room(room)
        if any(job["status"] in ("failed", "cancelled") for job in jobs):
            raise RuntimeError("A preview task failed or was cancelled")
        if len(jobs) >= count and all(job["status"] == "completed" for job in jobs):
            return jobs
        await asyncio.sleep(0.25)
    raise TimeoutError(f"Timed out with {len(jobs)} jobs in one room")


async def stop(process):
    if process.returncode is None:
        process.terminate()
    try:
        await asyncio.wait_for(process.wait(), 10)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()


async def verify(args, folder):
    folder = Path(folder)
    db_path = folder / "preview.sqlite"
    store = Store(db_path)
    supervisor = Supervisor(store)
    runners = RunnerAPI(store)
    processes = []
    started = time.monotonic()
    settings = model_settings(folder, args.model, args.settings)
    claude = Path(args.claude).resolve(strict=True)
    server = TestServer(build_app(db_path), host="127.0.0.1")
    try:
        owner = store.create_user("Preview owner")["actorId"]
        with store.transaction(True):
            partner = store.register_bot(
                owner,
                {
                    "kind": "bot",
                    "name": "Implementation engineer",
                    "externalId": uid(),
                },
            )["id"]
            project = supervisor.create_project(owner, "Preview project", [partner])[
                "projectId"
            ]
            _, manager = supervisor.grant(project, "Preview manager", "manager", 1)
            _, runner_token = runners.grant(project, partner, 1)
        await server.start_server()
        origin = str(server.make_url("/")).rstrip("/")
        base = origin + "/selfhost/v1/projects/" + project

        async def create_room(name):
            return (
                await request(
                    base,
                    manager,
                    "POST",
                    "/rooms",
                    {
                        "operationId": uid(),
                        "name": name,
                        "memberIds": [partner],
                        "leaderId": partner,
                    },
                )
            )["roomId"]

        room_a = await create_room(ROOM_A)
        room_b = await create_room(ROOM_B)

        config = {
            "base_url": origin,
            "actor_id": partner,
            "role": "Implementation engineer",
            "harness": "claude",
            "binary": str(claude),
            "model": args.model,
            "settings_file": str(settings),
            "instructions": INSTRUCTIONS,
            "members": {},
            "project_files": False,
        }
        config_file = write_private(folder / "runner.json", json.dumps(config))
        token_file = write_private(folder / "runner.token", runner_token)
        state_dir = folder / "state"
        state_dir.mkdir(mode=0o700, exist_ok=True)
        receipt = folder / "receipt.jsonl"
        print(
            json.dumps(
                {
                    "status": "ready",
                    "projectHash": _hash(project),
                    "roomAHashes": _hash(room_a),
                    "roomBHashes": _hash(room_b),
                }
            ),
            flush=True,
        )

        async def start_runner():
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                str(SELFHOST / "runner" / "preview_agent.py"),
                "--config",
                str(config_file),
                "--token-file",
                str(token_file),
                "--state",
                str(state_dir),
                "--receipt",
                str(receipt),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                env={**os.environ, "PYTHONUNBUFFERED": "1"},
            )
            processes.append(process)
            return process

        async def dispatch(room, text):
            return await request(
                base,
                manager,
                "POST",
                "/rooms/" + room + "/tasks",
                {"operationId": uid(), "targetId": partner, "text": text},
            )

        first = await start_runner()
        task_one = await dispatch(room_a, TASKS["alpha_first"])
        await wait_completed(store, room_a, 1, first, args.timeout)
        first_reply = reply_texts(await messages(base, manager, room_a), partner)
        if not any("PREVIEW_ALPHA_READY" in text for text in first_reply):
            raise AssertionError("The first task did not report its marker")

        # Restart the runner between the two room-A tasks. The persisted lane
        # must resume the same native session for the second task.
        await stop(first)
        task_two = await dispatch(room_a, TASKS["alpha_second"])
        second = await start_runner()
        await wait_completed(store, room_a, 2, second, args.timeout)
        room_a_replies = reply_texts(await messages(base, manager, room_a), partner)
        if not any("PREVIEW_ALPHA_SECOND" in text for text in room_a_replies):
            raise AssertionError("The second task did not report its marker")

        # A different room for the same partner must keep a separate session.
        task_three = await dispatch(room_b, TASKS["beta_first"])
        await wait_completed(store, room_b, 1, second, args.timeout)
        room_b_replies = reply_texts(await messages(base, manager, room_b), partner)
        if not any("PREVIEW_BETA_READY" in text for text in room_b_replies):
            raise AssertionError("The second room did not report its marker")

        audit = await request(
            base,
            manager,
            "POST",
            "/rooms/" + room_a + "/tasks/" + task_two["taskId"] + "/reviews",
            {
                "operationId": uid(),
                "decision": "accepted",
                "note": "Accepted two consecutive preview tasks in one resumed session.",
            },
        )

        receipt_events = [
            json.loads(line)
            for line in receipt.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        room_a_events = [e for e in receipt_events if e.get("roomHash") == _hash(room_a)]
        room_b_events = [e for e in receipt_events if e.get("roomHash") == _hash(room_b)]
        if len(room_a_events) != 2 or len({e["sessionHash"] for e in room_a_events}) != 1:
            raise AssertionError("Restart did not resume one native room-A session")
        if len(room_b_events) != 1:
            raise AssertionError("Unexpected number of room-B turns")
        if room_a_events[0]["sessionHash"] == room_b_events[0]["sessionHash"]:
            raise AssertionError("Room sessions were not separate")
        serialized = json.dumps(receipt_events, ensure_ascii=False)
        for raw in (partner, room_a, room_b):
            if raw in serialized:
                raise AssertionError("A raw identifier leaked into the receipt")

        return {
            "result": "PASS",
            "model": args.model,
            "nativeHarness": "Claude Code native CLI",
            "tasksDispatched": 3,
            "tasksCompleted": 3,
            "rooms": [
                {
                    "roomHash": _hash(room_a),
                    "tasks": 2,
                    "resumedAcrossRestart": True,
                    "sessionHash": room_a_events[0]["sessionHash"],
                },
                {
                    "roomHash": _hash(room_b),
                    "tasks": 1,
                    "resumedAcrossRestart": False,
                    "sessionHash": room_b_events[0]["sessionHash"],
                },
            ],
            "restartCount": 1,
            "taskMarkers": [
                "PREVIEW_ALPHA_READY",
                "PREVIEW_ALPHA_SECOND",
                "PREVIEW_BETA_READY",
            ],
            "finalReview": audit["decision"],
            "configCheck": {
                "role": config["role"],
                "harness": config["harness"],
                "projectFiles": config["project_files"],
            },
            "workerTurns": receipt_events,
            "taskHashes": [_hash(task_one["taskId"]), _hash(task_two["taskId"]), _hash(task_three["taskId"])],
            "elapsedSeconds": round(time.monotonic() - started, 1),
        }
    finally:
        for process in processes:
            await stop(process)
        await server.close()
        store.db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, required=True, help="Existing private parent directory")
    parser.add_argument("--claude", type=Path, required=True, help="Native Claude Code ELF")
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--settings", type=Path, help="Private operator model settings reference")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--output", type=Path, required=True, help="Directory for acceptance.json")
    args = parser.parse_args()
    os.umask(0o077)
    parent = Path(args.dir)
    if not parent.is_dir() or parent.stat().st_mode & 0o077:
        raise SystemExit("--dir must be an existing private directory")
    with tempfile.TemporaryDirectory(dir=parent, prefix="preview-runner-") as temporary:
        folder = Path(temporary)
        folder.chmod(0o700)
        for key in (
            "HOME",
            "TMPDIR",
            "XDG_CONFIG_HOME",
            "XDG_CACHE_HOME",
            "XDG_DATA_HOME",
            "XDG_STATE_HOME",
        ):
            location = folder / key.lower()
            location.mkdir(mode=0o700)
            os.environ[key] = str(location)
        receipt = asyncio.run(verify(args, folder))
    args.output.mkdir(mode=0o700, parents=True, exist_ok=True)
    (args.output / "acceptance.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(receipt, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
