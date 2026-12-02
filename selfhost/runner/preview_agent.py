"""Local preview operator entrypoint: one real partner, one isolated project.

This command provisions a private project, a leader, a room and one real
engineering role, configures the room's file delivery, starts the loopback
chat service, and runs the operator-approved native harness through the
existing text runner, template host and the four project file MCP tools.

A deterministic loopback leader requests the role; the real native partner
then creates, inspects and verifies actual files. Production deployments keep
running the chat service and the text/template hosts from ``selfhost/chat``
and ``selfhost/runner`` with their own grants. This entrypoint only automates
the local preview path so an operator can see the loop without writing glue.
"""

import argparse
import asyncio
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import uuid

SELFHOST = Path(__file__).resolve().parents[1]
for _part in ("chat", "runner"):
    _path = str(SELFHOST / _part)
    if _path not in sys.path:
        sys.path.insert(0, _path)

from aiohttp import ClientSession, web  # noqa: E402
from delivery import Delivery, config as configure_delivery  # noqa: E402
from recruitment import Recruitment  # noqa: E402
from runner_api import RunnerAPI  # noqa: E402
from server import build_app  # noqa: E402
from store import Store, uid  # noqa: E402
from supervisor import Supervisor  # noqa: E402

DEFAULT_MODEL = "tencent-cloud/deepseek-v4.1-flash-1017[1m]"

# The operator controls the role and the tool policy. The task text, which is
# the only content that comes from the group, cannot select an executable,
# a model, a file outside the manifest, or a command.
PREVIEW_INSTRUCTIONS = (
    "You work on one small isolated preview project. "
    "Follow CURRENT_TASK exactly. Call list_files first to see the files this room allows. "
    "Create a new file with write_file and previousSha256 null. To change an existing file, "
    "call read_file first and pass its exact sha256 as previousSha256. "
    "After writing every required file, call check_delivery and correct each failing item "
    "until it reports passed true. Use only the four mcp__project tools; there is no shell "
    "and there are no built-in file tools. Then reply with the marker named in CURRENT_TASK "
    "and an empty mentions array."
)

LEADER_INSTRUCTIONS = (
    "You are the project lead for this preview. When CURRENT_TASK starts with "
    "RECRUIT, take the text after the first colon and give that exact text to the "
    "approved role named before the colon. Do not do the engineering work yourself."
)

PREVIEW_MANIFEST = {
    "files": ["index.html", "theme.css", "status.json", "notes.md"],
    "roles": {
        "engineering": {
            "read": ["index.html", "theme.css", "status.json", "notes.md"],
            "write": ["index.html", "theme.css", "status.json", "notes.md"],
            "check": True,
        }
    },
    "checks": [
        {"name": "Preview board heading", "file": "index.html", "contains": "Preview Board"},
        {"name": "Narrow layout", "file": "theme.css", "contains": "@media"},
        {"name": "Preview status", "file": "status.json", "contains": "PREVIEW_READY"},
        {"name": "Handoff notes", "file": "notes.md", "contains": "Handoff"},
        {"name": "Passive HTML", "file": "index.html", "format": "plain-html"},
        {"name": "Local CSS", "file": "theme.css", "format": "local-css"},
    ],
}

PREVIEW_TASK = (
    "Build the preview board in this isolated project. Create these four files "
    "with the project file tools. "
    "1) index.html: a complete semantic HTML5 page with the title Preview Board, "
    "exactly one local stylesheet link to theme.css, an h1 containing Preview Board, "
    "and at least two section elements. No style tags, inline styles, scripts, forms, "
    "images, external links or external resources. "
    "2) theme.css: readable responsive CSS with at least one @media rule and only "
    "local rules; no url(), @import, escapes or executable CSS. "
    "3) status.json: a JSON object containing the exact token PREVIEW_READY. "
    "4) notes.md: short handoff notes containing the exact word Handoff. "
    "Use write_file with previousSha256 null for each new file. Then call "
    "check_delivery and fix every failing item until it passes. Reply PREVIEW_READY "
    "and use an empty mentions array."
)


