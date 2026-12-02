"""Focused real acceptance for the P04/P05 partner execution loop.

One loopback chat service, one database, two isolated projects and real native
Claude Code partners. A deterministic loopback leader requests the approved
role; the real partner then writes files through the four project file MCP
tools. The test proves the coherent workflow an operator needs:

* create a partner/role and an isolated project room;
* dispatch a substantive small engineering task that writes real files;
* report and verify the result through the fixed delivery checks;
* continue a second task in the same native session;
* keep two project/role sessions and their file trees separate.

The model is the operator-approved local gateway
``tencent-cloud/deepseek-v4.1-flash-1017[1m]`` reached through the existing
runner adapters. No credential is printed. The receipt contains only roles,
identifiers, hashes, check outcomes and timings.
"""

import argparse
import asyncio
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
from store import Store  # noqa: E402

ROOM_TWO_MANIFEST = {
    "files": ["room2.md"],
    "roles": {
        "engineering": {"read": ["room2.md"], "write": ["room2.md"], "check": True}
    },
    "checks": [
        {"name": "Second room marker", "file": "room2.md", "contains": "ROOM_TWO_OK"}
    ],
}

ROOM_TWO_TASK = (
    "This is the second isolated preview room for the same partner. "
    "Create room2.md containing the exact token ROOM_TWO_OK. "
    "Use write_file with previousSha256 null. Then call check_delivery and fix every "
    "failing item until it passes. Reply ROOM_TWO_OK and use an empty mentions array."
)

SECOND_TASK = (
    "Continue the same preview board session. "
    "Read the current notes.md and status.json with read_file, then update them with "
    "write_file using the exact hashes you just read. "
    "1) Append a section titled Second task to notes.md that contains the exact token "
    "SECOND_TASK_DONE. "
    "2) Add the exact token SECOND_TASK_DONE to status.json while keeping PREVIEW_READY. "
    "Do not change index.html or theme.css. Call check_delivery and fix every failing "
    "item until it passes. Reply SECOND_TASK_DONE and use an empty mentions array."
)

RELEASE_MANIFEST = {
    "files": ["changelog.md", "release.json"],
    "roles": {
        "release": {
            "read": ["changelog.md", "release.json"],
            "write": ["changelog.md", "release.json"],
            "check": True,
        }
    },
    "checks": [
        {"name": "Release note", "file": "changelog.md", "contains": "Release 1.0"},
        {"name": "Release marker", "file": "release.json", "contains": "RELEASE_READY"},
    ],
}

RELEASE_TASK = (
    "Build the release note in this isolated project. "
    "Create changelog.md containing the exact text Release 1.0 and release.json "
    "containing the exact token RELEASE_READY. Use write_file with previousSha256 null "
    "for each file. Then call check_delivery and fix every failing item until it passes. "
    "Reply RELEASE_READY and use an empty mentions array."
)

ENGINEER = "Implementation engineer"
RELEASE = "Release engineer"


def turns(events, room, role):
    return [
        event
        for event in events
        if event.get("roomId") == room and event.get("role") == role
    ]


