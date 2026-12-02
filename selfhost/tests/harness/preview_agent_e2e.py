"""Targeted acceptance for concurrent persistent preview runners.

A user-created project, two partners and two rooms are set up through the
existing supervisor routes. Two independently provisioned runners (separate
state directories and device labels) run concurrently on the same host and
claim tasks dispatched through the same task API.

The real native Claude Code provider is reached only through the inherited
process environment (``model_env``); no gateway secret is copied into any
file. The test proves per-partner and per-topic session isolation, independent
restart/resume and independent cancellation. The committed receipt contains
only roles, devices, statuses, timings, content markers and hashes.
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
ENGINEER = "Implementation engineer"
REVIEWER = "Review engineer"
SHARED = "Preview shared"
SECOND = "Preview second"
INSTRUCTIONS = (
    "You are the project partner. Follow CURRENT_TASK exactly. Return exactly "
    "one JSON object with two fields: text (the marker named in CURRENT_TASK) "
    "and mentions (an empty array). Do not add any other field or text."
)
TASKS = {
    "a_one": "Reply with text exactly PREVIEW_A_ONE and use an empty mentions array.",
    "b_one": "Reply with text exactly PREVIEW_B_ONE and use an empty mentions array.",
    "a_topic": "Reply with text exactly PREVIEW_A_TOPIC and use an empty mentions array.",
    "a_two": "Reply with text exactly PREVIEW_A_TWO and use an empty mentions array.",
    "b_two": "Reply with text exactly PREVIEW_B_TWO and use an empty mentions array.",
    "a_cancel": "Reply with text exactly PREVIEW_A_CANCEL and use an empty mentions array.",
    "a_second": "Reply with text exactly PREVIEW_A_SECOND and use an empty mentions array.",
}


def _hash(value, length=16):
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:length]


def write_private(path, text):
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return path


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


def job(store, room, job_id):
    for row in store.work.list_room(room):
        if row["id"] == job_id:
            return row
    return None


async def wait_job(store, room, job_id, status, process, timeout):
    deadline = time.monotonic() + timeout
    current = None
    while time.monotonic() < deadline:
        if process.returncode is not None:
            raise RuntimeError("The preview runner exited before the task completed")
        current = job(store, room, job_id)
        if current is not None and current["status"] == status:
            return current
        if current is not None and current["status"] == "failed" and status != "failed":
            raise RuntimeError("A preview task failed")
        await asyncio.sleep(0.2)
    raise TimeoutError(f"Timed out waiting for {status}; last={current}")


async def stop(process):
    if process.returncode is None:
        process.terminate()
    try:
        await asyncio.wait_for(process.wait(), 10)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()


def runner_config(origin, actor, role, device, claude, model):
    return {
        "base_url": origin,
        "actor_id": actor,
        "role": role,
        "device": device,
        "harness": "claude",
        "binary": str(claude),
        "model": model,
        "model_env": True,
        "instructions": INSTRUCTIONS,
        "members": {},
        "project_files": False,
    }


async def start_runner(folder, name, config, token):
    config_file = write_private(folder / (name + ".json"), json.dumps(config))
    token_file = write_private(folder / (name + ".token"), token)
    state = folder / ("state-" + name)
    state.mkdir(mode=0o700, exist_ok=True)
    receipt = folder / (name + ".receipt.jsonl")
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(SELFHOST / "runner" / "preview_agent.py"),
        "--config",
        str(config_file),
        "--token-file",
        str(token_file),
        "--state",
        str(state),
        "--receipt",
        str(receipt),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )
    return process, receipt


async def verify(args, folder):
    folder = Path(folder)
    db_path = folder / "preview.sqlite"
    store = Store(db_path)
    supervisor = Supervisor(store)
    runners = RunnerAPI(store)
    processes = []
    started = time.monotonic()
    claude = Path(args.claude).resolve(strict=True)
    server = TestServer(build_app(db_path), host="127.0.0.1")
    try:
        owner = store.create_user("Preview owner")
        with store.transaction(True):
            engineer = store.register_bot(
                owner["actorId"],
                {"kind": "bot", "name": ENGINEER, "externalId": uid()},
            )["id"]
            reviewer = store.register_bot(
                owner["actorId"],
                {"kind": "bot", "name": REVIEWER, "externalId": uid()},
            )["id"]
            project = supervisor.create_project(
                owner["actorId"], "Preview project", [engineer, reviewer]
            )["projectId"]
            _, manager = supervisor.grant(project, "Preview manager", "manager", 1)
            _, engineer_token = runners.grant(project, engineer, 1)
            _, reviewer_token = runners.grant(project, reviewer, 1)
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
                        "memberIds": [engineer, reviewer],
                        "leaderId": engineer,
                    },
                )
            )["roomId"]

        async def dispatch(room, target, text, root=None):
            body = {"operationId": uid(), "targetId": target, "text": text}
            if root is not None:
                body["threadRootId"] = root
            return await request(
                base, manager, "POST", "/rooms/" + room + "/tasks", body
            )

        shared = await create_room(SHARED)
        second = await create_room(SECOND)

        engineer_process, engineer_receipt = await start_runner(
            folder,
            "engineer",
            runner_config(origin, engineer, ENGINEER, "linux-a", claude, args.model),
            engineer_token,
        )
        reviewer_process, reviewer_receipt = await start_runner(
            folder,
            "reviewer",
            runner_config(origin, reviewer, REVIEWER, "linux-b", claude, args.model),
            reviewer_token,
        )
        processes.extend([engineer_process, reviewer_process])

        # Both partners run concurrently in the same room.
        one_a = await dispatch(shared, engineer, TASKS["a_one"])
        one_b = await dispatch(shared, reviewer, TASKS["b_one"])
        await wait_job(store, shared, one_a["executionId"], "completed", engineer_process, args.timeout)
        await wait_job(store, shared, one_b["executionId"], "completed", reviewer_process, args.timeout)
        shared_messages = await messages(base, manager, shared)
        if not any("PREVIEW_A_ONE" in text for text in reply_texts(shared_messages, engineer)):
            raise AssertionError("Engineer did not report the first marker")
        if not any("PREVIEW_B_ONE" in text for text in reply_texts(shared_messages, reviewer)):
            raise AssertionError("Reviewer did not report the first marker")
        root = next(
            item["id"]
            for item in shared_messages
            if item.get("authorId") == engineer
            and any(
                block.get("text") == "PREVIEW_A_ONE"
                for block in item.get("content", [])
            )
        )

        # A topic in the same room keeps a separate session for the same partner.
        topic = await dispatch(shared, engineer, TASKS["a_topic"], root=root)
        await wait_job(store, shared, topic["executionId"], "completed", engineer_process, args.timeout)
        if not any(
            "PREVIEW_A_TOPIC" in text
            for text in reply_texts(await messages(base, manager, shared), engineer)
        ):
            raise AssertionError("Engineer did not report the topic marker")

        # Independent restart: stop the engineer, queue the next task, restart the
        # same state directory so the main conversation resumes.
        await stop(engineer_process)
        two_a = await dispatch(shared, engineer, TASKS["a_two"])
        engineer_process, _ = await start_runner(
            folder,
            "engineer",
            runner_config(origin, engineer, ENGINEER, "linux-a", claude, args.model),
            engineer_token,
        )
        processes.append(engineer_process)
        await wait_job(store, shared, two_a["executionId"], "completed", engineer_process, args.timeout)

        # The reviewer keeps working while the engineer restarts.
        two_b = await dispatch(shared, reviewer, TASKS["b_two"])
        await wait_job(store, shared, two_b["executionId"], "completed", reviewer_process, args.timeout)

        # Independent cancellation of one partner's queued task.
        await stop(engineer_process)
        cancel = await dispatch(second, engineer, TASKS["a_cancel"])
        queued = job(store, second, cancel["executionId"])
        run_epoch = queued["epoch"] + (1 if queued["status"] == "queued" else 0)
        async with ClientSession(
            headers={"Authorization": "Bearer " + owner["token"]}
        ) as session:
            async with session.post(
                origin
                + "/v1/conversations/"
                + second
                + "/executions/"
                + cancel["executionId"]
                + "/control?runEpoch="
                + str(run_epoch),
                json={"operationId": uid(), "action": "stop"},
            ) as response:
                response.raise_for_status()
                stopped = await response.json()
        if stopped["execution"]["status"] != "cancelled":
            raise AssertionError("Queued task was not cancelled")

        # Restart and continue in the second room.
        second_task = await dispatch(second, engineer, TASKS["a_second"])
        engineer_process, _ = await start_runner(
            folder,
            "engineer",
            runner_config(origin, engineer, ENGINEER, "linux-a", claude, args.model),
            engineer_token,
        )
        processes.append(engineer_process)
        await wait_job(store, second, second_task["executionId"], "completed", engineer_process, args.timeout)
        second_messages = await messages(base, manager, second)
        if not any(
            "PREVIEW_A_SECOND" in text for text in reply_texts(second_messages, engineer)
        ):
            raise AssertionError("Engineer did not report the second-room marker")
        if any(
            "PREVIEW_A_CANCEL" in text for text in reply_texts(second_messages, engineer)
        ):
            raise AssertionError("Cancelled task still produced a reply")

        audit = await request(
            base,
            manager,
            "POST",
            "/rooms/" + shared + "/tasks/" + two_a["taskId"] + "/reviews",
            {
                "operationId": uid(),
                "decision": "accepted",
                "note": "Accepted two concurrent partners and a resumed session.",
            },
        )

        engineer_events = [
            json.loads(line)
            for line in engineer_receipt.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        reviewer_events = [
            json.loads(line)
            for line in reviewer_receipt.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        shared_hash = _hash(shared)
        second_hash = _hash(second)
        eng_shared = [e for e in engineer_events if e.get("roomHash") == shared_hash]
        eng_second = [e for e in engineer_events if e.get("roomHash") == second_hash]
        rev_shared = [e for e in reviewer_events if e.get("roomHash") == shared_hash]
        if len(eng_shared) != 3 or len(eng_second) != 1 or len(rev_shared) != 2:
            raise AssertionError(
                f"Unexpected per-runner event counts: {len(eng_shared)}, "
                f"{len(eng_second)}, {len(rev_shared)}"
            )
        # engineer main conversation: task one, topic, task two
        if eng_shared[0]["sessionHash"] != eng_shared[2]["sessionHash"]:
            raise AssertionError("Restart did not resume the engineer main session")
        if eng_shared[0]["sessionHash"] == eng_shared[1]["sessionHash"]:
            raise AssertionError("Topic did not keep a separate session")
        if eng_second[0]["sessionHash"] in {
            event["sessionHash"] for event in eng_shared
        }:
            raise AssertionError("Second room reused a shared-room session")
        if rev_shared[0]["sessionHash"] != rev_shared[1]["sessionHash"]:
            raise AssertionError("Reviewer did not resume its own session")
        if rev_shared[0]["sessionHash"] == eng_shared[0]["sessionHash"]:
            raise AssertionError("Two partners shared a native session")
        if any(event.get("device") != "linux-a" for event in engineer_events):
            raise AssertionError("Engineer device label missing")
        if any(event.get("device") != "linux-b" for event in reviewer_events):
            raise AssertionError("Reviewer device label missing")
        config_document = runner_config(
            origin, engineer, ENGINEER, "linux-a", claude, args.model
        )
        if "settings_file" in config_document or config_document.get("model_env") is not True:
            raise AssertionError("Environment mode must not reference a settings file")
        serialized = json.dumps(engineer_events + reviewer_events, ensure_ascii=False)
        for raw in (engineer, reviewer, shared, second):
            if raw in serialized:
                raise AssertionError("A raw identifier leaked into the receipt")

        return {
            "result": "PASS",
            "model": args.model,
            "nativeHarness": "Claude Code native CLI",
            "modelConfig": "environment",
            "runners": [
                {
                    "device": "linux-a",
                    "role": ENGINEER,
                    "tasks": len(engineer_events),
                    "sharedMainSessionResumed": True,
                    "topicSessionSeparate": True,
                    "secondRoomSessionSeparate": True,
                },
                {
                    "device": "linux-b",
                    "role": REVIEWER,
                    "tasks": len(reviewer_events),
                    "sharedMainSessionResumed": True,
                },
            ],
            "concurrentSameHost": True,
            "restartCount": 2,
            "cancellation": {
                "taskHash": _hash(cancel["taskId"]),
                "status": stopped["execution"]["status"],
                "replyObserved": False,
            },
            "taskMarkers": [
                "PREVIEW_A_ONE",
                "PREVIEW_B_ONE",
                "PREVIEW_A_TOPIC",
                "PREVIEW_A_TWO",
                "PREVIEW_B_TWO",
                "PREVIEW_A_SECOND",
            ],
            "finalReview": audit["decision"],
            "workerTurns": engineer_events + reviewer_events,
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
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--output", type=Path, required=True, help="Directory for acceptance.json")
    args = parser.parse_args()
    os.umask(0o077)
    parent = Path(args.dir)
    if not parent.is_dir() or parent.stat().st_mode & 0o077:
        raise SystemExit("--dir must be an existing private directory")
    if not (
        os.environ.get("ANTHROPIC_BASE_URL")
        and (
            os.environ.get("ANTHROPIC_AUTH_TOKEN")
            or os.environ.get("ANTHROPIC_API_KEY")
        )
    ):
        raise SystemExit("The operator model environment is required")
    with tempfile.TemporaryDirectory(dir=parent, prefix="preview-concurrent-") as temporary:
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