def _private(path):
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir() or path.stat().st_mode & 0o077:
        raise ValueError("Expected a private directory")
    return path.resolve()


def operator_settings(root, model, settings=None):
    """Return an absolute operator settings file, never printing its contents."""
    if settings is not None:
        path = Path(settings)
        if not path.is_absolute() or not path.is_file():
            raise ValueError("Expected an absolute operator settings file")
        return path
    env = {
        name: os.environ[name]
        for name in ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")
        if os.environ.get(name)
    }
    if "ANTHROPIC_BASE_URL" not in env or not (
        {"ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"} & set(env)
    ):
        raise ValueError("Provide --settings or the operator model environment")
    path = _private(root) / "model-settings.json"
    path.write_text(json.dumps({"model": model, "env": env}), encoding="utf-8")
    path.chmod(0o600)
    return path


def _services(store):
    supervisor = Supervisor(store)
    runners = RunnerAPI(store)
    recruiting = Recruitment(store, runners, initialize=False)
    delivery = Delivery(store, runners)
    return supervisor, runners, recruiting, delivery


def provision(
    store,
    *,
    owner_name,
    project_name,
    leader_role,
    template_key,
    template_role,
    harness,
    binary,
    leader_binary,
    model,
    settings_file,
    slots=2,
    instructions=PREVIEW_INSTRUCTIONS,
):
    """Create the owner, leader, project, manager grant, runner grant and template."""
    supervisor, runners, recruiting, _delivery = _services(store)
    owner = store.create_user(owner_name)["actorId"]
    with store.transaction(True):
        leader = store.register_bot(
            owner, {"kind": "bot", "name": leader_role, "externalId": uid()}
        )["id"]
        project = supervisor.create_project(owner, project_name, [leader])["projectId"]
        _, manager = supervisor.grant(project, "Preview manager", "manager", 1)
        _, leader_grant = runners.grant(project, leader, 1)
        recruiting.limit(project, slots)
        host, host_token = recruiting.add_host(project, "Preview worker host", slots)
        recruiting.add_template(project, template_key, template_role, host, harness)
    return {
        "owner": owner,
        "leader": leader,
        "leaderGrant": leader_grant,
        "project": project,
        "manager": manager,
        "host": host,
        "hostToken": host_token,
        "templateKey": template_key,
        "templateRole": template_role,
        "template": {
            "role": template_role,
            "harness": harness,
            "binary": str(binary),
            "model": model,
            "settings_file": str(settings_file),
            "members": {},
            "allowed_roles": [],
            "instructions": instructions,
            "project_files": True,
        },
        "leaderConfig": {
            "role": leader_role,
            "harness": "codex",
            "actor_id": leader,
            "binary": str(leader_binary),
            "model": "fixture",
            "members": {},
            "recruit_keys": [template_key],
            "instructions": LEADER_INSTRUCTIONS,
        },
    }


def configure_room_delivery(store, project, room, root, manifest):
    delivery = Delivery(store, RunnerAPI(store))
    with store.transaction(True):
        configure_delivery(store.db, project, room, _private(root), manifest)
    return delivery


@asynccontextmanager
async def start_service(db_path):
    """Run the real chat service on an ephemeral loopback port."""
    app = build_app(Path(db_path))
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        port = runner.addresses[0][1]
        yield f"http://127.0.0.1:{port}"
    finally:
        await runner.cleanup()


