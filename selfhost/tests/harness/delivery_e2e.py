"""Real, opt-in five-role project. The fixture deliberately requests a two-shift first draft."""

import argparse
import asyncio
from hashlib import sha256
from html.parser import HTMLParser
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
    observe,
    post,
    uid,
)
from team_e2e import configure, request
from delivery import Delivery, config


ROLES = {
    "product": (
        "Product manager",
        "Work out a concise specification for an offline shift handoff board. Write brief.md with the exact phrases Morning, Evening and On-call, describe what a colleague needs at each handoff, and require a responsive board. Reply SPEC_READY and mention Delivery lead.",
    ),
    "engineering": (
        "Implementation engineer",
        'Use read_file on brief.md and read_file on index.html. Create a useful complete static HTML document, UTF-8, viewport, link to theme.css, with a heading and three labeled data fields per shift (owner, time window, next action). Use plain semantic HTML only. No style tags, inline styles, SVG, images, icons, JavaScript, external links, external resources or forms. Link only theme.css. The intentionally limited first draft only must contain exactly two shift sections with literal numeric-free attribute markers data-shift="morning" and data-shift="evening". Do not add oncall to the first draft. Use the actual write_file for index.html. Reply DRAFT_READY and mention Delivery lead. If the CURRENT_TASK from the independent reviewer requests rework, instead read the actual index.html and fix all reported HTML issues and add the missing On-call section with literal data-shift="oncall" without losing existing sections, save with the previous hash, reply FIX_READY and mention only Independent reviewer.',
    ),
    "design": (
        "UI designer",
        "Read index.html and brief.md, then use write_file to build theme.css for this exact markup. Make a legible, polished responsive board: meaningful typography, attractive spacing and distinct shifts, readable at narrow width. Use a @media rule; use only local CSS and web-safe fonts; no url(), imports, scripts, remote resources or code fences in the saved stylesheet. Reply DESIGN_READY and mention Delivery lead.",
    ),
    "review": (
        "Independent reviewer",
        "Read brief.md, index.html and theme.css yourself. Always run check_delivery on the actual files. Write review.md from the observed checks, including the missing shift if any. If any check failed, reply REWORK_REQUIRED, state the missing requirement, and mention only Implementation engineer. When all checks pass reread review.md, write a final independent verdict retaining the previous finding and add the exact word APPROVED. Reply APPROVED and mention only Delivery lead.",
    ),
}
FILES = ["brief.md", "index.html", "theme.css", "review.md"]
MANIFEST = {
    "files": FILES,
    "roles": {
        k: {"read": FILES, "write": [name], "check": k == "review"}
        for k, name in zip(ROLES, FILES)
    },
    "checks": [
        {
            "name": "Product specifies all shifts",
            "file": "brief.md",
            "contains": "On-call",
        },
        {
            "name": "Morning handoff",
            "file": "index.html",
            "contains": 'data-shift="morning"',
        },
        {
            "name": "Evening handoff",
            "file": "index.html",
            "contains": 'data-shift="evening"',
        },
        {
            "name": "On-call handoff",
            "file": "index.html",
            "contains": 'data-shift="oncall"',
        },
        {"name": "Local stylesheet", "file": "index.html", "contains": "theme.css"},
        {"name": "Narrow-screen styles", "file": "theme.css", "contains": "@media"},
        {
            "name": "Simple passive HTML without active or external content",
            "file": "index.html",
            "format": "plain-html",
        },
        {"name": "Local-only CSS", "file": "theme.css", "format": "local-css"},
    ],
}
RULES = (
    "You coordinate this example using actual teammates. On the initial project request recruit template product for a specification. "
    "On SPEC_READY recruit engineering to implement its first draft. On DRAFT_READY recruit design for the stylesheet. "
    "On DESIGN_READY recruit review for independent testing, with instructions to return any failing item to the engineer. "
    "On APPROVED report PROJECT_DELIVERED to the outside manager, with no mentions or recruitment. "
    "If forwarding tasks, state the purpose. Use the special recruitment JSON format. Do not do the work for your colleagues."
)


class Dependencies(HTMLParser):
    def handle_starttag(self, tag, attrs):
        assert tag not in (
            "script",
            "iframe",
            "object",
            "embed",
            "form",
            "base",
            "svg",
            "math",
            "meta-script",
            "style",
        )
        for k, v in attrs:
            assert not k.startswith("on") and k not in (
                "src",
                "srcdoc",
                "srcset",
                "http-equiv",
                "style",
            )
            if k == "href":
                assert v == "theme.css" or v.startswith("#")
            if k == "data-shift":
                self.shifts.append(v)


