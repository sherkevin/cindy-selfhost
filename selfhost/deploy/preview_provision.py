#!/usr/bin/env python3
"""Provision one real preview project and multiple partners.

Run with the backend Python (aiohttp is imported by the supervisor modules).
The operator account must already exist. Each partner gets an independent
project-scoped runner grant. Tokens are written to separate 0600 files and
never appear in stdout or the JSON state file.
"""
import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
CHAT = ROOT / "selfhost" / "chat"
sys.path.insert(0, str(CHAT))

from runner_api import RunnerAPI  # noqa: E402
from store import Store  # noqa: E402
from supervisor import Supervisor  # noqa: E402


def write_private(path, text):
    path = Path(path)
    if not path.is_absolute():
        raise ValueError("Token paths must be absolute")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(text)
    os.chmod(path, 0o600)
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--partner", action="append", required=True,
                        help="Named real partner; repeat for multiple partners")
    parser.add_argument("--project-name", default="Preview project")
    parser.add_argument("--tokens-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    names = [name.strip() for name in args.partner]
    if not names or any(not name or len(name) > 100 for name in names):
        raise ValueError("Partner names must be nonempty and at most 100 characters")
    if len(names) > 6:
        raise ValueError("At most six partners")
    if len(set(names)) != len(names):
        raise ValueError("Partner names must be distinct")
    store = Store(args.db)
    try:
        owner = store.actor(args.owner)
        if owner["kind"] != "human":
            raise ValueError("Owner must be a human actor")
        partners = []
        for index, name in enumerate(names, 1):
            partner = store.register_bot(owner["id"], {
                "kind": "bot",
                "name": name,
                "externalId": f"preview-real-partner-{index}",
            })
            partners.append({"partnerId": partner["id"], "partnerName": name})
        supervisor = Supervisor(store)
        project = supervisor.create_project(
            owner["id"], args.project_name,
            [partner["partnerId"] for partner in partners],
        )
        _, manager_token = supervisor.grant(project["projectId"], "Preview manager", "manager", 30)
        runners = RunnerAPI(store)
        args.tokens_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(args.tokens_dir, 0o700)
        for index, partner in enumerate(partners, 1):
            _, runner_token = runners.grant(project["projectId"], partner["partnerId"], 30)
            token_path = args.tokens_dir / f"partner-{index}.token"
            write_private(token_path, runner_token + "\n")
            partner["runnerTokenFile"] = str(token_path)
        write_private(args.tokens_dir / "manager.token", manager_token + "\n")
        row = store.db.execute("SELECT publisher FROM control_projects WHERE id=?",
                               (project["projectId"],)).fetchone()
        result = {
            "schemaVersion": 1,
            "projectId": project["projectId"],
            "projectName": args.project_name,
            "publisherId": row[0],
            "partners": partners,
        }
        args.out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
        os.chmod(args.out, 0o600)
        print(json.dumps(result, ensure_ascii=False))
    finally:
        store.db.close()


if __name__ == "__main__":
    main()
