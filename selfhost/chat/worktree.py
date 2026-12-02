"""Server-side Git worktree delivery: create, commit, diff, review, merge or abandon.

Fixed operations only. The module never accepts a shell command, an arbitrary Git
argument or a remote endpoint; the developer edits files inside the managed
worktree and the reviewer sees the real base/commit diff. The operator entry is
the existing local project database and CLI.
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
from store import ApiError, Store, check, digest, encode, string, uid

SCHEMA = """
CREATE TABLE IF NOT EXISTS worktree_deliveries(
    delivery TEXT PRIMARY KEY, project TEXT NOT NULL, room TEXT NOT NULL, repo TEXT NOT NULL,
    main_branch TEXT NOT NULL, base_commit TEXT NOT NULL, head_commit TEXT NOT NULL,
    worktree TEXT NOT NULL UNIQUE, branch TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL DEFAULT 'open', created TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS worktree_reviews(
    id TEXT PRIMARY KEY, delivery TEXT NOT NULL, commit_sha TEXT NOT NULL, decision TEXT NOT NULL,
    note TEXT NOT NULL, reviewer TEXT NOT NULL, created TEXT NOT NULL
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
        command,
        capture_output=True,
        text=True,
        env={**os.environ, **GIT_ENV},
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
        from supervisor import Supervisor

        Supervisor(store)

    def row(self, delivery):
        check(
            isinstance(delivery, str) and 0 < len(delivery) <= 100, "INVALID_PARAMS", 400
        )
        row = self.db.execute(
            "SELECT * FROM worktree_deliveries WHERE delivery=?", (delivery,)
        ).fetchone()
        check(row, "DELIVERY_NOT_FOUND", 404)
        return row

    def create(self, project, room, repo, *, main_branch="main", author="Engineer"):
        """Create an isolated managed worktree from the current main branch commit."""
        check(
            isinstance(project, str) and isinstance(room, str),
            "INVALID_PARAMS",
            400,
        )
        check(
            self.db.execute(
                "SELECT 1 FROM control_rooms WHERE project=? AND room=?", (project, room)
            ).fetchone(),
            "ROOM_NOT_FOUND",
            404,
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
        # Uncommitted files in the main workspace never enter the worktree.
        delivery = uid()
        branch = BRANCH_PREFIX + delivery[:8]
        worktree = root / MANAGED_DIR / delivery[:8]
        check(not worktree.exists(), "WORKTREE_EXISTS", 409)
        added = git(
            root,
            "worktree",
            "add",
            "-b",
            branch,
            str(worktree),
            base,
            ok=True,
            config=("commit.gpgsign=false",),
        )
        check(added.returncode == 0, "WORKTREE_UNAVAILABLE", 409)
        try:
            with self.store.transaction(True):
                self.db.execute(
                    """INSERT INTO worktree_deliveries
                        (delivery,project,room,repo,main_branch,base_commit,head_commit,
                         worktree,branch,state,created,updated)
                        VALUES(?,?,?,?,?,?,?,?,?,'open',?,?)""",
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
            "author": author,
        }

    def write(self, delivery, name, text, previous_sha):
        row = self.row(delivery)
        check(row["state"] == "open", "DELIVERY_NOT_OPEN", 409)
        check(filename(name), "INVALID_FILENAME", 400)
        check(
            isinstance(text, str) and "\x00" not in text, "INVALID_PARAMS", 400
        )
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

    def commit(self, delivery, message, *, author="Engineer", email="engineer@local"):
        row = self.row(delivery)
        check(row["state"] == "open", "DELIVERY_NOT_OPEN", 409)
        check(
            isinstance(message, str) and 0 < len(message) <= 500, "INVALID_PARAMS", 400
        )
        worktree = Path(row["worktree"])
        git(worktree, "add", "-A")
        status = git(worktree, "status", "--porcelain").stdout.strip()
        if not status:
            return {
                "delivery": delivery,
                "changed": False,
                "commit": row["head_commit"],
                "baseCommit": row["base_commit"],
            }
        committed = git(
            worktree,
            "commit",
            "-m",
            message,
            ok=True,
            config=(
                "commit.gpgsign=false",
                "user.name=" + author,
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
            "diff": self.diff(delivery),
        }

    def diff(self, delivery, base=None):
        row = self.row(delivery)
        base = base or row["base_commit"]
        # Diff from the repository's object store so an abandoned worktree can still be audited.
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

    def review(self, delivery, decision, note, reviewer, expected_commit):
        row = self.row(delivery)
        check(row["state"] == "open", "DELIVERY_NOT_OPEN", 409)
        check(decision in ("accepted", "needs_changes", "rejected"), "INVALID_PARAMS", 400)
        check(isinstance(note, str) and 0 < len(note) <= 8000, "INVALID_PARAMS", 400)
        check(
            isinstance(reviewer, str) and 0 < len(reviewer) <= 100, "INVALID_PARAMS", 400
        )
        check(expected_commit == row["head_commit"], "COMMIT_CHANGED", 409)
        review_id = uid()
        with self.store.transaction(True):
            self.db.execute(
                "INSERT INTO worktree_reviews VALUES(?,?,?,?,?,?,?)",
                (review_id, delivery, row["head_commit"], decision, note, reviewer, now()),
            )
        return {
            "reviewId": review_id,
            "delivery": delivery,
            "commit": row["head_commit"],
            "decision": decision,
            "reviewer": reviewer,
        }

    def _receipt(self, operation, action, fingerprint):
        check(
            isinstance(operation, str) and 0 < len(operation) <= 200, "INVALID_PARAMS", 400
        )
        prior = self.db.execute(
            "SELECT fingerprint,result FROM worktree_receipts WHERE operation=?",
            (operation,),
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

    def merge(self, delivery, operation, *, confirm, expected_main):
        """Confirm once and fast-forward the main branch ref; never overwrite a moved mainline."""
        row = self.row(delivery)
        fingerprint = digest(encode(["merge", delivery, expected_main, bool(confirm)]))
        prior = self._receipt(operation, "merge", fingerprint)
        if prior:
            return prior
        check(confirm is True, "CONFIRMATION_REQUIRED", 409)
        check(row["state"] == "open", "DELIVERY_NOT_OPEN", 409)
        latest = self.db.execute(
            "SELECT * FROM worktree_reviews WHERE delivery=? AND commit_sha=? ORDER BY rowid DESC LIMIT 1",
            (delivery, row["head_commit"]),
        ).fetchone()
        check(latest is not None and latest["decision"] == "accepted", "REVIEW_REQUIRED", 409)
        root = Path(row["repo"])
        main = resolve_commit(root, row["main_branch"])
        check(expected_main == main, "MAINLINE_CHANGED", 409)
        check(main == row["base_commit"], "MAINLINE_CHANGED", 409)
        check(
            is_ancestor(root, row["base_commit"], row["head_commit"]),
            "MAINLINE_CHANGED",
            409,
        )
        # Compare-and-swap the branch ref: the main workspace is never checked out or reset.
        updated = git(
            root,
            "update-ref",
            "refs/heads/" + row["main_branch"],
            row["head_commit"],
            row["base_commit"],
            ok=True,
        )
        check(updated.returncode == 0, "MAINLINE_CHANGED", 409)
        result = {
            "delivery": delivery,
            "state": "merged",
            "mainBranch": row["main_branch"],
            "mainCommit": row["head_commit"],
            "baseCommit": row["base_commit"],
            "reviewId": latest["id"],
        }
        with self.store.transaction(True):
            self.db.execute(
                "UPDATE worktree_deliveries SET state='merged',updated=? WHERE delivery=?",
                (now(), delivery),
            )
            self._remember(operation, delivery, "merge", fingerprint, result)
        return result

    def abandon(self, delivery, operation):
        """Remove an unmerged worktree; the main ref and main workspace stay unchanged."""
        row = self.row(delivery)
        fingerprint = digest(encode(["abandon", delivery]))
        prior = self._receipt(operation, "abandon", fingerprint)
        if prior:
            return prior
        check(row["state"] == "open", "DELIVERY_NOT_OPEN", 409)
        worktree = Path(row["worktree"])
        if worktree.exists():
            removed = git(
                Path(row["repo"]),
                "worktree",
                "remove",
                "--force",
                str(worktree),
                ok=True,
            )
            check(removed.returncode == 0, "WORKTREE_UNAVAILABLE", 409)
        result = {"delivery": delivery, "state": "abandoned"}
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
                "reviewer": review["reviewer"],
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
            "createdAt": row["created"],
            "updatedAt": row["updated"],
            "reviews": reviews,
        }
        if row["state"] == "open" or row["head_commit"] != row["base_commit"]:
            result["diff"] = self.diff(delivery)
        return result

    def list(self, project):
        check(
            isinstance(project, str) and 0 < len(project) <= 100, "INVALID_PARAMS", 400
        )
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
                    "latestReview": latest["decision"] if latest else None,
                    "latestReviewCommit": latest["commit_sha"] if latest else None,
                }
            )
        return {"items": items}


def _text(value):
    check(isinstance(value, str) and "\x00" not in value, "INVALID_PARAMS", 400)
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    actions = parser.add_subparsers(dest="action", required=True)
    init = actions.add_parser("init")
    init.add_argument("project")
    init.add_argument("room")
    init.add_argument("repo")
    init.add_argument("--main", default="main")
    init.add_argument("--author", default="Engineer")
    show = actions.add_parser("show")
    show.add_argument("delivery")
    listing = actions.add_parser("list")
    listing.add_argument("project")
    write = actions.add_parser("write")
    write.add_argument("delivery")
    write.add_argument("name")
    write.add_argument("--text-file", type=Path, required=True)
    write.add_argument("--previous-sha", default="none")
    commit = actions.add_parser("commit")
    commit.add_argument("delivery")
    commit.add_argument("--message", required=True)
    commit.add_argument("--author", default="Engineer")
    commit.add_argument("--email", default="engineer@local")
    diff = actions.add_parser("diff")
    diff.add_argument("delivery")
    diff.add_argument("--base")
    review = actions.add_parser("review")
    review.add_argument("delivery")
    review.add_argument("--decision", required=True)
    review.add_argument("--note", required=True)
    review.add_argument("--reviewer", required=True)
    review.add_argument("--expect-commit", required=True)
    merge = actions.add_parser("merge")
    merge.add_argument("delivery")
    merge.add_argument("--operation-id", required=True)
    merge.add_argument("--expect-main", required=True)
    merge.add_argument("--confirm", action="store_true")
    abandon = actions.add_parser("abandon")
    abandon.add_argument("delivery")
    abandon.add_argument("--operation-id", required=True)
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("Supply an existing private project database")
    os.umask(0o077)
    store = Store(args.db)
    try:
        service = WorktreeDelivery(store)
        if args.action == "init":
            result = service.create(
                args.project, args.room, args.repo, main_branch=args.main, author=args.author
            )
        elif args.action == "show":
            result = service.show(args.delivery)
        elif args.action == "list":
            result = service.list(args.project)
        elif args.action == "write":
            text = _text(args.text_file.read_text(encoding="utf-8"))
            previous = None if args.previous_sha == "none" else args.previous_sha
            result = service.write(args.delivery, args.name, text, previous)
        elif args.action == "commit":
            result = service.commit(
                args.delivery, args.message, author=args.author, email=args.email
            )
        elif args.action == "diff":
            result = service.diff(args.delivery, args.base)
        elif args.action == "review":
            result = service.review(
                args.delivery,
                args.decision,
                args.note,
                args.reviewer,
                args.expect_commit,
            )
        elif args.action == "merge":
            result = service.merge(
                args.delivery,
                args.operation_id,
                confirm=args.confirm,
                expected_main=args.expect_main,
            )
        else:
            result = service.abandon(args.delivery, args.operation_id)
    except ApiError as error:
        print(json.dumps({"error": {"code": error.code}}))
        raise SystemExit(1)
    except (RuntimeError, OSError, ValueError):
        print(json.dumps({"error": {"code": "GIT_UNAVAILABLE"}}))
        raise SystemExit(1)
    finally:
        store.db.close()
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