async def verify(args, folder):
    path = folder / "delivery.sqlite"
    store = Store(path)
    ctl = Supervisor(store)
    runner = RunnerAPI(store)
    service = Delivery(store, runner)
    recruit = Recruitment(store, runner, initialize=False)
    site = TestServer(build_app(path), host="127.0.0.1")
    proc_list = []
    observers = []
    events = []
    start = time.monotonic()
    try:
        owner = store.create_user("Synthetic test owner")["actorId"]
        with store.transaction(True):
            leader = store.register_bot(
                owner, {"kind": "bot", "externalId": uid(), "name": "Delivery lead"}
            )["id"]
            project = ctl.create_project(owner, "Offline handoff acceptance", [leader])[
                "projectId"
            ]
            _, mgr = ctl.grant(project, "Outside manager", "manager", 1)
            _, auditor = ctl.grant(project, "Independent outside reader", "reader", 1)
            _, leader_token = runner.grant(project, leader, 1)
            recruit.limit(project, 4)
            host, token = recruit.add_host(project, "Project worker host", 2)
            for key, (name, _) in ROLES.items():
                recruit.add_template(project, key, name, host, "claude")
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
                    "name": "Offline handoff delivery",
                    "memberIds": [leader],
                    "leaderId": leader,
                },
            )
        )["roomId"]
        route = "/rooms/" + room
        disk = folder / "versions"
        disk.mkdir(mode=0o700)
        with store.transaction(True):
            config(store.db, project, room, disk, MANIFEST)
        names = ["Delivery lead"] + [v[0] for v in ROLES.values()]
        options = {
            "model": args.model,
            "settings_file": str(args.settings),
            "members": {},
        }
        templates = {}
        for key, (name, rules) in ROLES.items():
            target = folder / (key + ".json")
            configure(
                target,
                {
                    **options,
                    "binary": str(args.claude),
                    "role": name,
                    "harness": "claude",
                    "allowed_roles": names,
                    "instructions": rules,
                    "project_files": True,
                },
            )
            templates[key] = str(target)
        configs = [
            (
                "lead",
                "text_runner.py",
                leader_token,
                {
                    **options,
                    "base_url": origin,
                    "harness": "codex",
                    "actor_id": leader,
                    "binary": str(args.codex),
                    "role": "Delivery lead",
                    "instructions": RULES,
                    "recruit_keys": list(ROLES),
                },
            ),
            (
                "host",
                "template_host.py",
                token,
                {"base_url": origin, "max_workers": 2, "templates": templates},
            ),
        ]
        for key, script, secret, obj in configs:
            target = folder / key
            target.mkdir(mode=0o700)
            cf = target / "settings.json"
            tf = target / "grant"
            configure(cf, obj)
            tf.write_text(secret)
            tf.chmod(0o600)
            p = await asyncio.create_subprocess_exec(
                sys.executable,
                str(ROOT / "runner" / script),
                "--config",
                str(cf),
                "--token-file",
                str(tf),
                "--state",
                str(target / "state"),
                stdout=asyncio.subprocess.PIPE,
                env={**os.environ, "PYTHONUNBUFFERED": "1"},
            )
            proc_list.append(p)
            observers.append(asyncio.create_task(observe(p, events)))
        initial = await post(
            base,
            mgr,
            route + "/tasks",
            {
                "operationId": uid(),
                "targetId": leader,
                "text": "Deliver an offline shift handoff board for the support team. Start by recruiting a product manager; use your approved engineers, designer and independent reviewer. Return an independently checked deliverable.",
            },
        )
        deadline = start + 600
        last = False
        while time.monotonic() < deadline:
            with store.transaction():
                jobs = store.work.list_room(room)
                messages = list(reversed(store.page(room, {"all": "true"})))
            if any(j["status"] in ("failed", "cancelled") for j in jobs) or any(
                p.returncode is not None for p in proc_list
            ):
                raise RuntimeError(
                    "Role failed. Events "
                    + str(events)
                    + "; latest replies "
                    + str([m["content"][0]["text"][:105] for m in messages[-3:]])
                )
            if any(
                m["authorId"] == leader
                and "PROJECT_DELIVERED" in m["content"][0]["text"]
                for m in messages
            ):
                last = all(j["status"] == "completed" for j in jobs)
            if last and len(events) >= len(jobs):
                break
            if (
                jobs
                and all(j["status"] == "completed" for j in jobs)
                and time.monotonic() - start > 55
                and not last
            ):
                raise RuntimeError(
                    "No pending handoff. Latest replies "
                    + str([m["content"][0]["text"][:120] for m in messages[-3:]])
                )
            await asyncio.sleep(0.35)
        else:
            raise TimeoutError("Project did not finish")
        data = await request(base, auditor, "GET", route + "/delivery")
        assert data["nextAfter"] is None
        files = {f["name"]: f for f in data["files"]}
        assert set(files) == set(FILES)
        assert all(
            sha256(f["text"].encode()).hexdigest() == f["sha256"]
            for f in files.values()
        )
        receipts = data["receipts"]
        checks = [r["result"] for r in receipts if r["action"] == "check_delivery"]
        assert checks and checks[0]["passed"] is False and checks[-1]["passed"] is True
        assert "On-call handoff" in {
            c["check"] for c in checks[0]["checks"] if not c["pass"]
        }
        assert all(c["pass"] for c in checks[-1]["checks"])
        assert all(
            r["role"] == "review" for r in receipts if r["action"] == "check_delivery"
        )
        edits = [
            (r["role"], r["name"], r["sha"])
            for r in receipts
            if r["action"] == "write_file"
        ]
        assert all(
            (k, n) in {(r, f) for r, f, _ in edits} for k, n in zip(ROLES, FILES)
        )
        assert (
            files["index.html"]["revision"] >= 2 and files["review.md"]["revision"] >= 2
        )
        assert "APPROVED" in files["review.md"]["text"]
        assert any(
            m["content"][0]["text"].startswith("REWORK_REQUIRED")
            or "REWORK_REQUIRED" in m["content"][0]["text"]
            for m in messages
        )
        check_html = Dependencies()
        check_html.shifts = []
        check_html.feed(files["index.html"]["text"])
        assert sorted(check_html.shifts) == ["evening", "morning", "oncall"]
        stylesheet = files["theme.css"]["text"].lower()
        assert all(
            t not in stylesheet
            for t in ("url(", "@import", "javascript:", "expression(", "\\")
        )
        grant_file = folder / "outside-reader"
        grant_file.write_text(auditor)
        grant_file.chmod(0o600)
        exporter = await asyncio.create_subprocess_exec(
            sys.executable,
            str(ROOT / "runner" / "export_delivery.py"),
            "--url",
            origin,
            "--project",
            project,
            "--room",
            room,
            "--token-file",
            str(grant_file),
            "--out",
            str(args.output),
            stdout=asyncio.subprocess.PIPE,
        )
        await exporter.communicate()
        assert exporter.returncode == 0
        receipt_file = json.loads(
            (args.output / ".delivery" / "receipt.json").read_text(encoding="utf-8")
        )
        assert (
            receipt_file["receipts"] == receipts
            and receipt_file["snapshotSeq"] == receipts[-1]["seq"]
        )
        assert all(
            (disk / (f["sha256"] + "-" + f["name"])).read_bytes()
            == (args.output / f["name"]).read_bytes()
            for f in files.values()
        )
        audit = {
            "project": "Offline shift handoff board",
            "durationSeconds": round(time.monotonic() - start, 1),
            "nativeHarness": "One Codex lead and four independent Claude Code role sessions",
            "genuineModelTurns": len(events),
            "queuedJobs": len(jobs),
            "fileToolsCalled": len(receipts),
            "firstCheck": checks[0],
            "finalCheck": checks[-1],
            "nativeSessions": len({e["nativeSessionId"] for e in events}),
            "outsideReaderRetrievedActualFiles": True,
            "files": [
                {k: f[k] for k in ("name", "revision", "sha256")}
                for f in files.values()
            ],
            "actions": [
                {k: r[k] for k in ("seq", "role", "action", "name", "sha")}
                for r in receipts
            ],
            "transcript": [m["content"][0]["text"][:280] for m in messages],
            "phoneAndDesktopUI": False,
        }
        (args.output / "acceptance.json").write_text(
            json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return {
            k: v
            for k, v in audit.items()
            if k not in ("actions", "transcript", "firstCheck", "finalCheck")
        }
    finally:
        for p in proc_list:
            if p.returncode is None:
                p.terminate()
        for p in proc_list:
            try:
                await asyncio.wait_for(p.wait(), 8)
            except asyncio.TimeoutError:
                p.kill()
                await p.wait()
        await asyncio.gather(*observers, return_exceptions=True)
        await site.close()
        store.db.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("dir", "claude", "codex", "settings"):
        p.add_argument(
            "--" + name, required=True, type=lambda v: Path(v).resolve(strict=True)
        )
    p.add_argument("--model", required=True)
    p.add_argument("--output", required=True, type=lambda v: Path(v).resolve())
    args = p.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir=args.dir, prefix="delivery-") as tmp:
        folder = Path(tmp)
        for key in (
            "HOME",
            "TMPDIR",
            "XDG_CONFIG_HOME",
            "XDG_CACHE_HOME",
            "XDG_DATA_HOME",
            "XDG_STATE_HOME",
        ):
            d = folder / key.lower()
            d.mkdir(mode=0o700)
            os.environ[key] = str(d)
        print(json.dumps(asyncio.run(verify(args, folder)), indent=2))
