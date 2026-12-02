"""Operator journey for a single project's Git worktree review, rework, merge and abandon.

Every command is a separate process against a synthetic local Git repository;
the developer edits a worktree, the reviewer inspects the real base/commit
diff, and the lead merges or abandons. The main workspace's uncommitted files
are never touched.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from store import Store
from supervisor import Supervisor

CHAT = Path(__file__).resolve().parent


def git(path, *args, ok=True):
    return subprocess.run(
        ["git", "-C", str(path), *args], capture_output=True, text=True, check=ok
    )


def make_repo(root):
    root.mkdir()
    subprocess.run(
        ["git", "init", "-b", "main"], cwd=root, capture_output=True, text=True, check=True
    )
    (root / "brief.md").write_text("# Brief\n\nOriginal.\n", encoding="utf-8")
    git(root, "add", "brief.md")
    git(root, "-c", "user.name=Seed", "-c", "user.email=seed@local", "commit", "-m", "seed")
    # An unrelated uncommitted file in the main workspace must stay isolated.
    (root / "local-notes.txt").write_text("uncommitted local work\n", encoding="utf-8")
    return root


def make_project(db_path, name):
    store = Store(db_path)
    try:
        control = Supervisor(store)
        owner = store.create_user("Owner " + name)["actorId"]
        with store.transaction(True):
            bot = store.register_bot(
                owner, {"kind": "bot", "externalId": name, "name": "Engineer " + name}
            )["id"]
            project = control.create_project(owner, name, [bot])["projectId"]
            room = control.create_room(
                control.project(project),
                {"name": "Room " + name, "leaderId": bot, "memberIds": [bot]},
            )["roomId"]
        return project, room
    finally:
        store.db.close()


def run_cli(db, *args):
    completed = subprocess.run(
        [sys.executable, str(CHAT / "worktree.py"), "--db", str(db), *args],
        capture_output=True,
        text=True,
    )
    if completed.returncode:
        payload = completed.stdout.strip()
        return completed.returncode, json.loads(payload) if payload else {}
    return 0, json.loads(completed.stdout)


def settle(text):
    """Write a temporary text file for the CLI and return its path plus sha of the file."""
    return text


class WorktreeDeliveryJourney(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.db = self.root / "project.sqlite"
        self.repo_a = make_repo(self.root / "repo-a")
        self.repo_b = make_repo(self.root / "repo-b")
        self.project_a, self.room_a = make_project(self.db, "A")
        self.project_b, self.room_b = make_project(self.db, "B")

    def cli(self, *args):
        return run_cli(self.db, *args)

    def ok(self, *args):
        code, result = self.cli(*args)
        self.assertEqual(code, 0, result)
        return result

    def write(self, delivery, name, text, previous="none"):
        path = self.root / ("payload-" + name)
        path.write_text(text, encoding="utf-8")
        return self.ok(
            "write", delivery, name, "--text-file", str(path), "--previous-sha", previous
        )

    def base_sha(self, worktree, name):
        import hashlib

        text = (Path(worktree) / name).read_text(encoding="utf-8")
        return hashlib.sha256(text.encode()).hexdigest()

    def test_worktree_commit_rework_review_and_merge(self):
        created = self.ok("init", self.project_a, self.room_a, str(self.repo_a))
        delivery, worktree, base = created["delivery"], created["worktree"], created["baseCommit"]
        self.assertTrue(Path(worktree).is_dir())
        self.assertTrue((Path(worktree) / "brief.md").exists())
        self.assertFalse((Path(worktree) / "local-notes.txt").exists())
        first_sha = self.base_sha(worktree, "brief.md")
        first = self.write(delivery, "brief.md", "# Brief\n\nVersion one.\n", first_sha)
        self.assertEqual(first["previousSha256"], first_sha)
        self.assertNotEqual(first["sha256"], first_sha)
        commit1 = self.ok("commit", delivery, "--message", "Version one")
        self.assertTrue(commit1["changed"])
        self.assertIn("Version one", commit1["diff"]["diff"])
        self.assertEqual(commit1["baseCommit"], base)
        # The reviewer sees the base and the delivered commit, and records a rework request.
        reviewed = self.ok(
            "review", delivery, "--decision", "needs_changes", "--note", "Add the second section.",
            "--reviewer", "Reviewer", "--expect-commit", commit1["commit"],
        )
        self.assertEqual(reviewed["commit"], commit1["commit"])
        # Second version on the same delivery and a fresh independent review.
        v2 = "# Brief\n\nVersion two.\n\nSecond section.\n"
        self.write(delivery, "brief.md", v2, first["sha256"])
        commit2 = self.ok("commit", delivery, "--message", "Version two")
        self.assertNotEqual(commit2["commit"], commit1["commit"])
        self.assertIn("Second section", commit2["diff"]["diff"])
        accepted = self.ok(
            "review", delivery, "--decision", "accepted", "--note", "Both sections present.",
            "--reviewer", "Reviewer", "--expect-commit", commit2["commit"],
        )
        self.assertEqual(accepted["decision"], "accepted")
        shown = self.ok("show", delivery)
        self.assertEqual([row["decision"] for row in shown["reviews"]], ["needs_changes", "accepted"])
        self.assertEqual(shown["baseCommit"], base)
        self.assertEqual(shown["headCommit"], commit2["commit"])
        # Explicit confirmation fast-forwards the main ref; duplicate confirmation applies once.
        merged = self.ok(
            "merge", delivery, "--operation-id", "merge-1", "--expect-main", base, "--confirm"
        )
        self.assertEqual(merged["state"], "merged")
        self.assertEqual(merged["mainCommit"], commit2["commit"])
        self.assertEqual(git(self.repo_a, "rev-parse", "main").stdout.strip(), commit2["commit"])
        repeat = self.ok(
            "merge", delivery, "--operation-id", "merge-1", "--expect-main", base, "--confirm"
        )
        self.assertEqual(repeat, merged)
        self.assertEqual(git(self.repo_a, "rev-parse", "main").stdout.strip(), commit2["commit"])
        # The main workspace's uncommitted file is untouched.
        self.assertTrue((self.repo_a / "local-notes.txt").exists())
        self.assertIn("local-notes.txt", git(self.repo_a, "status", "--porcelain").stdout)
        code, after = self.cli(
            "abandon", delivery, "--operation-id", "abandon-merged"
        )
        self.assertNotEqual(code, 0)
        self.assertEqual(after["error"]["code"], "DELIVERY_NOT_OPEN")

    def test_mainline_change_refuses_merge_and_abandon_preserves_main(self):
        created = self.ok("init", self.project_a, self.room_a, str(self.repo_a))
        delivery, worktree, base = created["delivery"], created["worktree"], created["baseCommit"]
        self.write(delivery, "brief.md", "# Brief\n\nPending change.\n", self.base_sha(worktree, "brief.md"))
        committed = self.ok("commit", delivery, "--message", "Pending change")
        self.ok(
            "review", delivery, "--decision", "accepted", "--note", "Looks good.",
            "--reviewer", "Reviewer", "--expect-commit", committed["commit"],
        )
        # Another developer advances the mainline without checking out the main workspace.
        tree = git(self.repo_a, "rev-parse", "main^{tree}").stdout.strip()
        other = subprocess.run(
            ["git", "-C", str(self.repo_a), "-c", "user.name=Other", "-c", "user.email=other@local",
             "commit-tree", tree, "-p", "main", "-m", "other mainline change"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        git(self.repo_a, "update-ref", "refs/heads/main", other)
        code, refused = self.cli(
            "merge", delivery, "--operation-id", "merge-mainline", "--expect-main", base, "--confirm"
        )
        self.assertNotEqual(code, 0)
        self.assertEqual(refused["error"]["code"], "MAINLINE_CHANGED")
        self.assertEqual(git(self.repo_a, "rev-parse", "main").stdout.strip(), other)
        self.assertEqual(self.ok("show", delivery)["state"], "open")
        # Abandon an unmerged delivery; the main ref and the uncommitted file stay.
        abandoned = self.ok("abandon", delivery, "--operation-id", "abandon-1")
        self.assertEqual(abandoned["state"], "abandoned")
        self.assertFalse(Path(worktree).exists())
        self.assertEqual(git(self.repo_a, "rev-parse", "main").stdout.strip(), other)
        self.assertTrue((self.repo_a / "local-notes.txt").exists())
        self.assertEqual(
            self.ok("abandon", delivery, "--operation-id", "abandon-1"), abandoned
        )
        code, again = self.cli("abandon", delivery, "--operation-id", "abandon-2")
        self.assertNotEqual(code, 0)
        self.assertEqual(again["error"]["code"], "DELIVERY_NOT_OPEN")
        shown = self.ok("show", delivery)
        self.assertEqual(shown["state"], "abandoned")
        self.assertEqual([row["decision"] for row in shown["reviews"]], ["accepted"])

    def test_two_projects_independent_and_restart_continues(self):
        delivery_a = self.ok("init", self.project_a, self.room_a, str(self.repo_a))
        delivery_b = self.ok("init", self.project_b, self.room_b, str(self.repo_b))
        self.write(
            delivery_a["delivery"], "brief.md", "# Brief\n\nProject A change.\n",
            self.base_sha(delivery_a["worktree"], "brief.md"),
        )
        commit_a = self.ok("commit", delivery_a["delivery"], "--message", "A change")
        self.ok(
            "review", delivery_a["delivery"], "--decision", "accepted", "--note", "A accepted.",
            "--reviewer", "Reviewer", "--expect-commit", commit_a["commit"],
        )
        self.write(
            delivery_b["delivery"], "brief.md", "# Brief\n\nProject B change.\n",
            self.base_sha(delivery_b["worktree"], "brief.md"),
        )
        commit_b = self.ok("commit", delivery_b["delivery"], "--message", "B change")
        self.ok(
            "review", delivery_b["delivery"], "--decision", "accepted", "--note", "B accepted.",
            "--reviewer", "Reviewer", "--expect-commit", commit_b["commit"],
        )
        merged_b = self.ok(
            "merge", delivery_b["delivery"], "--operation-id", "b-merge",
            "--expect-main", delivery_b["baseCommit"], "--confirm",
        )
        self.assertEqual(merged_b["state"], "merged")
        # A fresh process still reads Project A's open delivery; B's merge did not touch it.
        shown_a = self.ok("show", delivery_a["delivery"])
        self.assertEqual(shown_a["state"], "open")
        self.assertEqual(shown_a["headCommit"], commit_a["commit"])
        self.assertEqual(
            git(self.repo_a, "rev-parse", "main").stdout.strip(), delivery_a["baseCommit"]
        )
        self.assertEqual(
            [row["delivery"] for row in self.ok("list", self.project_a)["items"]],
            [delivery_a["delivery"]],
        )
        self.assertEqual(
            [row["delivery"] for row in self.ok("list", self.project_b)["items"]],
            [delivery_b["delivery"]],
        )
        merged_a = self.ok(
            "merge", delivery_a["delivery"], "--operation-id", "a-merge",
            "--expect-main", delivery_a["baseCommit"], "--confirm",
        )
        self.assertEqual(merged_a["mainCommit"], commit_a["commit"])
        self.assertEqual(
            git(self.repo_a, "rev-parse", "main").stdout.strip(), commit_a["commit"]
        )
        self.assertEqual(
            git(self.repo_b, "rev-parse", "main").stdout.strip(), commit_b["commit"]
        )
        # Existing project/room records remain readable after the worktree operations.
        store = Store(self.db)
        try:
            control = Supervisor(store)
            self.assertEqual(control.project(self.project_a)["id"], self.project_a)
            self.assertEqual(control.room(self.project_a, self.room_a)["room"], self.room_a)
            self.assertEqual(control.project(self.project_b)["id"], self.project_b)
        finally:
            store.db.close()


if __name__ == "__main__":
    unittest.main()
