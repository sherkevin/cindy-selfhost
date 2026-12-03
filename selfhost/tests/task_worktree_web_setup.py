#!/usr/bin/env python3
"""Synthetic delivery setup for the original-Web review journey (operator step).

Creates a real Git repo and a preview.4 worktree delivery in the provisioned Web
profile, using the project manager grant and the existing developer runner token.
The signed-in Web owner is added as an independent reviewer (existing email
identity + control_reviewers), so the Web review uses that user's own account
token via the Host and the backend's existing authorization.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

PROFILE = Path(os.environ["PROFILE_DIR"])
BACKEND = Path(os.environ["BACKEND_REPO"])
PYTHON = os.environ["PYTHON_BIN"]
EVIDENCE = Path(os.environ["EVIDENCE_DIR"])
REPO = Path(os.environ.get("DELIVERY_REPO") or (EVIDENCE / "worktree-review-repo"))
CHAT = BACKEND / "selfhost" / "chat"
sys.path.insert(0, str(CHAT))
from store import Store  # noqa: E402
from supervisor import Supervisor  # noqa: E402

EVIDENCE.mkdir(parents=True, exist_ok=True)
config = json.loads((PROFILE / "config.json").read_text(encoding="utf-8"))
account = json.loads((PROFILE / "account.json").read_text(encoding="utf-8"))
bot = config["real"]["partners"][0]["partnerId"]
project = config["real"]["projectId"]
runner_token = Path(config["real"]["partners"][0]["tokenFile"])
database = Path(config["database"])

store = Store(database)
try:
    control = Supervisor(store)
    room_row = store.db.execute(
        "SELECT room FROM control_rooms WHERE project=? ORDER BY rowid LIMIT 1", (project,)
    ).fetchone()
    assert room_row, "project room missing"
    room = room_row["room"]
    members = {row["actor"] for row in store.db.execute(
        "SELECT actor FROM members WHERE room=?", (room,))}
    assert account["actorId"] in members and bot in members, (sorted(members), account["actorId"], bot)
    # Existing authorization: the project manager grant initializes the delivery;
    # the signed-in owner is added to the existing reviewer control list.
    manager_view, manager_secret = control.grant(project, "Worktree reviewer lead", "manager", 1)
    control.add_reviewer(project, account["actorId"])
finally:
    store.db.close()
manager_token = EVIDENCE / "worktree-manager.token"
manager_token.write_text(manager_secret, encoding="ascii")
manager_token.chmod(0o600)

REPO.mkdir(parents=True, exist_ok=True)
if not (REPO / ".git").is_dir():
    subprocess.run(["git", "init", "-b", "main"], cwd=REPO, check=True, capture_output=True)
    (REPO / "brief.md").write_text("# Review brief\n\nOriginal synthetic content.\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(REPO), "add", "brief.md"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(REPO), "-c", "user.name=Seed", "-c", "user.email=seed@local",
                    "commit", "-m", "seed"], check=True, capture_output=True)


def cli(*args):
    completed = subprocess.run([PYTHON, str(CHAT / "worktree.py"), "--db", str(database), *args],
                               capture_output=True, text=True, timeout=120)
    if completed.returncode:
        raise RuntimeError(completed.stdout[-1000:] + completed.stderr[-1000:])
    return json.loads(completed.stdout.strip())


created = cli("init", project, room, str(REPO), "--developer", bot,
              "--manager-token-file", str(manager_token))
delivery = created["delivery"]
change = EVIDENCE / "worktree-review-change.md"
change.write_text("# Delivered review section\n\n"
                  "This file was written by the synthetic developer and committed for Web review.\n",
                  encoding="utf-8")
cli("write", delivery, "delivered-section.md", "--text-file", str(change), "--previous-sha", "none",
    "--runner-token-file", str(runner_token))
committed = cli("commit", delivery, "--message", "Synthetic delivered change",
                "--runner-token-file", str(runner_token))
shown = cli("show", delivery)
evidence = {
    "schemaVersion": 1, "delivery": delivery, "project": project, "room": room,
    "repo": str(REPO), "developer": bot, "owner": account["actorId"],
    "managerTokenFile": str(manager_token), "runnerTokenFile": str(runner_token),
    "baseCommit": shown["baseCommit"], "headCommit": shown["headCommit"],
    "branch": shown["branch"], "state": shown["state"],
    "diff": shown.get("diff", {}).get("diff", "")[:12000],
    "reviews": shown.get("reviews", []),
}
(EVIDENCE / "worktree-web-setup.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2),
                                                  encoding="utf-8")
print(json.dumps({key: evidence[key] for key in ("delivery", "room", "headCommit", "branch")}))
