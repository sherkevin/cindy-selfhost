#!/usr/bin/env python3
"""Add one named real partner to an existing preview project.

This reuses the existing store/supervisor/runner modules. It issues a new
project-scoped runner grant and writes the partner's credential-free config and
0600 token file. It does not start the runner and does not read model
credentials; the launcher starts all runners on the next restart with the
approved gateway inherited from the parent environment.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import uuid

ROOT = Path(__file__).resolve().parents[2]
CHAT = ROOT / "selfhost" / "chat"
sys.path.insert(0, str(CHAT))

from runner_api import RunnerAPI  # noqa: E402
from store import Store  # noqa: E402
from supervisor import Supervisor  # noqa: E402

INSTRUCTIONS = (
    "Follow CURRENT_TASK exactly. Return exactly one JSON object with two fields: "
    "text (the requested answer text) and mentions (an empty array). "
    "Do not add any other field, Markdown fence, or extra text."
)


def write_json(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def write_private(path, text):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(text)
    os.chmod(path, 0o600)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--name", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    home = args.data_dir.resolve()
    name = args.name.strip()
    if not name or len(name) > 100:
        raise SystemExit("Partner name must be nonempty and at most 100 characters")
    config = json.loads((home / "config.json").read_text(encoding="utf-8"))
    account = json.loads((home / "account.json").read_text(encoding="utf-8"))
    real = config.get("real")
    if not real or not real.get("enabled"):
        raise SystemExit("Not a real-mode preview")
    for partner in real.get("partners", []):
        if partner.get("partnerName") == name:
            # A retried request after a lost response must not duplicate a partner.
            print(json.dumps({
                "schemaVersion": 1,
                "partnerId": partner.get("partnerId"),
                "partnerName": name,
                "index": partner.get("index"),
                "restartRequired": True,
                "existing": True,
            }, ensure_ascii=False))
            return
    if len(real.get("partners", [])) >= 6:
        raise SystemExit("At most six real partners")
    store = Store(Path(config["database"]))
    try:
        supervisor = Supervisor(store)
        project = supervisor.project(real["projectId"])
        owner = account.get("actorId")
        if owner != project["owner"]:
            raise SystemExit("Preview account does not own this project")
        bot = store.register_bot(owner, {
            "kind": "bot",
            "name": name,
            "externalId": "preview-real-partner-ui-" + uuid.uuid4().hex,
        })
        store.db.execute("INSERT OR IGNORE INTO control_bots VALUES(?,?)",
                         (project["id"], bot["id"]))
        _, token = RunnerAPI(store).grant(project["id"], bot["id"], 30)
        index = max((int(partner.get("index", 0)) for partner in real["partners"]), default=0) + 1
        partner_root = home / "runner" / "partners"
        partner_dir = partner_root / f"partner-{index}"
        state_dir = partner_dir / "state"
        partner_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        token_file = partner_root / f"partner-{index}.token"
        write_private(token_file, token + "\n")
        runner_config = {
            "base_url": config["baseUrl"],
            "actor_id": bot["id"],
            "role": name,
            "harness": "claude",
            "binary": real["claude"],
            "model": real["model"],
            "model_env": "inherit",
            "settings_file": real["settingsFile"],
            "instructions": INSTRUCTIONS,
            "members": {},
            "project_files": False,
        }
        runner_config_path = partner_dir / "runner.json"
        write_json(runner_config_path, runner_config)
        partner = {
            "index": index,
            "partnerId": bot["id"],
            "partnerName": name,
            "runnerConfig": str(runner_config_path),
            "tokenFile": str(token_file),
            "stateDir": str(state_dir),
            "log": str(home / "logs" / f"runner-{index}.log"),
            "receipt": str(home / "logs" / f"runner-{index}-receipt.jsonl"),
        }
        real["partners"].append(partner)
        config["real"] = real
        write_json(home / "config.json", config)
        ui_state_path = home / "runner" / "ui-real.json"
        ui_state = json.loads(ui_state_path.read_text(encoding="utf-8"))
        ui_state["partners"].append({"id": bot["id"], "name": name})
        write_json(ui_state_path, ui_state)
        print(json.dumps({
            "schemaVersion": 1,
            "partnerId": bot["id"],
            "partnerName": name,
            "index": index,
            "restartRequired": True,
        }, ensure_ascii=False))
    finally:
        store.db.close()


if __name__ == "__main__":
    main()
