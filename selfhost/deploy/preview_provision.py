#!/usr/bin/env python3
"""Provision one real preview project, partner, and project-scoped grants.

Run with the backend Python (aiohttp is imported by the supervisor modules).
The operator account must already exist. Tokens are written to separate 0600
files and never appear in stdout or the JSON state file.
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
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(text)
    os.chmod(path, 0o600)
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--partner-name", default="Implementation engineer")
    parser.add_argument("--project-name", default="Preview project")
    parser.add_argument("--partner-external", default="preview-real-partner")
    parser.add_argument("--manager-token-file", type=Path, required=True)
    parser.add_argument("--runner-token-file", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    store = Store(args.db)
    try:
        owner = store.actor(args.owner)
        if owner["kind"] != "human":
            raise ValueError("Owner must be a human actor")
        partner = store.register_bot(owner["id"], {
            "kind": "bot",
            "name": args.partner_name,
            "externalId": args.partner_external,
        })
        supervisor = Supervisor(store)
        project = supervisor.create_project(owner["id"], args.project_name, [partner["id"]])
        _, manager_token = supervisor.grant(project["projectId"], "Preview manager", "manager", 30)
        runners = RunnerAPI(store)
        _, runner_token = runners.grant(project["projectId"], partner["id"], 30)
        write_private(args.manager_token_file, manager_token + "\n")
        write_private(args.runner_token_file, runner_token + "\n")
        result = {
            "schemaVersion": 1,
            "projectId": project["projectId"],
            "projectName": args.project_name,
            "partnerId": partner["id"],
            "partnerName": args.partner_name,
            "publisherId": None,
        }
        # The publisher is the service author used by supervisor dispatch; read it directly
        # so the browser can label the visible dispatch message.
        row = store.db.execute("SELECT publisher FROM control_projects WHERE id=?",
                               (project["projectId"],)).fetchone()
        result["publisherId"] = row[0]
        args.out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
        os.chmod(args.out, 0o600)
        print(json.dumps(result, ensure_ascii=False))
    finally:
        store.db.close()


if __name__ == "__main__":
    main()
