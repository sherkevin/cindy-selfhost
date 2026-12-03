#!/usr/bin/env python3
"""Operator manager boundary and uncommitted-data protection for the S07 delivery.

Uses the synthetic delivery from task_worktree_web_setup.py and the real worktree
CLI. A reviewer service token is refused for merge/abandon; the manager token can
merge after an accepted review. Related mainline dirt blocks the merge with the
original files preserved; unrelated staged/untracked work survives the merge.
A second delivery's uncommitted draft blocks abandon unless --discard is given.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

EVIDENCE = Path(os.environ["EVIDENCE_DIR"])
PROFILE = Path(os.environ["PROFILE_DIR"])
BACKEND = Path(os.environ["BACKEND_REPO"])
PYTHON = os.environ["PYTHON_BIN"]
setup = json.loads((EVIDENCE / "worktree-web-setup.json").read_text(encoding="utf-8"))
DELIVERY = setup["delivery"]
REPO = Path(setup["repo"])
ROOM = setup["room"]
MANAGER = Path(setup["managerTokenFile"])
RUNNER = Path(setup["runnerTokenFile"])
DATABASE = PROFILE / "data" / "preview.sqlite"
CHAT = BACKEND / "selfhost" / "chat"
sys.path.insert(0, str(CHAT))
from store import Store  # noqa: E402
from supervisor import Supervisor  # noqa: E402

# A reviewer service grant, distinct from the Web owner's control_reviewers entry.
store = Store(DATABASE)
try:
    control = Supervisor(store)
    _, reviewer_secret = control.grant(setup["project"], "Service reviewer", "reviewer", 1)
finally:
    store.db.close()
REVIEWER = EVIDENCE / "worktree-reviewer.token"
REVIEWER.write_text(reviewer_secret, encoding="ascii")
REVIEWER.chmod(0o600)

def git(*args):
    return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True)

def cli(*args):
    completed = subprocess.run([PYTHON, str(CHAT / "worktree.py"), "--db", str(DATABASE), *args],
                               capture_output=True, text=True, timeout=180)
    payload = None
    try:
        payload = json.loads(completed.stdout.strip())
    except ValueError:
        payload = {"raw": completed.stdout[-2000:], "stderr": completed.stderr[-2000:]}
    return completed.returncode, payload

evidence = {"schemaVersion": 1, "delivery": DELIVERY, "repo": str(REPO)}
errors = []

def expect(name, condition, detail=None):
    evidence[name] = {"ok": bool(condition), "detail": detail}
    if not condition:
        errors.append(name)

# Reviewer cannot merge.
code, payload = cli("merge", DELIVERY, "--operation-id", "reviewer-merge-" + os.urandom(4).hex(),
                    "--expect-main", setup["baseCommit"], "--confirm",
                    "--manager-token-file", str(REVIEWER))
expect("reviewerMergeRefused", code != 0 and payload.get("error", {}).get("code") in
       ("NOT_AUTHORIZED", "INVALID_CREDENTIAL"), {"exit": code, "payload": payload})
expect("mainUnchangedAfterReviewer", git("rev-parse", "main").stdout.strip() == setup["baseCommit"], git("rev-parse", "main").stdout.strip())

# The security regression added a needs_changes review after the browser's accept;
# an independent reviewer explicitly accepts this head again before the manager step.
code, accepted = cli("review", DELIVERY, "--decision", "accepted",
                     "--note", "经理合入前复核：接受当前交付。",
                     "--reviewer-token-file", str(REVIEWER), "--expect-commit", setup["headCommit"])
expect("serviceAccepted", code == 0, {"exit": code, "payload": accepted})

# Related mainline dirt blocks the merge without changing the checkout.
(REPO / "delivered-section.md").write_text("local untracked conflict\n", encoding="utf-8")
(REPO / "keep-untracked.txt").write_text("keep untracked\n", encoding="utf-8")
(REPO / "keep-staged.txt").write_text("keep staged\n", encoding="utf-8")
git("add", "keep-staged.txt")
code, payload = cli("merge", DELIVERY, "--operation-id", "dirty-merge-" + os.urandom(4).hex(),
                    "--expect-main", setup["baseCommit"], "--confirm",
                    "--manager-token-file", str(MANAGER))
expect("relatedDirtyRefused", code != 0, {"exit": code, "payload": payload})
expect("relatedDirtyPreserved", (REPO / "delivered-section.md").read_text(encoding="utf-8") ==
       "local untracked conflict\n", (REPO / "delivered-section.md").read_text(encoding="utf-8"))
expect("mainStillBase", git("rev-parse", "main").stdout.strip() == setup["baseCommit"])
(REPO / "delivered-section.md").unlink()

# Unrelated staged/untracked content survives the real fast-forward merge.
code, payload = cli("merge", DELIVERY, "--operation-id", "manager-merge-" + os.urandom(4).hex(),
                    "--expect-main", setup["baseCommit"], "--confirm",
                    "--manager-token-file", str(MANAGER))
expect("managerMerge", code == 0, {"exit": code, "payload": payload})
expect("mergedContent", git("show", "main:delivered-section.md").stdout.startswith("# Delivered review section"))
expect("untrackedPreserved", (REPO / "keep-untracked.txt").is_file())
expect("stagedPreserved", (REPO / "keep-staged.txt").is_file() and
       "keep-staged.txt" in git("diff", "--cached", "--name-only").stdout)
evidence["mainHead"] = git("rev-parse", "main").stdout.strip()

# Second delivery: dirty worktree abandon protection, reviewer denied, discard works.
code, created = cli("init", setup["project"], ROOM, str(REPO), "--developer", setup["developer"],
                    "--manager-token-file", str(MANAGER))
second = created.get("delivery")
code, shown = cli("show", second)
worktree = Path(shown["worktree"])
draft = worktree / "draft-uncommitted.txt"
draft.write_text("unsaved draft\n", encoding="utf-8")
code, payload = cli("abandon", second, "--operation-id", "reviewer-abandon-" + os.urandom(4).hex(),
                    "--manager-token-file", str(REVIEWER))
expect("reviewerAbandonRefused", code != 0, {"exit": code, "payload": payload})
code, payload = cli("abandon", second, "--operation-id", "dirty-abandon-" + os.urandom(4).hex(),
                    "--manager-token-file", str(MANAGER))
expect("dirtyWorktreeProtected", code != 0 and payload.get("error", {}).get("code") == "WORKTREE_DIRTY" and
       draft.is_file(), {"exit": code, "payload": payload})
code, payload = cli("abandon", second, "--operation-id", "discard-abandon-" + os.urandom(4).hex(),
                    "--manager-token-file", str(MANAGER), "--discard")
expect("discardAbandon", code == 0 and not worktree.exists(), {"exit": code, "payload": payload})
expect("mainUnaffectedByAbandon", git("rev-parse", "main").stdout.strip() == evidence["mainHead"])

evidence["errors"] = errors
evidence["passed"] = not errors
(EVIDENCE / "worktree-manager.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2),
                                                encoding="utf-8")
print(json.dumps({key: evidence[key] for key in ("reviewerMergeRefused", "relatedDirtyRefused",
                                                 "managerMerge", "untrackedPreserved", "stagedPreserved",
                                                 "dirtyWorktreeProtected", "discardAbandon", "passed")},
                 ensure_ascii=False))
sys.exit(0 if not errors else 1)
