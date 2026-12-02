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
import shutil
import sqlite3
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
PARTNER_EXTERNAL_PREFIX = "preview-real-partner-ui-"
# Schema audit from PRAGMA table_info: actor/bot owner columns that can make an
# aborted bot usable or attach it to unrelated work.
ACTOR_REFERENCES = (
    ("account_devices", "actor"), ("account_preferences", "actor"),
    ("actor_profiles", "actor"), ("chat_media", "actor"),
    ("companion_imports", "source"), ("companion_rooms", "bot"),
    ("control_bots", "bot"), ("control_reviewers", "actor"),
    ("control_reviews", "reviewer"), ("control_tasks", "target"),
    ("credentials", "actor"), ("delivery_ops", "bot"),
    ("device_presence", "actor"), ("group_plan_steps", "bot"),
    ("group_work", "bot"), ("group_work", "requested_by"),
    ("group_work", "mask_owner"), ("login_emails", "actor"),
    ("login_sessions", "actor"), ("member_access", "actor"),
    ("member_cards", "actor"), ("members", "actor"),
    ("message_reactions", "actor"), ("preference_receipts", "actor"),
    ("reads", "actor"), ("receipts", "actor"),
    ("recruit_slots", "bot"), ("recruit_templates", "bot"),
    ("room_assistants", "actor"), ("room_bans", "actor"),
    ("runner_grants", "bot"), ("thread_follows", "actor"),
    ("work_claims", "bot"), ("work_claims", "target"),
)


def actor_referenced(store, bot_id):
    for table, column in ACTOR_REFERENCES:
        try:
            found = store.db.execute(
                f"SELECT 1 FROM {table} WHERE {column}=? LIMIT 1", (bot_id,)).fetchone()
        except sqlite3.OperationalError:
            continue
        if found:
            return True
    return False


def other_actor_use(store, project, bot_id, our_grant_id, link_created):
    """Whether the actor has use outside this attempt's grant/link."""
    if our_grant_id is not None:
        found = store.db.execute(
            "SELECT 1 FROM runner_grants WHERE bot=? AND id<>? LIMIT 1",
            (bot_id, our_grant_id)).fetchone()
    else:
        found = store.db.execute(
            "SELECT 1 FROM runner_grants WHERE bot=? LIMIT 1", (bot_id,)).fetchone()
    if found:
        return True
    if store.db.execute(
            "SELECT 1 FROM control_bots WHERE bot=? AND project<>? LIMIT 1",
            (bot_id, project)).fetchone():
        return True
    if not link_created and store.db.execute(
            "SELECT 1 FROM control_bots WHERE bot=? AND project=? LIMIT 1",
            (bot_id, project)).fetchone():
        return True
    for table, column in ACTOR_REFERENCES:
        if (table, column) in (("control_bots", "bot"), ("runner_grants", "bot")):
            continue
        try:
            found = store.db.execute(
                f"SELECT 1 FROM {table} WHERE {column}=? LIMIT 1", (bot_id,)).fetchone()
        except sqlite3.OperationalError:
            continue
        if found:
            return True
    return False


def retire_or_delete_actor(store, project, bot_id, owner, expected_external=None,
                           grant_id=None, link_created=False):
    """Remove only this attempt's exact grant/link, then delete or preserve actor.

    The actor is deleted only when owned by the preview account, carrying the
    preview partner external prefix, and unused outside this attempt. An actor
    adopted by another grant/link/work is left enabled; unrelated grants, links
    and usage are preserved.
    """
    row = store.db.execute("SELECT * FROM actors WHERE id=?", (bot_id,)).fetchone()
    if row is None:
        return "missing"
    if (row["owner"] != owner or row["kind"] != "bot"
            or not (row["external"] or "").startswith(PARTNER_EXTERNAL_PREFIX)):
        return "preserved"
    if expected_external is not None and row["external"] != expected_external:
        return "preserved"
    adopted = other_actor_use(store, project, bot_id, grant_id, link_created)
    if grant_id is not None:
        store.db.execute(
            "DELETE FROM runner_grants WHERE id=? AND project=? AND bot=?",
            (grant_id, project, bot_id))
    if adopted:
        return "preserved"
    if link_created:
        store.db.execute("DELETE FROM control_bots WHERE project=? AND bot=?",
                         (project, bot_id))
    if actor_referenced(store, bot_id):
        # A concurrent use appeared after our grant/link was removed; keep the
        # actor enabled rather than disabling work we do not own.
        return "preserved"
    store.db.execute("DELETE FROM actor_profiles WHERE actor=?", (bot_id,))
    store.db.execute("DELETE FROM actors WHERE id=? AND owner=? AND kind='bot' AND external=?",
                     (bot_id, owner, row["external"]))
    return "deleted"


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