async def verify(args, folder):
    folder = preview._private(folder)
    db_path = folder / "preview.sqlite"
    store = Store(db_path)
    processes, observers, events = [], [], []
    started = time.monotonic()
    settings = preview.operator_settings(folder, args.model, args.settings)
    claude = Path(args.claude).resolve(strict=True)
    codex = Path(args.codex).resolve(strict=True)
    fixture_url, fixture, fixture_thread = preview.start_fixture()
    try:
        project_a = preview.provision(
            store,
            owner_name="Preview owner A",
            project_name="Preview engineering",
            leader_role="Preview lead",
            template_key="engineering",
            template_role=ENGINEER,
            harness="claude",
            binary=claude,
            leader_binary=codex,
            model=args.model,
            settings_file=settings,
        )
        project_b = preview.provision(
            store,
            owner_name="Preview owner B",
            project_name="Preview release",
            leader_role="Release lead",
            template_key="release",
            template_role=RELEASE,
            harness="claude",
            binary=claude,
            leader_binary=codex,
            model=args.model,
            settings_file=settings,
        )
        async with preview.start_service(db_path) as origin:
            base_a = preview.project_base(origin, project_a["project"])
            base_b = preview.project_base(origin, project_b["project"])
            room_a1 = (
                await preview.create_room(
                    base_a,
                    project_a["manager"],
                    project_a["project"],
                    "Preview board",
                    project_a["leader"],
                )
            )["roomId"]
            room_a2 = (
                await preview.create_room(
                    base_a,
                    project_a["manager"],
                    project_a["project"],
                    "Preview isolation",
                    project_a["leader"],
                )
            )["roomId"]
            room_b1 = (
                await preview.create_room(
                    base_b,
                    project_b["manager"],
                    project_b["project"],
                    "Release notes",
                    project_b["leader"],
                )
            )["roomId"]
            preview.configure_room_delivery(
                store,
                project_a["project"],
                room_a1,
                folder / "delivery-a1",
                preview.PREVIEW_MANIFEST,
            )
            preview.configure_room_delivery(
                store,
                project_a["project"],
                room_a2,
                folder / "delivery-a2",
                ROOM_TWO_MANIFEST,
            )
            preview.configure_room_delivery(
                store,
                project_b["project"],
                room_b1,
                folder / "delivery-b1",
                RELEASE_MANIFEST,
            )
            for tag, provisioned in (("a", project_a), ("b", project_b)):
                leader_config, leader_token, leader_state = preview.write_leader(
                    folder / ("leader-" + tag),
                    origin=origin,
                    config=provisioned["leaderConfig"],
                    token=provisioned["leaderGrant"],
                    fixture_url=fixture_url,
                )
                host_config, host_token, host_state = preview.write_host(
                    folder / ("host-" + tag),
                    origin=origin,
                    template_key=provisioned["templateKey"],
                    template=provisioned["template"],
                    host_token=provisioned["hostToken"],
                    max_workers=2,
                )
                leader = await preview.spawn_process(
                    SELFHOST / "runner" / "text_runner.py",
                    leader_config,
                    leader_token,
                    leader_state,
                )
                host = await preview.spawn_process(
                    SELFHOST / "runner" / "template_host.py",
                    host_config,
                    host_token,
                    host_state,
                )
                processes.extend([leader, host])
                observers.append(asyncio.create_task(preview.collect_events(leader, events)))
                observers.append(asyncio.create_task(preview.collect_events(host, events)))

            first_a1 = await preview.dispatch(
                base_a,
                project_a["manager"],
                room_a1,
                project_a["leader"],
                "RECRUIT engineering: " + preview.PREVIEW_TASK,
            )
            await preview.dispatch(
                base_a,
                project_a["manager"],
                room_a2,
                project_a["leader"],
                "RECRUIT engineering: " + ROOM_TWO_TASK,
            )
            first_b1 = await preview.dispatch(
                base_b,
                project_b["manager"],
                room_b1,
                project_b["leader"],
                "RECRUIT release: " + RELEASE_TASK,
            )

            # Each initial room produces two jobs: the leader handoff and the
            # real partner turn.
            jobs_a1, messages_a1 = await preview.wait_jobs(
                store, room_a1, 2, processes, args.timeout
            )
            jobs_a2, messages_a2 = await preview.wait_jobs(
                store, room_a2, 2, processes, args.timeout
            )
            jobs_b1, messages_b1 = await preview.wait_jobs(
                store, room_b1, 2, processes, args.timeout
            )

            data_a1 = await preview.snapshot(base_a, project_a["manager"], room_a1)
            data_a2 = await preview.snapshot(base_a, project_a["manager"], room_a2)
            data_b1 = await preview.snapshot(base_b, project_b["manager"], room_b1)
            files_a1, check_a1 = preview.verify_snapshot(data_a1, preview.PREVIEW_MANIFEST)
            files_a2, check_a2 = preview.verify_snapshot(data_a2, ROOM_TWO_MANIFEST)
            files_b1, check_b1 = preview.verify_snapshot(data_b1, RELEASE_MANIFEST)

            # Real bytes from the version store, not just the API view.
            for root, files in (
                (folder / "delivery-a1", files_a1),
                (folder / "delivery-a2", files_a2),
                (folder / "delivery-b1", files_b1),
            ):
                for name, item in files.items():
                    disk = root / (item["sha256"] + "-" + name)
                    if disk.read_text(encoding="utf-8") != item["text"]:
                        raise AssertionError("Version bytes differ for " + name)
            json.loads(files_a1["status.json"]["text"])
            if "PREVIEW_READY" not in files_a1["status.json"]["text"]:
                raise AssertionError("First task did not write the preview marker")
            first_revisions = {item["name"]: item["revision"] for item in data_a1["files"]}

            # Second task in the same room must resume the same native session.
            second = await preview.dispatch(
                base_a,
                project_a["manager"],
                room_a1,
                preview.role_bot(store, project_a["project"], "engineering"),
                SECOND_TASK,
            )
            jobs_a1b, messages_a1b = await preview.wait_jobs(
                store, room_a1, 3, processes, args.timeout
            )
            data_a1b = await preview.snapshot(base_a, project_a["manager"], room_a1)
            files_a1b, check_a1b = preview.verify_snapshot(
                data_a1b, preview.PREVIEW_MANIFEST
            )
            json.loads(files_a1b["status.json"]["text"])
            for marker in ("PREVIEW_READY", "SECOND_TASK_DONE"):
                if marker not in files_a1b["status.json"]["text"]:
                    raise AssertionError("Second task lost marker " + marker)
            if "SECOND_TASK_DONE" not in files_a1b["notes.md"]["text"]:
                raise AssertionError("Second task did not append the handoff note")
            if files_a1b["notes.md"]["revision"] < 2:
                raise AssertionError("Second task did not create a new notes revision")
            if files_a1b["status.json"]["revision"] < 2:
                raise AssertionError("Second task did not create a new status revision")
            if files_a1b["index.html"]["sha256"] != files_a1["index.html"]["sha256"]:
                raise AssertionError("Second task changed an untouched file")

            audit = await preview.review(
                base_a,
                project_a["manager"],
                room_a1,
                second["taskId"],
                "Accepted two consecutive preview tasks in one native session.",
                messages_a1b[-1]["id"] if messages_a1b else None,
            )

            engineer_a1 = turns(events, room_a1, ENGINEER)
            engineer_a2 = turns(events, room_a2, ENGINEER)
            release_b1 = turns(events, room_b1, RELEASE)
            leader_a1 = turns(events, room_a1, "Preview lead")
            leader_a2 = turns(events, room_a2, "Preview lead")
            leader_b1 = turns(events, room_b1, "Release lead")
            if len(engineer_a1) != 2 or len({t["nativeSessionId"] for t in engineer_a1}) != 1:
                raise AssertionError("Same-room tasks did not reuse one native session")
            if len(engineer_a2) != 1 or len(release_b1) != 1:
                raise AssertionError("Unexpected number of isolated-role turns")
            if len(leader_a1) != 1 or len(leader_a2) != 1 or len(leader_b1) != 1:
                raise AssertionError("Unexpected number of leader turns")
            engineer_sessions = {
                engineer_a1[0]["nativeSessionId"],
                engineer_a2[0]["nativeSessionId"],
                release_b1[0]["nativeSessionId"],
            }
            leader_sessions = {
                leader_a1[0]["nativeSessionId"],
                leader_a2[0]["nativeSessionId"],
                leader_b1[0]["nativeSessionId"],
            }
            if len(engineer_sessions) != 3 or len(leader_sessions) != 3:
                raise AssertionError("Project or room sessions were not separate")
            reported = engineer_a1 + engineer_a2 + release_b1 + leader_a1 + leader_a2 + leader_b1
            job_ids = [turn["jobId"] for turn in reported]
            if len(job_ids) != len(set(job_ids)):
                raise AssertionError("A job was reported twice")

            # File trees must stay in their own project/room.
            if set(files_a1) != set(preview.PREVIEW_MANIFEST["files"]):
                raise AssertionError("Project A room 1 file set leaked")
            if set(files_a2) != {"room2.md"}:
                raise AssertionError("Project A room 2 file set leaked")
            if set(files_b1) != set(RELEASE_MANIFEST["files"]):
                raise AssertionError("Project B file set leaked")
            a1_names = {item["name"] for item in data_a1["files"]}
            a2_names = {item["name"] for item in data_a2["files"]}
            b1_names = {item["name"] for item in data_b1["files"]}
            for left, right in (
                (a1_names, a2_names),
                (a1_names, b1_names),
                (a2_names, b1_names),
            ):
                if left & right:
                    raise AssertionError("File names crossed project/room boundaries")

            return {
                "result": "PASS",
                "model": args.model,
                "nativeHarness": "Claude Code native CLI",
                "projects": [
                    {
                        "projectId": project_a["project"],
                        "rooms": [
                            {"roomId": room_a1, "tasks": 3, "files": sorted(a1_names)},
                            {"roomId": room_a2, "tasks": 2, "files": sorted(a2_names)},
                        ],
                    },
                    {
                        "projectId": project_b["project"],
                        "rooms": [
                            {"roomId": room_b1, "tasks": 2, "files": sorted(b1_names)}
                        ],
                    },
                ],
                "jobsCompleted": len(jobs_a1b) + len(jobs_a2) + len(jobs_b1),
                "messages": len(messages_a1b) + len(messages_a2) + len(messages_b1),
                "sameRoomSessionReused": True,
                "engineerSessions": sorted(engineer_sessions),
                "leaderSessions": sorted(leader_sessions),
                "finalCheckPassed": check_a1b["passed"],
                "firstCheckPassed": check_a1["passed"],
                "roomTwoCheckPassed": check_a2["passed"],
                "releaseCheckPassed": check_b1["passed"],
                "finalReview": audit["decision"],
                "files": [
                    {
                        "roomId": room_a1,
                        "name": item["name"],
                        "revision": item["revision"],
                        "sha256": item["sha256"],
                    }
                    for item in files_a1b.values()
                ],
                "revisionTrail": {
                    name: [first_revisions[name], files_a1b[name]["revision"]]
                    for name in ("notes.md", "status.json")
                },
                "workerTurns": events,
                "firstTaskId": first_a1["taskId"],
                "secondTaskId": second["taskId"],
                "firstReleaseTaskId": first_b1["taskId"],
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
    parser.add_argument(
        "--dir", type=Path, required=True, help="Existing private parent directory"
    )
    parser.add_argument("--claude", type=Path, required=True, help="Native Claude Code ELF")
    parser.add_argument("--codex", type=Path, required=True, help="Native Codex ELF for the deterministic leaders")
    parser.add_argument("--model", default=preview.DEFAULT_MODEL)
    parser.add_argument(
        "--settings",
        type=Path,
        help="Operator settings file; defaults to the model environment",
    )
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument(
        "--output", type=Path, required=True, help="Directory for acceptance.json"
    )
    args = parser.parse_args()
    os.umask(0o077)
    parent = preview._private(args.dir)
    args.output.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent, prefix="preview-agent-") as temporary:
        folder = preview._private(temporary)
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
    (args.output / "acceptance.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(receipt, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
