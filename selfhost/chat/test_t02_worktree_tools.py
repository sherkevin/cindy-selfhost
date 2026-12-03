"""T02: one-time Git repository, restricted directory, real Git output, review
diff and revocation refusal through the existing worktree delivery entry."""

import json
from pathlib import Path
import tempfile
import unittest

from test_worktree_delivery import git, make_project, make_repo, run_cli


class WorktreeTools(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = self.root / "tools.sqlite"
        self.repo = make_repo(self.root / "repo")
        self.project = make_project(self.db, "Tools")
        self.restricted = self.root / "restricted"
        self.restricted.mkdir(mode=0o700)
        (self.restricted / "keep.txt").write_text("restricted input\n", encoding="utf-8")

    def cli(self, *args):
        return run_cli(self.db, *args)

    def test_real_git_output_review_diff_and_revoked_grants(self):
        code, delivery = self.cli(
            "init", self.project["project"], self.project["room"], str(self.repo),
            "--developer", self.project["developer"],
            "--manager-token-file", str(self.project["manager"]),
        )
        self.assertEqual(code, 0, delivery)
        # A restricted operator directory holds the payload; the delivery worktree
        # only accepts a plain file name and the real Git command produces output.
        payload = self.restricted / "payload.txt"
        payload.write_text("Reviewed operator text\n", encoding="utf-8")
        code, written = self.cli(
            "write", delivery["delivery"], "guide.md",
            "--text-file", str(payload), "--previous-sha", "none",
            "--runner-token-file", str(self.project["runner"]),
        )
        self.assertEqual(code, 0, written)
        code, committed = self.cli(
            "commit", delivery["delivery"], "--message", "Real tool change",
            "--runner-token-file", str(self.project["runner"]),
        )
        self.assertEqual(code, 0, committed)
        code, diff = self.cli("diff", delivery["delivery"])
        self.assertEqual(code, 0, diff)
        self.assertIn("diff --git a/guide.md b/guide.md", diff["diff"])
        self.assertIn("+Reviewed operator text", diff["diff"])
        self.assertIn("1\t0\tguide.md", diff["stat"])
        self.assertEqual((Path(delivery["worktree"]) / "guide.md").read_text(encoding="utf-8"),
                         "Reviewed operator text\n")
        code, reviewed = self.cli(
            "review", delivery["delivery"], "--decision", "accepted",
            "--note", "The real diff matches the restricted payload",
            "--reviewer-token-file", str(self.project["reviewer"]),
            "--expect-commit", committed["commit"],
        )
        self.assertEqual(code, 0, reviewed)
        # Escape through the fixed file tool is refused.
        escape = self.cli(
            "write", delivery["delivery"], "../escape.txt",
            "--text-file", str(payload), "--runner-token-file", str(self.project["runner"]),
        )
        self.assertEqual(escape[0], 1)
        self.assertIn(escape[1]["error"]["code"], ("INVALID_FILENAME", "UNSAFE_PATH"))
        code, merged = self.cli(
            "merge", delivery["delivery"], "--operation-id", "t02-merge",
            "--expect-main", delivery["baseCommit"], "--confirm",
            "--manager-token-file", str(self.project["manager"]),
        )
        self.assertEqual(code, 0, merged)
        self.assertEqual(git(self.repo, "show", "main:guide.md").stdout, "Reviewed operator text\n")
        self.assertEqual((self.repo / "guide.md").read_text(encoding="utf-8"), "Reviewed operator text\n")
        self.assertEqual((self.restricted / "keep.txt").read_text(encoding="utf-8"), "restricted input\n")
        # Revoking the developer runner grant and the reviewer grant refuses a retry.
        code, second = self.cli(
            "init", self.project["project"], self.project["room"], str(self.repo),
            "--developer", self.project["developer"],
            "--manager-token-file", str(self.project["manager"]),
        )
        self.assertEqual(code, 0, second)
        with __import__("sqlite3").connect(self.db) as db:
            db.execute("UPDATE runner_grants SET token_hash=NULL WHERE bot=?", (self.project["developer"],))
            db.execute("UPDATE control_grants SET token_hash=NULL WHERE role='reviewer'")
        code, refused = self.cli(
            "write", second["delivery"], "guide2.md",
            "--text-file", str(payload), "--previous-sha", "none",
            "--runner-token-file", str(self.project["runner"]),
        )
        self.assertEqual(code, 1)
        self.assertEqual(refused["error"]["code"], "INVALID_RUNNER_TOKEN")
        code, refused_review = self.cli(
            "review", second["delivery"], "--decision", "accepted", "--note", "retry",
            "--reviewer-token-file", str(self.project["reviewer"]),
            "--expect-commit", second["baseCommit"],
        )
        self.assertEqual(code, 1)
        self.assertEqual(refused_review["error"]["code"], "INVALID_CREDENTIAL")


if __name__ == "__main__":
    unittest.main()
