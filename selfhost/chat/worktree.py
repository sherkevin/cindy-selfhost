"""Server-side Git worktree delivery: create, commit, diff, review, merge or abandon.

Fixed operations only. The module never accepts a shell command, an arbitrary Git
argument or a remote endpoint. Mutations are authorized by the existing project
manager/reviewer grants and the developer's runner grant; a free-form name is
never treated as an identity.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

from delivery import MAX_BYTES, filename
from runner_api import RunnerAPI
from store import ApiError, Store, check, digest, encode, uid
from supervisor import Supervisor

SCHEMA = """
CREATE TABLE IF NOT EXISTS worktree_deliveries(
    delivery TEXT PRIMARY KEY, project TEXT NOT NULL, room TEXT NOT NULL, repo TEXT NOT NULL,
    main_branch TEXT NOT NULL, base_commit TEXT NOT NULL, head_commit TEXT NOT NULL,
    worktree TEXT NOT NULL UNIQUE, branch TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL DEFAULT 'open', lead TEXT, lead_name TEXT,
    developer TEXT, developer_name TEXT, created TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS worktree_reviews(
    id TEXT PRIMARY KEY, delivery TEXT NOT NULL, commit_sha TEXT NOT NULL, decision TEXT NOT NULL,
    note TEXT NOT NULL, reviewer_id TEXT, reviewer_name TEXT, reviewer_kind TEXT,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS worktree_receipts(
    operation TEXT PRIMARY KEY, delivery TEXT NOT NULL, action TEXT NOT NULL,
    fingerprint TEXT NOT NULL, result TEXT NOT NULL
);
"""
MANAGED_DIR = ".cindy-worktrees"
BRANCH_PREFIX = "cindy/"
MAX_DIFF = 65536
GIT_ENV = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def git(cwd, *args, ok=False, config=()):
    command = ["git", "-C", str(cwd)]
    for item in config:
        command += ["-c", item]
    command += list(args)
    completed = subprocess.run(
        command, capture_output=True, text=True, env={**os.environ, **GIT_ENV}
    )
    if not ok and completed.returncode:
        raise RuntimeError("git operation failed")
    return completed


def repo_root(path):
    result = git(path, "rev-parse", "--show-toplevel", ok=True)
    check(result.returncode == 0, "NOT_A_GIT_REPOSITORY", 400)
    root = Path(result.stdout.strip()).resolve()
    check(root.is_dir() and not root.is_symlink(), "NOT_A_GIT_REPOSITORY", 400)
    return root


def resolve_commit(root, ref):
    result = git(root, "rev-parse", "--verify", ref + "^{commit}", ok=True)
    check(result.returncode == 0, "REF_NOT_FOUND", 409)
    return result.stdout.strip()


def is_ancestor(root, ancestor, descendant):
    return (
        git(root, "merge-base", "--is-ancestor", ancestor, descendant, ok=True).returncode == 0
    )


class WorktreeDelivery:
    def __init__(self, store):
        self.store, self.db = store, store.db
        self.db.executescript(SCHEMA)
        self._migrate()
        Supervisor(store)

    def _migrate(self):
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(worktree_deliveries)")}
        for name in ("lead", "lead_name", "developer", "developer_name"):
            if name not in columns:
                self.db.execute(f"ALTER TABLE worktree_deliveries ADD COLUMN {name} TEXT")
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(worktree_reviews)")}
        for name in ("reviewer_id", "reviewer_name", "reviewer_kind"):
            if name not in columns:
                self.db.execute(f"ALTER TABLE worktree_reviews ADD COLUMN {name} TEXT")
        if "reviewer" in columns:
            self.db.execute(
                "UPDATE worktree_reviews SET reviewer_name=COALESCE(reviewer_name,reviewer) "
                "WHERE reviewer_name IS NULL"
            )

    # ---- existing project authorization -------------------------------------------------
    def manager(self, project, token):
        """Resolve a manager/lead identity from the existing project grant."""
        check(isinstance(token, str) and token, "INVALID_TOKEN", 401)
        identity = Supervisor(self.store).identity(project, token)
        check(identity["role"] == "manager", "NOT_AUTHORIZED", 403)
        return identity

    def developer_identity(self, project, token, developer):
        """Resolve the developer bot from its existing runner credential."""
        check(isinstance(token, str) and token, "INVALID_TOKEN", 401)
        grant = RunnerAPI(self.store).identify(token)
        check(grant["project"] == project and grant["bot"] == developer, "NOT_AUTHORIZED", 403)
        return {
            "id": developer,
            "name": self.store.actor(developer)["name"],
            "kind": "bot",
        }

    def reviewer_identity(self, project, token, developer):
        """Resolve an independent reviewer from the existing reviewer grant/control entry."""
        check(isinstance(token, str) and token, "INVALID_TOKEN", 401)
        identity = Supervisor(self.store).identity(project, token)
        check(identity["role"] == "reviewer", "NOT_AUTHORIZED", 403)
        check(identity["id"] != developer, "INDEPENDENT_REVIEWER_REQUIRED", 403)
        return identity

    # ---- delivery lifecycle -------------------------------------------------------------
    def row(self, delivery):
        check(isinstance(delivery, str) and 0 < len(delivery) <= 100, "INVALID_PARAMS", 400)
        row = self.db.execute(
            "SELECT * FROM worktree_deliveries WHERE delivery=?", (delivery,)
        ).fetchone()
        check(row, "DELIVERY_NOT_FOUND", 404)
        return row

    def create(self, project, room, repo, *, main_branch="main", lead, developer_id):
        check(isinstance(project, str) and isinstance(room, str), "INVALID_PARAMS", 400)
        check(lead["role"] == "manager", "NOT_AUTHORIZED", 403)
        check(
            self.db.execute(
                "SELECT 1 FROM control_rooms WHERE project=? AND room=?", (project, room)
            ).fetchone(),
            "ROOM_NOT_FOUND",
            404,
        )
        check(
            self.db.execute(
                "SELECT 1 FROM control_bots WHERE project=? AND bot=?", (project, developer_id)
            ).fetchone(),
            "DEVELOPER_NOT_APPROVED",
            403,
        )
        check(
            self.db.execute(
                "SELECT 1 FROM members WHERE room=? AND actor=?", (room, developer_id)
            ).fetchone(),
            "DEVELOPER_NOT_IN_ROOM",
            403,
        )
        check(
            isinstance(main_branch, str)
            and bool(re.fullmatch(r"[A-Za-z0-9._/-]{1,120}", main_branch))
            and ".." not in main_branch
            and not main_branch.startswith("/"),
            "INVALID_PARAMS",
            400,
        )
        root = repo_root(Path(repo).resolve(strict=True))
        base = resolve_commit(root, main_branch)
        delivery = uid()
        branch = BRANCH_PREFIX + delivery[:8]
        worktree = root / MANAGED_DIR / delivery[:8]
        check(not worktree.exists(), "WORKTREE_EXISTS", 409)
        added = git(
            root, "worktree", "add", "-b", branch, str(worktree), base, ok=True
        )
        check(added.returncode == 0, "WORKTREE_UNAVAILABLE", 409)
        try:
            with self.store.transaction(True):
                self.db.execute(
                    """INSERT INTO worktree_deliveries
                        (delivery,project,room,repo,main_branch,base_commit,head_commit,
                         worktree,branch,state,lead,lead_name,developer,developer_name,created,updated)
                        VALUES(?,?,?,?,?,?,?,?,?,'open',?,?,?,?,?,?)""",
                    (
                        delivery,
                        project,
                        room,
                        str(root),
                        main_branch,
                        base,
                        base,
                        str(worktree),
                        branch,
                        lead["id"],
                        lead["name"],
                        developer_id,
                        self.store.actor(developer_id)["name"],
                        now(),
                        now(),
                    ),
                )
        except BaseException:
            git(root, "worktree", "remove", "--force", str(worktree), ok=True)
            raise
        return {
            "delivery": delivery,
            "projectId": project,
            "roomId": room,
            "repo": str(root),
            "mainBranch": main_branch,
            "baseCommit": base,
            "headCommit": base,
            "worktree": str(worktree),
            "branch": branch,
            "state": "open",
            "lead": {"id": lead["id"], "name": lead["name"]},
            "developer": {"id": developer_id, "name": self.store.actor(developer_id)["name"]},
        }

    def _refresh_head(self, row):
        """Adopt a commit that landed on the worktree before its record was written."""
        if row["state"] != "open":
            return row
        worktree = Path(row["worktree"])
        if not worktree.is_dir():
            return row
        current = resolve_commit(worktree, "HEAD")
        if current != row["head_commit"] and is_ancestor(
            Path(row["repo"]), row["head_commit"], current
        ):
            with self.store.transaction(True):
                self.db.execute(
                    "UPDATE worktree_deliveries SET head_commit=?,updated=? WHERE delivery=?",
                    (current, now(), row["delivery"]),
                )
            row = self.row(row["delivery"])
        return row

    def write(self, delivery, name, text, previous_sha, *, developer=None):
        row = self.row(delivery)
        if developer is not None:
            check(developer["id"] == row["developer"], "NOT_AUTHORIZED", 403)
        check(row["state"] == "open", "DELIVERY_NOT_OPEN", 409)
        check(filename(name), "INVALID_FILENAME", 400)
        check(isinstance(text, str) and "\x00" not in text, "INVALID_PARAMS", 400)
        encoded = text.encode("utf-8")
        check(0 < len(encoded) <= MAX_BYTES, "PAYLOAD_TOO_LARGE", 413)
        worktree = Path(row["worktree"]).resolve(strict=True)
        target = (worktree / name).resolve()
        check(target.parent == worktree, "UNSAFE_PATH", 400)
        current = target.read_text(encoding="utf-8") if target.exists() else None
        current_sha = hashlib.sha256(current.encode()).hexdigest() if current is not None else None
        check(previous_sha == current_sha, "FILE_CHANGED_READ_AGAIN", 409)
        target.write_text(text, encoding="utf-8")
        return {
            "delivery": delivery,
            "name": name,
            "sha256": hashlib.sha256(encoded).hexdigest(),
            "previousSha256": current_sha,
            "worktree": str(worktree),
        }

    def commit(self, delivery, message, *, developer, email="developer@local"):
        row = self._refresh_head(self.row(delivery))
        check(developer["id"] == row["developer"], "NOT_AUTHORIZED", 403)
        check(row["state"] == "open", "DELIVERY_NOT_OPEN", 409)
        check(isinstance(message, str) and 0 < len(message) <= 500, "INVALID_PARAMS", 400)
        worktree = Path(row["worktree"])
        git(worktree, "add", "-A")
        status = git(worktree, "status", "--porcelain").stdout.strip()
        if not status:
            return {
                "delivery": delivery,
                "changed": False,
                "commit": row["head_commit"],
                "baseCommit": row["base_commit"],
                "developer": developer["name"],
            }
        committed = git(
            worktree,
            "commit",
            "-m",
            message,
            ok=True,
            config=(
                "commit.gpgsign=false",
                "user.name=" + developer["name"],
                "user.email=" + email,
            ),
        )
        check(committed.returncode == 0, "COMMIT_FAILED", 409)
        commit = resolve_commit(worktree, "HEAD")
        with self.store.transaction(True):
            self.db.execute(
                "UPDATE worktree_deliveries SET head_commit=?,updated=? WHERE delivery=?",
                (commit, now(), delivery),
            )
        return {
            "delivery": delivery,
            "changed": True,
            "commit": commit,
            "baseCommit": row["base_commit"],
            "developer": developer["name"],
            "diff": self.diff(delivery),
        }

    def diff(self, delivery, base=None):
        row = self.row(delivery)
        base = base or row["base_commit"]
        repo = Path(row["repo"])
        text = git(repo, "diff", base + ".." + row["head_commit"]).stdout
        stats = git(repo, "diff", "--numstat", base + ".." + row["head_commit"]).stdout
        return {
            "delivery": delivery,
            "baseCommit": base,
            "commit": row["head_commit"],
            "stat": stats[:MAX_DIFF],
            "diff": text[:MAX_DIFF],
            "truncated": len(text) > MAX_DIFF,
        }

    def review(self, delivery, decision, note, reviewer, expected_commit, *,
               reviewer_token=None, require_room_member=False):
        check(decision in ("accepted", "needs_changes", "rejected"), "INVALID_PARAMS", 400)
        check(isinstance(note, str) and 0 < len(note) <= 8000, "INVALID_PARAMS", 400)
        review_id = uid()
        with self.store.transaction(True):
            row = self.row(delivery)
            if reviewer_token is not None:
                reviewer = self.reviewer_identity(row["project"], reviewer_token, row["developer"])
            if require_room_member:
                check(reviewer_token is not None and reviewer["kind"] == "human", "NOT_AUTHORIZED", 403)
                self.store.role(row["room"], reviewer["id"])
                self.store.require_active_room(row["room"])
            check(row["state"] == "open", "DELIVERY_NOT_OPEN", 409)
            check(reviewer["role"] == "reviewer", "NOT_AUTHORIZED", 403)
            check(reviewer["id"] != row["developer"], "INDEPENDENT_REVIEWER_REQUIRED", 403)
            check(expected_commit == row["head_commit"], "COMMIT_CHANGED", 409)
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(worktree_reviews)")}
            if "reviewer" in columns:
                self.db.execute(
                    """INSERT INTO worktree_reviews
                        (id,delivery,commit_sha,decision,note,reviewer,reviewer_id,reviewer_name,reviewer_kind,created)
                        VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (
                        review_id,
                        delivery,
                        row["head_commit"],
                        decision,
                        note,
                        reviewer["name"],
                        reviewer["id"],
                        reviewer["name"],
                        reviewer["kind"],
                        now(),
                    ),
                )
            else:
                self.db.execute(
                    """INSERT INTO worktree_reviews
                        (id,delivery,commit_sha,decision,note,reviewer_id,reviewer_name,reviewer_kind,created)
                        VALUES(?,?,?,?,?,?,?,?,?)""",
                    (
                        review_id,
                        delivery,
                        row["head_commit"],
                        decision,
                        note,
                        reviewer["id"],
                        reviewer["name"],
                        reviewer["kind"],
                        now(),
                    ),
                )
        return {
            "reviewId": review_id,
            "delivery": delivery,
            "commit": row["head_commit"],
            "decision": decision,
            "reviewer": {
                "id": reviewer["id"],
                "name": reviewer["name"],
                "kind": reviewer["kind"],
            },
        }

    def _receipt(self, operation, action, fingerprint):
        check(isinstance(operation, str) and 0 < len(operation) <= 200, "INVALID_PARAMS", 400)
        prior = self.db.execute(
            "SELECT fingerprint,result FROM worktree_receipts WHERE operation=?", (operation,)
        ).fetchone()
        if prior:
            check(prior["fingerprint"] == fingerprint, "OPERATION_CONFLICT", 409)
            return json.loads(prior["result"])
        return None

    def _remember(self, operation, delivery, action, fingerprint, result):
        self.db.execute(
            "INSERT INTO worktree_receipts VALUES(?,?,?,?,?)",
            (operation, delivery, action, fingerprint, encode(result)),
        )

    def _merged_result(self, row, lead, review_id, checked_out):
        return {
            "delivery": row["delivery"],
            "state": "merged",
            "mainBranch": row["main_branch"],
            "mainCommit": row["head_commit"],
            "baseCommit": row["base_commit"],
            "checkedOut": checked_out,
            "reviewId": review_id,
            "mergedBy": {"id": lead["id"], "name": lead["name"]},
        }

    def merge(self, delivery, operation, *, confirm, expected_main, lead):
        """Confirm once and update the checked-out main branch to the accepted revision."""
        row = self.row(delivery)
        check(lead["role"] == "manager", "NOT_AUTHORIZED", 403)
        fingerprint = digest(encode(["merge", delivery, expected_main, bool(confirm)]))
        prior = self._receipt(operation, "merge", fingerprint)
        if prior:
            return prior
        check(confirm is True, "CONFIRMATION_REQUIRED", 409)
        check(row["state"] == "open", "DELIVERY_NOT_OPEN", 409)
        root = Path(row["repo"])
        main = resolve_commit(root, row["main_branch"])
        latest = self.db.execute(
            "SELECT * FROM worktree_reviews WHERE delivery=? AND commit_sha=? ORDER BY rowid DESC LIMIT 1",
            (delivery, row["head_commit"]),
        ).fetchone()
        # Recover an interrupted merge where the ref landed but the record did not.
        if main == row["head_commit"]:
            result = self._merged_result(row, lead, latest["id"] if latest else None, True)
            with self.store.transaction(True):
                self.db.execute(
                    "UPDATE worktree_deliveries SET state='merged',updated=? WHERE delivery=?",
                    (now(), delivery),
                )
                self._remember(operation, delivery, "merge", fingerprint, result)
            return result
        check(latest is not None and latest["decision"] == "accepted", "REVIEW_REQUIRED", 409)
        check(expected_main == main, "MAINLINE_CHANGED", 409)
        check(main == row["base_commit"], "MAINLINE_CHANGED", 409)
        check(is_ancestor(root, row["base_commit"], row["head_commit"]), "MAINLINE_CHANGED", 409)
        bare = git(root, "rev-parse", "--is-bare-repository").stdout.strip() == "true"
        current = git(root, "symbolic-ref", "--quiet", "--short", "HEAD", ok=True)
        checked_out = (
            not bare
            and current.returncode == 0
            and current.stdout.strip() == row["main_branch"]
        )
        if checked_out:
            # A real fast-forward merge updates the checked-out files and index together.
            # Git refuses before writing when related local changes would be overwritten.
            merged = git(root, "merge", "--ff-only", row["head_commit"], ok=True)
            check(
                merged.returncode == 0,
                "MAINLINE_DIRTY",
                409,
                {
                    "mainBranch": row["main_branch"],
                    "worktree": str(root),
                    "action": "commit/stash the related local edits, then retry the merge",
                },
            )
        else:
            updated = git(
                root,
                "update-ref",
                "refs/heads/" + row["main_branch"],
                row["head_commit"],
                row["base_commit"],
                ok=True,
            )
            check(updated.returncode == 0, "MAINLINE_CHANGED", 409)
        check(resolve_commit(root, row["main_branch"]) == row["head_commit"], "MAINLINE_CHANGED", 409)
        result = self._merged_result(row, lead, latest["id"], checked_out)
        with self.store.transaction(True):
            self.db.execute(
                "UPDATE worktree_deliveries SET state='merged',updated=? WHERE delivery=?",
                (now(), delivery),
            )
            self._remember(operation, delivery, "merge", fingerprint, result)
        return result

    def abandon(self, delivery, operation, *, lead, discard=False):
        """Remove only the delivery worktree; refuse to delete uncommitted/untracked edits."""
        row = self.row(delivery)
        check(lead["role"] == "manager", "NOT_AUTHORIZED", 403)
        fingerprint = digest(encode(["abandon", delivery, bool(discard)]))
        prior = self._receipt(operation, "abandon", fingerprint)
        if prior:
            return prior
        check(row["state"] == "open", "DELIVERY_NOT_OPEN", 409)
        worktree = Path(row["worktree"])
        if worktree.exists():
            status = git(worktree, "status", "--porcelain", "--untracked-files=all", ok=True)
            check(status.returncode == 0, "WORKTREE_UNAVAILABLE", 409)
            if status.stdout.strip() and not discard:
                check(
                    False,
                    "WORKTREE_DIRTY",
                    409,
                    {
                        "worktree": str(worktree),
                        "action": "commit the worktree edits or re-run abandon with --discard",
                    },
                )
            removed = git(
                Path(row["repo"]),
                "worktree",
                "remove",
                *(["--force"] if discard else []),
                str(worktree),
                ok=True,
            )
            check(
                removed.returncode == 0,
                "WORKTREE_DIRTY",
                409,
                {
                    "worktree": str(worktree),
                    "action": "commit or re-run abandon with --discard",
                },
            )
        result = {
            "delivery": delivery,
            "state": "abandoned",
            "discarded": bool(discard),
            "abandonedBy": {"id": lead["id"], "name": lead["name"]},
        }
        with self.store.transaction(True):
            self.db.execute(
                "UPDATE worktree_deliveries SET state='abandoned',updated=? WHERE delivery=?",
                (now(), delivery),
            )
            self._remember(operation, delivery, "abandon", fingerprint, result)
        return result

    def show(self, delivery):
        row = self.row(delivery)
        reviews = [
            {
                "reviewId": review["id"],
                "commit": review["commit_sha"],
                "decision": review["decision"],
                "note": review["note"],
                "reviewerId": review["reviewer_id"],
                "reviewerName": review["reviewer_name"],
                "reviewerKind": review["reviewer_kind"],
                "createdAt": review["created"],
            }
            for review in self.db.execute(
                "SELECT * FROM worktree_reviews WHERE delivery=? ORDER BY rowid", (delivery,)
            )
        ]
        result = {
            "delivery": row["delivery"],
            "projectId": row["project"],
            "roomId": row["room"],
            "repo": row["repo"],
            "mainBranch": row["main_branch"],
            "baseCommit": row["base_commit"],
            "headCommit": row["head_commit"],
            "worktree": row["worktree"],
            "branch": row["branch"],
            "state": row["state"],
            "leadId": row["lead"],
            "leadName": row["lead_name"],
            "developerId": row["developer"],
            "developerName": row["developer_name"],
            "createdAt": row["created"],
            "updatedAt": row["updated"],
            "reviews": reviews,
        }
        if row["state"] == "open" or row["head_commit"] != row["base_commit"]:
            result["diff"] = self.diff(delivery)
        return result

    def list(self, project):
        check(isinstance(project, str) and 0 < len(project) <= 100, "INVALID_PARAMS", 400)
        items = []
        for row in self.db.execute(
            "SELECT * FROM worktree_deliveries WHERE project=? ORDER BY created,delivery",
            (project,),
        ):
            latest = self.db.execute(
                "SELECT decision,commit_sha FROM worktree_reviews WHERE delivery=? ORDER BY rowid DESC LIMIT 1",
                (row["delivery"],),
            ).fetchone()
            items.append(
                {
                    "delivery": row["delivery"],
                    "roomId": row["room"],
                    "baseCommit": row["base_commit"],
                    "headCommit": row["head_commit"],
                    "state": row["state"],
                    "branch": row["branch"],
                    "developerId": row["developer"],
                    "latestReview": latest["decision"] if latest else None,
                    "latestReviewCommit": latest["commit_sha"] if latest else None,
                }
            )
        return {"items": items}


def read_token(path):
    check(isinstance(path, Path), "INVALID_PARAMS", 400)
    if not path.is_file():
        raise ApiError(400, "TOKEN_FILE_REQUIRED")
    if os.name == "posix" and path.stat().st_mode & 0o077:
        raise ApiError(400, "INSECURE_TOKEN_FILE")
    return path.read_text(encoding="utf-8").strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    actions = parser.add_subparsers(dest="action", required=True)
    init = actions.add_parser("init")
    init.add_argument("project")
    init.add_argument("room")
    init.add_argument("repo")
    init.add_argument("--main", default="main")
    init.add_argument("--developer", required=True, help="Project-approved developer bot ID")
    init.add_argument("--manager-token-file", type=Path, required=True)
    show = actions.add_parser("show")
    show.add_argument("delivery")
    listing = actions.add_parser("list")
    listing.add_argument("project")
    write = actions.add_parser("write")
    write.add_argument("delivery")
    write.add_argument("name")
    write.add_argument("--text-file", type=Path, required=True)
    write.add_argument("--previous-sha", default="none")
    write.add_argument("--runner-token-file", type=Path, required=True)
    commit = actions.add_parser("commit")
    commit.add_argument("delivery")
    commit.add_argument("--message", required=True)
    commit.add_argument("--email", default="developer@local")
    commit.add_argument("--runner-token-file", type=Path, required=True)
    diff = actions.add_parser("diff")
    diff.add_argument("delivery")
    diff.add_argument("--base")
    review = actions.add_parser("review")
    review.add_argument("delivery")
    review.add_argument("--decision", required=True)
    review.add_argument("--note", required=True)
    review.add_argument("--reviewer-token-file", type=Path, required=True)
    review.add_argument("--expect-commit", required=True)
    review.add_argument("--require-room-member", action="store_true")
    merge = actions.add_parser("merge")
    merge.add_argument("delivery")
    merge.add_argument("--operation-id", required=True)
    merge.add_argument("--expect-main", required=True)
    merge.add_argument("--confirm", action="store_true")
    merge.add_argument("--manager-token-file", type=Path, required=True)
    abandon = actions.add_parser("abandon")
    abandon.add_argument("delivery")
    abandon.add_argument("--operation-id", required=True)
    abandon.add_argument("--manager-token-file", type=Path, required=True)
    abandon.add_argument("--discard", action="store_true")
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("Supply an existing private project database")
    os.umask(0o077)
    store = Store(args.db)
    try:
        service = WorktreeDelivery(store)
        if args.action == "init":
            lead = service.manager(args.project, read_token(args.manager_token_file))
            result = service.create(
                args.project,
                args.room,
                args.repo,
                main_branch=args.main,
                lead=lead,
                developer_id=args.developer,
            )
        elif args.action == "show":
            result = service.show(args.delivery)
        elif args.action == "list":
            result = service.list(args.project)
        elif args.action == "write":
            row = service.row(args.delivery)
            developer = service.developer_identity(
                row["project"], read_token(args.runner_token_file), row["developer"]
            )
            text = args.text_file.read_text(encoding="utf-8")
            check("\x00" not in text, "INVALID_PARAMS", 400)
            previous = None if args.previous_sha == "none" else args.previous_sha
            result = service.write(
                args.delivery, args.name, text, previous, developer=developer
            )
        elif args.action == "commit":
            row = service.row(args.delivery)
            developer = service.developer_identity(
                row["project"], read_token(args.runner_token_file), row["developer"]
            )
            result = service.commit(
                args.delivery, args.message, developer=developer, email=args.email
            )
        elif args.action == "diff":
            result = service.diff(args.delivery, args.base)
        elif args.action == "review":
            result = service.review(
                args.delivery, args.decision, args.note, None, args.expect_commit,
                reviewer_token=read_token(args.reviewer_token_file),
                require_room_member=args.require_room_member,
            )
        elif args.action == "merge":
            row = service.row(args.delivery)
            lead = service.manager(row["project"], read_token(args.manager_token_file))
            result = service.merge(
                args.delivery,
                args.operation_id,
                confirm=args.confirm,
                expected_main=args.expect_main,
                lead=lead,
            )
        else:
            row = service.row(args.delivery)
            lead = service.manager(row["project"], read_token(args.manager_token_file))
            result = service.abandon(
                args.delivery, args.operation_id, lead=lead, discard=args.discard
            )
    except ApiError as error:
        payload = {"error": {"code": error.code}}
        if error.details:
            payload["error"]["details"] = error.details
        print(json.dumps(payload, ensure_ascii=False))
        raise SystemExit(1)
    except (RuntimeError, OSError, ValueError):
        print(json.dumps({"error": {"code": "GIT_UNAVAILABLE"}}))
        raise SystemExit(1)
    finally:
        store.db.close()
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