def remove_partner(home, config, partner_id):
    real = config.get("real") or {}
    partners = real.get("partners", [])
    partner = next((item for item in partners if item.get("partnerId") == partner_id), None)
    if partner is None:
        print(json.dumps({"schemaVersion": 1, "removed": False, "partnerId": partner_id},
                         ensure_ascii=False))
        return
    owner = json.loads((home / "account.json").read_text(encoding="utf-8"))["actorId"]
    real["partners"] = [item for item in partners if item.get("partnerId") != partner_id]
    config["real"] = real
    write_json(home / "config.json", config)
    ui_state_path = home / "runner" / "ui-real.json"
    if ui_state_path.exists():
        ui_state = json.loads(ui_state_path.read_text(encoding="utf-8"))
        ui_state["partners"] = [item for item in ui_state.get("partners", [])
                                if item.get("id") != partner_id]
        write_json(ui_state_path, ui_state)
    store = Store(Path(config["database"]))
    cleanup = "failed"
    try:
        try:
            cleanup = retire_or_delete_actor(
                store, real["projectId"], partner_id, owner,
                partner.get("externalId"),
                grant_id=partner.get("runnerGrantId"),
                link_created=bool(partner.get("linkCreated", False)),
            )
        except sqlite3.Error:
            cleanup = "failed"
    finally:
        store.db.close()
    token_file = Path(partner.get("tokenFile", ""))
    if token_file.is_absolute() and token_file.is_relative_to(home / "runner" / "partners"):
        token_file.unlink(missing_ok=True)
    partner_dir = Path(partner.get("runnerConfig", "")).parent
    if partner_dir.is_absolute() and partner_dir.is_relative_to(home / "runner" / "partners"):
        shutil.rmtree(partner_dir, ignore_errors=True)
    for key in ("log", "receipt"):
        path = Path(partner.get(key, ""))
        if path.is_absolute() and path.is_relative_to(home / "logs"):
            path.unlink(missing_ok=True)
    print(json.dumps({"schemaVersion": 1, "removed": True,
                      "partnerId": partner_id, "actorCleanup": cleanup},
                     ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--name")
    parser.add_argument("--remove", action="store_true")
    parser.add_argument("--partner-id")
    args = parser.parse_args()
    os.umask(0o077)
    home = args.data_dir.resolve()
    config = json.loads((home / "config.json").read_text(encoding="utf-8"))
    account = json.loads((home / "account.json").read_text(encoding="utf-8"))
    if args.remove:
        if not args.partner_id:
            raise SystemExit("--partner-id is required with --remove")
        remove_partner(home, config, args.partner_id)
        return
    name = (args.name or "").strip()
    if not name or len(name) > 100:
        raise SystemExit("Partner name must be nonempty and at most 100 characters")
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
    partner_root = home / "runner" / "partners"
    used = {int(partner.get("index", 0)) for partner in real["partners"]}
    if partner_root.is_dir():
        for entry in partner_root.iterdir():
            name_parts = entry.name.split("-", 1)
            if len(name_parts) == 2 and name_parts[0] == "partner":
                number = name_parts[1].split(".", 1)[0]
                if number.isdigit():
                    used.add(int(number))
    index = max(used, default=0) + 1
    store = Store(Path(config["database"]))
    bot_id = None
    bot_external = None
    owner = None
    project = None
    grant_row = None
    link_created = False
    token_file = None
    partner_dir = None
    ui_updated = False
    config_updated = False
    partner = None
    try:
        supervisor = Supervisor(store)
        project = supervisor.project(real["projectId"])
        owner = account.get("actorId")
        if owner != project["owner"]:
            raise SystemExit("Preview account does not own this project")
        bot_external = PARTNER_EXTERNAL_PREFIX + uuid.uuid4().hex
        bot = store.register_bot(owner, {
            "kind": "bot",
            "name": name,
            "externalId": bot_external,
        })
        bot_id = bot["id"]
        link_created = store.db.execute(
            "INSERT OR IGNORE INTO control_bots VALUES(?,?)",
            (project["id"], bot_id)).rowcount == 1
        _, token = RunnerAPI(store).grant(project["id"], bot_id, 30)
        grant_row = store.db.execute(
            "SELECT id FROM runner_grants WHERE project=? AND bot=? AND token_hash IS NOT NULL "
            "ORDER BY rowid DESC LIMIT 1", (project["id"], bot_id)).fetchone()
        partner_dir = partner_root / f"partner-{index}"
        state_dir = partner_dir / "state"
        partner_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        token_file = partner_root / f"partner-{index}.token"
        write_private(token_file, token + "\n")
        runner_config = {
            "base_url": config["baseUrl"],
            "actor_id": bot_id,
            "role": name,
            "harness": "claude",
            "binary": real["claude"],
            "model": real["model"],
            "model_env": True,
            "instructions": INSTRUCTIONS,
            "members": {},
            "project_files": False,
        }
        runner_config_path = partner_dir / "runner.json"
        write_json(runner_config_path, runner_config)
        partner = {
            "index": index,
            "partnerId": bot_id,
            "partnerName": name,
            "externalId": bot_external,
            "runnerGrantId": grant_row[0] if grant_row else None,
            "linkCreated": bool(link_created),
            "runnerConfig": str(runner_config_path),
            "tokenFile": str(token_file),
            "stateDir": str(state_dir),
            "log": str(home / "logs" / f"runner-{index}.log"),
            "receipt": str(home / "logs" / f"runner-{index}-receipt.jsonl"),
        }
        ui_state_path = home / "runner" / "ui-real.json"
        if ui_state_path.exists():
            ui_state = json.loads(ui_state_path.read_text(encoding="utf-8"))
            ui_state["partners"].append({"id": bot_id, "name": name})
            write_json(ui_state_path, ui_state)
            ui_updated = True
        # config.json is the authoritative commit point.
        real["partners"].append(partner)
        config["real"] = real
        write_json(home / "config.json", config)
        config_updated = True
    except BaseException:
        if ui_updated:
            ui_state_path = home / "runner" / "ui-real.json"
            try:
                ui_state = json.loads(ui_state_path.read_text(encoding="utf-8"))
                ui_state["partners"] = [item for item in ui_state.get("partners", [])
                                        if item.get("id") != bot_id]
                write_json(ui_state_path, ui_state)
            except (OSError, ValueError):
                pass
        if config_updated:
            try:
                current = json.loads((home / "config.json").read_text(encoding="utf-8"))
                current["real"]["partners"] = [
                    item for item in current["real"].get("partners", [])
                    if item.get("partnerId") != bot_id]
                write_json(home / "config.json", current)
            except (OSError, ValueError, KeyError):
                pass
        if partner_dir is not None:
            shutil.rmtree(partner_dir, ignore_errors=True)
        if token_file is not None:
            token_file.unlink(missing_ok=True)
        if bot_id:
            if project is not None and owner is not None:
                try:
                    retire_or_delete_actor(
                        store, project["id"], bot_id, owner, bot_external,
                        grant_id=grant_row[0] if grant_row else None,
                        link_created=bool(link_created))
                except sqlite3.Error:
                    pass
        raise
    finally:
        store.db.close()
    print(json.dumps({
        "schemaVersion": 1,
        "partnerId": bot_id,
        "partnerName": name,
        "index": index,
        "runnerGrantId": grant_row[0] if grant_row else None,
        "restartRequired": True,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
