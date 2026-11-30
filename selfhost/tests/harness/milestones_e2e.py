"""One real, finite multi-stage project. Event-driven test observer, no artificial work/waits."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import time

from dynamic_e2e import (
    ROOT,
    Recruitment,
    RunnerAPI,
    Store,
    Supervisor,
    TestServer,
    build_app,
    uid,
)
from team_e2e import configure, request
from delivery import Delivery, config
from milestones import Milestones

ROLES = {
    "product": "Product manager",
    "engineering": "Operations engineer",
    "design": "Documentation designer",
    "review": "Independent reviewer",
}
LEAD = "Project lead"
DOCS = ["setup.md", "recovery.md", "audit.md", "index.html", "theme.css", "reviews.md"]
AUTH = {
    "product": ["setup.md"],
    "engineering": ["recovery.md"],
    "design": ["audit.md", "index.html", "theme.css"],
    "review": ["reviews.md"],
}
STEPS = [
    (
        "setup",
        "product",
        {"setup.md": ["0700", "project_files", "reader", "manager"]},
        "Write setup.md, a useful quick start for a colleague operating a self-hosted project. Explain the private 0700 room directory, "
        "the per-role project_files setting and which reader, reviewer and manager credentials a colleague uses. Give a concrete least-privilege example. Never include any real identity, host or secret.",
    ),
    (
        "recovery",
        "engineering",
        {"recovery.md": ["FILE_CHANGED_READ_AGAIN", "STALE_EXECUTOR", "SHA-256"]},
        "Read setup.md, then write recovery.md, an actionable troubleshooting guide. Cover using read_file before retrying a competing edit (FILE_CHANGED_READ_AGAIN), "
        "an expired task lease (STALE_EXECUTOR), and distinguishing file SHA-256 from credentials. For each give the symptom, a safe diagnostic and a recovery step. Do not invent services.",
    ),
    (
        "audit",
        "design",
        {"audit.md": ["export_delivery.py", ".delivery/receipt.json", "sha256"]},
        "Read setup.md and recovery.md and write audit.md, a practical checklist for an outside reviewer. Show how to use export_delivery.py with a private reader token file, "
        "compare each sha256, inspect .delivery/receipt.json and retrieve an earlier file by its SHA-256 via the documented route "
        "GET /selfhost/v1/projects/{project}/rooms/{room}/delivery/{name}/{sha256}. Include a worked verification with placeholders; do not claim to have deployed anything.",
    ),
    (
        "release",
        "design",
        {
            "index.html": [
                "Operator field guide",
                "FILE_CHANGED_READ_AGAIN",
                "export_delivery.py",
                "theme.css",
            ],
            "theme.css": ["@media"],
        },
        "Read setup.md, recovery.md and audit.md. Deliver index.html and theme.css as an accessible, standalone, concise control-room field guide. "
        "Use exact heading Operator field guide, with three practical sections covering setup, recovery and audit. Include FILE_CHANGED_READ_AGAIN and export_delivery.py. "
        "Only semantic static HTML and a link to theme.css; no scripts, inline styles, forms, SVG, images or external links. Write responsive local CSS with a @media rule and no external resources.",
    ),
]


def definition():
    criteria = []
    steps = []
    for key, writer, requirements, objective in STEPS:
        ids = []
        for name, markers in requirements.items():
            for marker in markers:
                cid = f"{key}: {marker} in {name}"
                criteria.append({"name": cid, "file": name, "contains": marker})
                ids.append(cid)
        if key == "release":
            for path, style in (
                ("index.html", "plain-html"),
                ("theme.css", "local-css"),
            ):
                cid = f"{key}: {style}"
                criteria.append({"name": cid, "file": path, "format": style})
                ids.append(cid)
        steps.append(
            {
                "key": key,
                "objective": objective,
                "reviewer": "review",
                "writers": dict.fromkeys(requirements, writer),
                "checks": ids,
            }
        )
    return {
        "files": DOCS,
        "roles": {
            k: {"read": DOCS, "write": v, "check": k == "review"}
            for k, v in AUTH.items()
        },
        "checks": criteria,
    }, {"maxStarts": 40, "maxSeconds": 3600, "maxResumes": 1, "stages": steps}


def rules(key):
    if key == "lead":
        return (
            "Coordinate the operator field guide. When CURRENT_TASK begins PROJECT_STAGE, recruit the exact writer template listed in that "
            "stage's Required current-stage file updates. In the recruitment text give the stage key and the whole working objective; all work must be done with real files. "
            "When a writer reports DRAFT plus its stage key, recruit template review; your text must start REVIEW and the same stage key. "
            "When the independent reviewer reports VERIFIED plus the stage key, send exactly STAGE_ACCEPTED followed by a single space and that key in text, "
            "with no mentions or recruitment. In other cases follow the stage's actual job. Valid keys are setup, recovery, audit and release."
        )
    if key == "review":
        return (
            "When tasked REVIEW with stage key, read that stage's actual deliverable(s). Call check_delivery. Only check names prefixed by the CURRENT stage key and colon are applicable; "
            "future stage checks are expected to fail until future files are written. If all CURRENT checks pass, append a concise substantive review of those files to reviews.md with write_file, "
            "record the stage key and findings, and reply text exactly VERIFIED followed by a space and the stage key, mentioning Project lead only. "
            "If a current check failed, return a precise correction to the writer with the stage key. Never claim unobserved checks."
        )
    return (
        "Read the stage goal from the lead and the upstream files it specifies, then use real MCP writes for all assigned deliverables. "
        "These files will be handed to an actual operator. Use precise examples and only supplied product facts; verify the contents after writing. "
        "Reply DRAFT followed by a space and the actual stage key (setup, recovery, audit, or release); mention Project lead. "
        "On independent feedback, fix the requested items, then send it back to Independent reviewer."
    )


async def watch(proc, events, signal):
    async for line in proc.stdout:
        try:
            obj = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if isinstance(obj, dict) and obj.get("jobId"):
            events.append(
                {
                    k: obj[k]
                    for k in (
                        "role",
                        "status",
                        "jobId",
                        "nativeSessionId",
                        "nativeElapsedSeconds",
                        "errorCategory",
                        "errorAt",
                    )
                    if k in obj
                }
            )
            signal.set()
    signal.set()


async def run(args, folder):
    path = folder / "guide.sqlite"
    store = Store(path)
    ctl = Supervisor(store)
    api = RunnerAPI(store)
    Delivery(store, api)
    hire = Recruitment(store, api, initialize=False)
    stage = Milestones(store)
    site = TestServer(build_app(path), host="127.0.0.1")
    start = time.monotonic()
    procs = []
    monitors = []
    events = []
    signal = asyncio.Event()
    restarted = False
    try:
        owner = store.create_user("Synthetic guide owner")["actorId"]
        with store.transaction(True):
            leader = store.register_bot(
                owner, {"kind": "bot", "externalId": uid(), "name": LEAD}
            )["id"]
            project = ctl.create_project(owner, "Operator field guide", [leader])[
                "projectId"
            ]
            _, mgr = ctl.grant(project, "Outside manager", "manager", 1)
            _, reader = ctl.grant(project, "Outside reader", "reader", 1)
            _, lead_grant = api.grant(project, leader, 1)
            hire.limit(project, 4)
            host, host_grant = hire.add_host(project, "Guide workers", 2)
            for key, name in ROLES.items():
                hire.add_template(project, key, name, host, "claude")
        await site.start_server()
        origin = str(site.make_url("/")).rstrip("/")
        base = origin + "/selfhost/v1/projects/" + project
        room = (
            await request(
                base,
                mgr,
                "POST",
                "/rooms",
                {
                    "operationId": uid(),
                    "name": "Guide delivery",
                    "memberIds": [leader],
                    "leaderId": leader,
                },
            )
        )["roomId"]
        route = "/rooms/" + room
        manifest, recipe = definition()
        folder_files = folder / "objects"
        folder_files.mkdir(mode=0o700)
        with store.transaction(True):
            config(store.db, project, room, folder_files, manifest)
            stage.configure(project, room, recipe)
        generic = {
            "model": args.model,
            "settings_file": str(args.settings),
            "members": {},
        }
        templates = {}
        for key, name in ROLES.items():
            target = folder / (key + ".json")
            configure(
                target,
                {
                    **generic,
                    "binary": str(args.claude),
                    "harness": "claude",
                    "role": name,
                    "instructions": rules(key),
                    "allowed_roles": [LEAD, *ROLES.values()],
                    "project_files": True,
                },
            )
            templates[key] = str(target)
        runners = [
            (
                "lead",
                "text_runner.py",
                lead_grant,
                {
                    **generic,
                    "binary": str(args.codex),
                    "harness": "codex",
                    "role": LEAD,
                    "actor_id": leader,
                    "base_url": origin,
                    "instructions": rules("lead"),
                    "recruit_keys": list(ROLES),
                },
            ),
            (
                "host",
                "template_host.py",
                host_grant,
                {"base_url": origin, "max_workers": 2, "templates": templates},
            ),
        ]
        for key, script, token, settings in runners:
            tg = folder / key
            tg.mkdir(mode=0o700)
            config_file = tg / "config"
            credentials = tg / "grant"
            configure(config_file, settings)
            credentials.write_text(token)
            credentials.chmod(0o600)
            p = await asyncio.create_subprocess_exec(
                sys.executable,
                str(ROOT / "runner" / script),
                "--config",
                str(config_file),
                "--state",
                str(tg / "state"),
                "--token-file",
                str(credentials),
                stdout=asyncio.subprocess.PIPE,
                env={**os.environ, "PYTHONUNBUFFERED": "1"},
            )
            procs.append(p)
            monitors.append(asyncio.create_task(watch(p, events, signal)))
        await request(
            base, mgr, "POST", route + "/milestones/start", {"operationId": uid()}
        )
        # The manager is finished. The service advances from real queue updates. This observer
        # only reads evidence and restarts the isolated HTTP application once between stages.
        while time.monotonic() - start < 3500:
            status = await request(base, reader, "GET", route + "/milestones")
            if (
                status["state"] == "completed"
                and len(events) == status["chargedStarts"]
            ):
                break
            if status["state"] not in ("active", "completed") or any(
                p.returncode is not None for p in procs
            ):
                msgs = [
                    m["content"][0]["text"][:180]
                    for m in list(reversed(store.page(room, {"all": "true"})))[-4:]
                ]
                raise RuntimeError(
                    "Project stopped: "
                    + str(
                        (
                            status["state"],
                            status["reason"],
                            status["step"],
                            events[-3:],
                            msgs,
                        )
                    )
                )
            if not restarted and len(status["attempts"]) >= 2:
                port = site.port
                await site.close()
                site = TestServer(build_app(path), host="127.0.0.1", port=port)
                await site.start_server()
                assert str(site.make_url("/")).rstrip("/") == origin
                restarted = True
            signal.clear()
            try:
                await asyncio.wait_for(signal.wait(), 25)
            except asyncio.TimeoutError:
                pass
        else:
            raise TimeoutError("Project wall deadline reached")
        assert (
            restarted
            and len(status["attempts"]) == len(STEPS)
            and all(
                x["result"] == "accepted" and x["evidence"] for x in status["attempts"]
            )
        )
        assert (
            status["chargedStarts"] > 12
            and len({r["nativeSessionId"] for r in events}) == 5
        )
        records = store.db.execute(
            "SELECT * FROM milestone_charges WHERE room=? ORDER BY at", (room,)
        ).fetchall()
        assert len(records) == len(events) and all(
            r["ended"] is not None for r in records
        )
        ranks = store.db.execute(
            """SELECT a.step,MAX(w.depth) depth,COUNT(*) jobs FROM milestone_attempts a
          JOIN work_chain c ON c.origin=a.origin JOIN group_work w ON w.id=c.work WHERE a.room=? GROUP BY a.step ORDER BY a.step""",
            (room,),
        ).fetchall()
        assert (
            sum(r["depth"] + 1 for r in ranks) > 12
            and max(r["depth"] for r in ranks) <= 12
        )
        secret = folder / "reader"
        secret.write_text(reader)
        secret.chmod(0o600)
        exporter = await asyncio.create_subprocess_exec(
            sys.executable,
            str(ROOT / "runner" / "export_delivery.py"),
            "--project",
            project,
            "--room",
            room,
            "--url",
            origin,
            "--out",
            str(args.output),
            "--token-file",
            str(secret),
            stdout=asyncio.subprocess.PIPE,
        )
        await exporter.communicate()
        assert exporter.returncode == 0
        receipt = json.loads(
            (args.output / ".delivery" / "receipt.json").read_text(encoding="utf-8")
        )
        assert {x["name"] for x in receipt["files"]} == set(DOCS)
        report = {
            "durationSeconds": round(time.monotonic() - start, 1),
            "nativeCliElapsedSecondsSummed": round(
                sum(e["nativeElapsedSeconds"] for e in events), 2
            ),
            "queueWaitSecondsSummed": round(sum(r["waited"] for r in records), 2),
            "leaseElapsedSecondsSummed": round(
                sum(r["ended"] - r["at"] for r in records), 2
            ),
            "chargedNativeStarts": len(events),
            "fileToolCalls": len(receipt["receipts"]),
            "independentNativeSessions": len({e["nativeSessionId"] for e in events}),
            "outsideManagerWritesAfterStart": 0,
            "sameAddressChatServiceRestarted": restarted,
            "stages": [dict(r) for r in ranks],
            "status": status,
            "files": receipt["files"],
            "nativeTurns": events,
        }
        (args.output / "milestones-acceptance.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        return {
            k: v
            for k, v in report.items()
            if k not in ("nativeTurns", "files", "status")
        }
    finally:
        for p in procs:
            if p.returncode is None:
                p.terminate()
        for p in procs:
            try:
                await asyncio.wait_for(p.wait(), 8)
            except asyncio.TimeoutError:
                p.kill()
                await p.wait()
        await asyncio.gather(*monitors, return_exceptions=True)
        await site.close()
        store.db.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for n in ("dir", "claude", "codex", "settings"):
        p.add_argument(
            "--" + n, type=lambda v: Path(v).resolve(strict=True), required=True
        )
    p.add_argument("--model", required=True)
    p.add_argument("--output", type=lambda v: Path(v).resolve(), required=True)
    args = p.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir=args.dir, prefix="stages-") as tmp:
        folder = Path(tmp)
        for key in (
            "HOME",
            "TMPDIR",
            "XDG_CONFIG_HOME",
            "XDG_CACHE_HOME",
            "XDG_DATA_HOME",
            "XDG_STATE_HOME",
        ):
            target = folder / key.lower()
            target.mkdir(mode=0o700)
            os.environ[key] = str(target)
        print(json.dumps(asyncio.run(run(args, folder)), indent=2))