def start_fixture():
    """Deterministic loopback leader used only to request the approved role."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), LeadFixture)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return f"http://127.0.0.1:{server.server_port}/v1", server, thread


class LeadFixture(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        if self.path != "/v1/responses":
            return self.send_error(404)
        length = int(self.headers.get("Content-Length", 0))
        if not 0 < length < 4_000_000:
            return self.send_error(400)
        try:
            body = json.loads(self.rfile.read(length))
            if body.get("model") != "fixture":
                raise ValueError("unexpected model")
            user = [
                entry.get("content", "")
                for entry in body.get("input", [])
                if isinstance(entry, dict) and entry.get("role") == "user"
            ]
            answer = self.reply(user)
        except (ValueError, KeyError, TypeError, UnicodeError):
            return self.send_error(422)
        request_id = "resp_" + uuid.uuid4().hex
        message_id = "msg_" + uuid.uuid4().hex
        item = {
            "type": "message",
            "id": message_id,
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": answer, "annotations": []}],
        }
        response = {
            "id": request_id,
            "object": "response",
            "created_at": int(time.time()),
            "model": "fixture",
            "status": "completed",
            "output": [item],
            "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
        }
        events = [
            (
                "response.created",
                {"response": {**response, "status": "in_progress", "output": []}},
            ),
            (
                "response.output_item.added",
                {"output_index": 0, "item": {**item, "status": "in_progress", "content": []}},
            ),
            (
                "response.output_text.delta",
                {
                    "item_id": message_id,
                    "output_index": 0,
                    "content_index": 0,
                    "delta": answer,
                },
            ),
            ("response.output_item.done", {"output_index": 0, "item": item}),
            ("response.completed", {"response": response}),
        ]
        data = "".join(
            "event: "
            + kind
            + "\ndata: "
            + json.dumps({"type": kind, "sequence_number": n, **fields})
            + "\n\n"
            for n, (kind, fields) in enumerate(events)
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    @staticmethod
    def reply(messages):
        text = messages[-1] if messages else ""
        if isinstance(text, list):
            text = "\n".join(
                block.get("text", "") for block in text if isinstance(block, dict)
            )
        raw = str(text).rsplit("CURRENT_TASK\n", 1)[-1]
        task = json.loads(raw)["text"]
        prefix, separator, payload = task.partition(": ")
        if not separator or not prefix.startswith("RECRUIT "):
            return json.dumps({"text": "LEAD_ACK", "mentions": []})
        key = prefix.removeprefix("RECRUIT ").strip()
        return json.dumps(
            {"text": payload, "mentions": [], "recruitTemplates": [key]}
        )


async def request(base, token, method, route, body=None):
    async with ClientSession(headers={"Authorization": "Bearer " + token}) as session:
        async with session.request(method, base + route, json=body) as response:
            response.raise_for_status()
            return await response.json()


def project_base(origin, project):
    return origin + "/selfhost/v1/projects/" + project


async def create_room(base, manager, project, name, leader):
    return await request(
        base,
        manager,
        "POST",
        "/rooms",
        {
            "operationId": uid(),
            "name": name,
            "memberIds": [leader],
            "leaderId": leader,
        },
    )


async def dispatch(base, manager, room, target, text):
    return await request(
        base,
        manager,
        "POST",
        "/rooms/" + room + "/tasks",
        {"operationId": uid(), "targetId": target, "text": text},
    )


async def review(base, manager, room, task, note, evidence=None):
    body = {"operationId": uid(), "decision": "accepted", "note": note}
    if evidence is not None:
        body["evidenceMessageId"] = evidence
    return await request(
        base, manager, "POST", "/rooms/" + room + "/tasks/" + task + "/reviews", body
    )


async def snapshot(base, manager, room):
    return await request(base, manager, "GET", "/rooms/" + room + "/delivery")


def write_host(
    folder, *, origin, template_key, template, host_token, max_workers=2
):
    folder = _private(folder)
    template_file = folder / (template_key + ".json")
    template_file.write_text(json.dumps(template), encoding="utf-8")
    template_file.chmod(0o600)
    config_file = folder / "host.json"
    config_file.write_text(
        json.dumps(
            {
                "base_url": origin,
                "max_workers": max_workers,
                "templates": {template_key: str(template_file)},
            }
        ),
        encoding="utf-8",
    )
    config_file.chmod(0o600)
    token_file = folder / "host.token"
    token_file.write_text(host_token, encoding="ascii")
    token_file.chmod(0o600)
    return config_file, token_file, folder / "state"


def write_leader(folder, *, origin, config, token, fixture_url):
    folder = _private(folder)
    document = {**config, "base_url": origin, "codex_base_url": fixture_url}
    config_file = folder / "leader.json"
    config_file.write_text(json.dumps(document), encoding="utf-8")
    config_file.chmod(0o600)
    token_file = folder / "leader.token"
    token_file.write_text(token, encoding="ascii")
    token_file.chmod(0o600)
    return config_file, token_file, folder / "state"


async def spawn_process(program, config_file, token_file, state_dir, *, once=False):
    _private(state_dir)
    command = [
        sys.executable,
        str(program),
        "--config",
        str(config_file),
        "--token-file",
        str(token_file),
        "--state",
        str(state_dir),
    ]
    if once:
        command.append("--once")
    return await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )


async def collect_events(process, records, *, limit=64):
    async for line in process.stdout:
        if len(line) >= 16_384:
            continue
        try:
            event = json.loads(line)
        except (UnicodeError, ValueError):
            continue
        if isinstance(event, dict) and event.get("jobId"):
            records.append(
                {
                    key: event[key]
                    for key in (
                        "role",
                        "status",
                        "jobId",
                        "roomId",
                        "nativeSessionId",
                        "nativeElapsedSeconds",
                        "heartbeatCount",
                        "errorCategory",
                        "errorAt",
                        "reason",
                    )
                    if key in event
                }
            )
            if len(records) >= limit:
                return


async def wait_jobs(store, room, count, processes, timeout=600, events=None):
    deadline = time.monotonic() + timeout
    jobs, messages = [], []
    while time.monotonic() < deadline:
        if any(process.returncode is not None for process in processes):
            raise RuntimeError("A preview process exited before the task completed")
        with store.transaction():
            jobs = store.work.list_room(room)
            messages = list(reversed(store.page(room, {"all": "true"})))
        failed = [dict(job) for job in jobs if job["status"] in ("failed", "cancelled")]
        if failed:
            raise RuntimeError(
                "A preview task failed or was cancelled: "
                + json.dumps(failed, ensure_ascii=False)[:2000]
                + "; events="
                + json.dumps(events or [], ensure_ascii=False)[:4000]
            )
        if len(jobs) >= count and all(job["status"] == "completed" for job in jobs):
            return jobs, messages
        await asyncio.sleep(0.25)
    raise TimeoutError(f"Timed out with {len(jobs)} jobs and {len(messages)} messages")


def role_bot(store, project, template_key):
    row = store.db.execute(
        "SELECT bot FROM recruit_templates WHERE project=? AND key=?",
        (project, template_key),
    ).fetchone()
    if not row or not row["bot"]:
        raise AssertionError("The approved role was never recruited")
    return row["bot"]


def verify_snapshot(data, manifest):
    """Check every snapshot file against its bytes and every recorded check."""
    files = {item["name"]: item for item in data["files"]}
    if set(files) != set(manifest["files"]):
        raise AssertionError(
            "Delivered files differ: " + json.dumps(sorted(files), ensure_ascii=False)
        )
    for name, item in files.items():
        digest = hashlib.sha256(item["text"].encode("utf-8")).hexdigest()
        if digest != item["sha256"]:
            raise AssertionError("Snapshot hash mismatch for " + name)
        if item["revision"] < 1:
            raise AssertionError("Snapshot revision missing for " + name)
    checks = [
        receipt["result"]
        for receipt in data["receipts"]
        if receipt.get("action") == "check_delivery"
    ]
    if not checks or not checks[-1]["passed"]:
        raise AssertionError("No passing check_delivery receipt")
    return files, checks[-1]


async def run_preview(options, folder):
    """Provision and run one real engineering task; return a sanitized receipt."""
    folder = _private(folder)
    db_path = folder / "preview.sqlite"
    store = Store(db_path)
    processes = []
    observers = []
    events = []
    started = time.monotonic()
    settings = operator_settings(folder, options.model, getattr(options, "settings", None))
    binary = Path(options.binary).resolve(strict=True)
    leader_binary = Path(options.codex).resolve(strict=True)
    fixture_url, fixture, fixture_thread = start_fixture()
    try:
        provisioned = provision(
            store,
            owner_name="Preview owner",
            project_name="Preview engineering",
            leader_role="Preview lead",
            template_key="engineering",
            template_role="Implementation engineer",
            harness="claude",
            binary=binary,
            leader_binary=leader_binary,
            model=options.model,
            settings_file=settings,
        )
        async with start_service(db_path) as origin:
            base = project_base(origin, provisioned["project"])
            room = (
                await create_room(
                    base,
                    provisioned["manager"],
                    provisioned["project"],
                    "Preview delivery",
                    provisioned["leader"],
                )
            )["roomId"]
            configure_room_delivery(
                store,
                provisioned["project"],
                room,
                folder / "delivery",
                PREVIEW_MANIFEST,
            )
            leader_config, leader_token, leader_state = write_leader(
                folder / "leader",
                origin=origin,
                config=provisioned["leaderConfig"],
                token=provisioned["leaderGrant"],
                fixture_url=fixture_url,
            )
            host_config, host_token, host_state = write_host(
                folder / "host",
                origin=origin,
                template_key="engineering",
                template=provisioned["template"],
                host_token=provisioned["hostToken"],
            )
            leader = await spawn_process(
                SELFHOST / "runner" / "text_runner.py",
                leader_config,
                leader_token,
                leader_state,
            )
            host = await spawn_process(
                SELFHOST / "runner" / "template_host.py",
                host_config,
                host_token,
                host_state,
            )
            processes.extend([leader, host])
            observers.append(asyncio.create_task(collect_events(leader, events)))
            observers.append(asyncio.create_task(collect_events(host, events)))
            initial = await dispatch(
                base,
                provisioned["manager"],
                room,
                provisioned["leader"],
                "RECRUIT engineering: " + PREVIEW_TASK,
            )
            jobs, messages = await wait_jobs(
                store, room, 2, processes, options.timeout, events
            )
            data = await snapshot(base, provisioned["manager"], room)
            files, check = verify_snapshot(data, PREVIEW_MANIFEST)
            engineer = role_bot(store, provisioned["project"], "engineering")
            audit = await review(
                base,
                provisioned["manager"],
                room,
                initial["taskId"],
                "Accepted the preview board after the fixed delivery checks passed.",
                messages[-1]["id"] if messages else None,
            )
            await asyncio.sleep(0)
            return {
                "result": "PASS",
                "model": options.model,
                "harness": "claude",
                "roomId": room,
                "leaderBotId": provisioned["leader"],
                "engineerBotId": engineer,
                "jobsCompleted": len(jobs),
                "messages": len(messages),
                "files": [
                    {
                        "name": item["name"],
                        "revision": item["revision"],
                        "sha256": item["sha256"],
                    }
                    for item in files.values()
                ],
                "finalCheckPassed": check["passed"],
                "finalReview": audit["decision"],
                "workerTurns": events,
                "elapsedSeconds": round(time.monotonic() - started, 1),
            }
    finally:
        for process in processes:
            if process.returncode is None:
                process.terminate()
        for process in processes:
            try:
                await asyncio.wait_for(process.wait(), 10)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
        await asyncio.gather(*observers, return_exceptions=True)
        fixture.shutdown()
        fixture.server_close()
        fixture_thread.join()
        store.db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, required=True, help="Existing private parent directory")
    parser.add_argument("--binary", type=Path, required=True, help="Installed native Claude Code ELF")
    parser.add_argument("--codex", type=Path, required=True, help="Installed native Codex ELF for the deterministic leader")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--settings", type=Path, help="Operator settings file; defaults to the model environment")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--output", type=Path, help="Optional receipt path")
    args = parser.parse_args()
    os.umask(0o077)
    parent = _private(args.dir)
    with tempfile.TemporaryDirectory(dir=parent, prefix="preview-") as temporary:
        folder = _private(temporary)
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
        receipt = asyncio.run(run_preview(args, folder))
    if args.output:
        args.output.write_text(
            json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(json.dumps(receipt, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
