"""Operator journey for a project's Git worktree review, rework, merge and abandon.

Every command is a separate process against a synthetic local Git repository.
The developer's runner grant, the independent reviewer grant and the manager
(lead) grant are the real identities; a free-form name is never accepted. The
merge updates the checked-out main branch and the main working tree together,
and abandon protects in-progress edits.
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from runner_api import RunnerAPI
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
    (root / "local-notes.txt").write_text("uncommitted local work\n", encoding="utf-8")
    return root


def make_project(db, name):
    store = Store(db)
    try:
        control = Supervisor(store)
        runners = RunnerAPI(store)
        owner = store.create_user("Owner " + name)
        with store.transaction(True):
            bot = store.register_bot(
                owner["actorId"], {"kind": "bot", "externalId": name, "name": "Engineer " + name}
            )["id"]
            project = control.create_project(owner["actorId"], name, [bot])["projectId"]
            room = control.create_room(
                control.project(project),
                {"name": "Room " + name, "leaderId": bot, "memberIds": [bot]},
            )["roomId"]
            _, manager = control.grant(project, "Lead " + name, "manager", 1)
            _, reviewer = control.grant(project, "Reviewer " + name, "reviewer", 1)
            _, runner = runners.grant(project, bot, 1)
    finally:
        store.db.close()
    tokens = {}
    for key, secret in (("manager", manager), ("reviewer", reviewer), ("runner", runner)):
        path = Path(db).parent / (name + "-" + key + ".token")
        path.write_text(secret, encoding="ascii")
        path.chmod(0o600)
        tokens[key] = path
    return {
        "project": project,
        "room": room,
        "developer": bot,
        "manager": tokens["manager"],
        "reviewer": tokens["reviewer"],
        "runner": tokens["runner"],
    }


def run_cli(db, *args):
    completed = subprocess.run(
        [sys.executable, str(CHAT / "worktree.py"), "--db", str(db), *args],
        capture_output=True,
        text=True,
    )
    if completed.returncode:
        payload = completed.stdout.strip()
        if payload:
            return completed.returncode, json.loads(payload)
        return completed.returncode, {"stderr": completed.stderr[-2000:]}
    return 0, json.loads(completed.stdout)


class WorktreeDeliveryJourney(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.db = self.root / "project.sqlite"
        self.repo_a = make_repo(self.root / "repo-a")
        self.repo_b = make_repo(self.root / "repo-b")
        self.a = make_project(self.db, "A")
        self.b = make_project(self.db, "B")

    def cli(self, *args):
        return run_cli(self.db, *args)

    def ok(self, *args):
        code, result = self.cli(*args)
        self.assertEqual(code, 0, result)
        return result

    def init(self, project):
        return self.ok(
            "init", project["project"], project["room"], str(self.repo_a if project is self.a else self.repo_b),
            "--developer", project["developer"], "--manager-token-file", str(project["manager"]),
        )

    def write(self, delivery, name, text, previous, project):
        path = self.root / ("payload-" + name)
        path.write_text(text, encoding="utf-8")
        return self.ok(
            "write", delivery, name, "--text-file", str(path),
            "--previous-sha", previous, "--runner-token-file", str(project["runner"]),
        )

    def base_sha(self, worktree, name):
        return hashlib.sha256((Path(worktree) / name).read_text().encode()).hexdigest()

    def commit(self, delivery, project, message="Update"):
        runner = str(project["runner"])
        return self.ok("commit", delivery, "--message", message, "--runner-token-file", runner)

    def review(self, delivery, project, commit, decision, note):
        return self.ok(
            "review", delivery, "--decision", decision, "--note", note,
            "--reviewer-token-file", str(project["reviewer"]), "--expect-commit", commit,
        )

    def merge(self, delivery, project, base, operation, confirm=True):
        args = [
            "merge", delivery, "--operation-id", operation,
            "--expect-main", base, "--manager-token-file", str(project["manager"]),
        ]
        if confirm:
            args.append("--confirm")
        return self.cli(*args)

    def abandon(self, delivery, project, operation, discard=False):
        args = [
            "abandon", delivery, "--operation-id", operation,
            "--manager-token-file", str(project["manager"]),
        ]
        if discard:
            args.append("--discard")
        return self.cli(*args)

    def test_web_review_checks_membership_and_grant_inside_write_transaction(self):
        from auth import REFRESH_SECONDS
        from store import uid, ApiError
        from worktree import WorktreeDelivery
        created=self.init(self.a); delivery=created['delivery']; head=created['headCommit']
        store=Store(self.db)
        try:
            service=WorktreeDelivery(store);control=Supervisor(store)
            actor=control.project(self.a['project'])['owner']
            store.auth.enroll('reviewer@example.invalid',actor=actor)
            with store.transaction(True):
                control.add_reviewer(self.a['project'],actor)
                current=int(store.auth.clock())
                token=store.auth.issue(uid(),actor,'fixture-web',current,current+REFRESH_SECONDS,client='web',method='email')['accessToken']
            def count():
                return store.db.execute('SELECT count(*) FROM worktree_reviews WHERE delivery=?',(delivery,)).fetchone()[0]
            initial=count()
            stale=service.reviewer_identity(self.a['project'],token,self.a['developer'])
            role=store.role(self.a['room'],actor)
            with store.transaction(True):
                store.db.execute('DELETE FROM members WHERE room=? AND actor=?',(self.a['room'],actor))
            with self.assertRaises(ApiError) as revoked:
                service.review(delivery,'accepted','revoked member',stale,head,reviewer_token=token,require_room_member=True)
            self.assertEqual(revoked.exception.code,'NOT_MEMBER');self.assertEqual(count(),initial)
            with store.transaction(True):
                store.db.execute('INSERT INTO members(room,actor,role) VALUES(?,?,?)',(self.a['room'],actor,role))
            service.review(delivery,'needs_changes','authorized member',None,head,reviewer_token=token,require_room_member=True)
            self.assertEqual(count(),initial+1)
            with store.transaction(True):
                store.db.execute('DELETE FROM control_reviewers WHERE project=? AND actor=?',(self.a['project'],actor))
            with self.assertRaises(ApiError):
                service.review(delivery,'accepted','revoked reviewer grant',stale,head,reviewer_token=token,require_room_member=True)
            self.assertEqual(count(),initial+1)
        finally:
            store.db.close()

    def test_checked_out_merge_updates_main_and_preserves_local_work(self):
        created = self.init(self.a)
        delivery, worktree, base = created["delivery"], created["worktree"], created["baseCommit"]
        self.assertTrue(Path(worktree).is_dir())
        self.assertFalse((Path(worktree) / "local-notes.txt").exists())
        first_sha = self.base_sha(worktree, "brief.md")
        self.write(delivery, "brief.md", "# Brief\n\nVersion one.\n", first_sha, self.a)
        commit1 = self.commit(delivery, self.a, "Version one")
        self.assertTrue(commit1["changed"])
        self.assertIn("Version one", commit1["diff"]["diff"])
        self.review(delivery, self.a, commit1["commit"], "needs_changes", "Add the second section.")
        self.write(delivery, "brief.md", "# Brief\n\nVersion two.\n\nSecond section.\n", hashlib.sha256(
            b"# Brief\n\nVersion one.\n"
        ).hexdigest(), self.a)
        commit2 = self.commit(delivery, self.a, "Version two")
        self.review(delivery, self.a, commit2["commit"], "accepted", "Both sections present.")
        shown = self.ok("show", delivery)
        self.assertEqual([row["decision"] for row in shown["reviews"]], ["needs_changes", "accepted"])
        self.assertEqual(shown["reviews"][0]["reviewerName"], "Reviewer A")
        self.assertNotEqual(shown["reviews"][0]["reviewerId"], self.a["developer"])
        # Unrelated user work, staged and untracked, must survive the merge.
        (self.repo_a / "staged.txt").write_text("keep staged\n", encoding="utf-8")
        git(self.repo_a, "add", "staged.txt")
        (self.repo_a / "untracked.txt").write_text("keep untracked\n", encoding="utf-8")
        merged = self.ok(
            "merge", delivery, "--operation-id", "merge-1", "--expect-main", base,
            "--manager-token-file", str(self.a["manager"]), "--confirm",
        )
        self.assertEqual(merged["state"], "merged")
        self.assertTrue(merged["checkedOut"])
        self.assertEqual(git(self.repo_a, "show", "main:brief.md").stdout, "# Brief\n\nVersion two.\n\nSecond section.\n")
        self.assertEqual(
            (self.repo_a / "brief.md").read_text(encoding="utf-8"),
            "# Brief\n\nVersion two.\n\nSecond section.\n",
        )
        status = git(self.repo_a, "status", "--porcelain").stdout.splitlines()
        self.assertNotIn("M  brief.md", status)
        self.assertNotIn(" M brief.md", status)
        self.assertIn("A  staged.txt", status)
        self.assertIn("?? untracked.txt", status)
        self.assertIn("?? local-notes.txt", status)
        repeat = self.ok(
            "merge", delivery, "--operation-id", "merge-1", "--expect-main", base,
            "--manager-token-file", str(self.a["manager"]), "--confirm",
        )
        self.assertEqual(repeat, merged)
        # A free-form reviewer name is not an identity: the manager grant is refused for review.
        code, refused = self.cli(
            "review", delivery, "--decision", "accepted", "--note", "self review",
            "--reviewer-token-file", str(self.a["manager"]), "--expect-commit", commit2["commit"],
        )
        self.assertNotEqual(code, 0)
        self.assertEqual(refused["error"]["code"], "NOT_AUTHORIZED")

    def test_related_local_edit_is_refused_and_retry_succeeds(self):
        created = self.init(self.a)
        delivery, base = created["delivery"], created["baseCommit"]
        self.write(
            delivery, "brief.md", "# Brief\n\nPending change.\n",
            self.base_sha(created["worktree"], "brief.md"), self.a,
        )
        committed = self.commit(delivery, self.a, "Pending change")
        self.review(delivery, self.a, committed["commit"], "accepted", "Looks good.")
        (self.repo_a / "brief.md").write_text("local edit in the main workspace\n", encoding="utf-8")
        code, refused = self.merge(delivery, self.a, base, "merge-dirty")
        self.assertNotEqual(code, 0)
        self.assertEqual(refused["error"]["code"], "MAINLINE_DIRTY")
        self.assertEqual((self.repo_a / "brief.md").read_text(), "local edit in the main workspace\n")
        self.assertEqual(git(self.repo_a, "rev-parse", "main").stdout.strip(), base)
        self.assertEqual(self.ok("show", delivery)["state"], "open")
        # Restore the related file and retry with a new operation ID.
        git(self.repo_a, "checkout", "--", "brief.md")
        merged = self.ok(
            "merge", delivery, "--operation-id", "merge-retry", "--expect-main", base,
            "--manager-token-file", str(self.a["manager"]), "--confirm",
        )
        self.assertEqual(merged["state"], "merged")
        self.assertEqual((self.repo_a / "brief.md").read_text(), "# Brief\n\nPending change.\n")

    def test_abandon_protects_in_progress_edits_and_supports_discard(self):
        created = self.init(self.a)
        delivery, worktree = created["delivery"], Path(created["worktree"])
        (worktree / "draft.md").write_text("work in progress\n", encoding="utf-8")
        code, refused = self.abandon(delivery, self.a, "abandon-dirty")
        self.assertNotEqual(code, 0)
        self.assertEqual(refused["error"]["code"], "WORKTREE_DIRTY")
        self.assertTrue((worktree / "draft.md").is_file())
        self.assertTrue((self.repo_a / "local-notes.txt").is_file())
        self.assertEqual(git(self.repo_a, "rev-parse", "main").stdout.strip(), created["baseCommit"])
        discarded = self.ok(
            "abandon", delivery, "--operation-id", "abandon-discard",
            "--manager-token-file", str(self.a["manager"]), "--discard",
        )
        self.assertEqual(discarded["state"], "abandoned")
        self.assertTrue(discarded["discarded"])
        self.assertFalse(worktree.exists())
        self.assertTrue((self.repo_a / "local-notes.txt").is_file())
        self.assertEqual(git(self.repo_a, "rev-parse", "main").stdout.strip(), created["baseCommit"])
        self.assertEqual(
            self.ok(
                "abandon", delivery, "--operation-id", "abandon-discard",
                "--manager-token-file", str(self.a["manager"]), "--discard",
            ),
            discarded,
        )
        code, again = self.abandon(delivery, self.a, "abandon-again", discard=True)
        self.assertNotEqual(code, 0)
        self.assertEqual(again["error"]["code"], "DELIVERY_NOT_OPEN")

    def test_role_identities_two_projects_and_interruption_recovery(self):
        a_created = self.init(self.a)
        b_created = self.init(self.b)
        self.write(
            a_created["delivery"], "brief.md", "# Brief\n\nProject A change.\n",
            self.base_sha(a_created["worktree"], "brief.md"), self.a,
        )
        a_commit = self.commit(a_created["delivery"], self.a, "A change")
        self.review(a_created["delivery"], self.a, a_commit["commit"], "accepted", "A accepted.")
        self.write(
            b_created["delivery"], "brief.md", "# Brief\n\nProject B change.\n",
            self.base_sha(b_created["worktree"], "brief.md"), self.b,
        )
        b_commit = self.commit(b_created["delivery"], self.b, "B change")
        self.review(b_created["delivery"], self.b, b_commit["commit"], "accepted", "B accepted.")
        merged_b = self.ok(
            "merge", b_created["delivery"], "--operation-id", "b-merge",
            "--expect-main", b_created["baseCommit"],
            "--manager-token-file", str(self.b["manager"]), "--confirm",
        )
        self.assertEqual(merged_b["state"], "merged")
        shown_a = self.ok("show", a_created["delivery"])
        self.assertEqual(shown_a["state"], "open")
        self.assertEqual(shown_a["headCommit"], a_commit["commit"])
        self.assertEqual(git(self.repo_a, "rev-parse", "main").stdout.strip(), a_created["baseCommit"])
        self.assertEqual(
            [row["delivery"] for row in self.ok("list", self.a["project"])["items"]],
            [a_created["delivery"]],
        )
        self.assertEqual(
            [row["delivery"] for row in self.ok("list", self.b["project"])["items"]],
            [b_created["delivery"]],
        )
        # Simulate a process interruption after a worktree commit but before the record.
        (Path(a_created["worktree"]) / "brief.md").write_text(
            "# Brief\n\nProject A change.\n\nOutside edit.\n", encoding="utf-8"
        )
        git(Path(a_created["worktree"]), "add", "-A")
        git(
            Path(a_created["worktree"]), "-c", "user.name=Engineer A",
            "-c", "user.email=engineer@local", "commit", "-m", "outside commit",
        )
        recovered = self.commit(a_created["delivery"], self.a, "no-op")
        self.assertFalse(recovered["changed"])
        self.assertEqual(recovered["commit"], git(Path(a_created["worktree"]), "rev-parse", "HEAD").stdout.strip())
        self.assertEqual(self.ok("show", a_created["delivery"])["headCommit"], recovered["commit"])
        self.review(
            a_created["delivery"], self.a, recovered["commit"], "accepted", "Recovered commit accepted."
        )
        # Simulate a lost merge record: the ref already points at the accepted commit.
        merged_a = self.ok(
            "merge", a_created["delivery"], "--operation-id", "a-merge",
            "--expect-main", a_created["baseCommit"],
            "--manager-token-file", str(self.a["manager"]), "--confirm",
        )
        self.assertEqual(merged_a["state"], "merged")
        store = Store(self.db)
        try:
            store.db.execute(
                "UPDATE worktree_deliveries SET state='open' WHERE delivery=?",
                (a_created["delivery"],),
            )
        finally:
            store.db.close()
        recovered_merge = self.ok(
            "merge", a_created["delivery"], "--operation-id", "a-merge-recovered",
            "--expect-main", recovered["commit"],
            "--manager-token-file", str(self.a["manager"]), "--confirm",
        )
        self.assertEqual(recovered_merge["state"], "merged")
        self.assertEqual(self.ok("show", a_created["delivery"])["state"], "merged")
        # Existing project/room records remain readable.
        store = Store(self.db)
        try:
            control = Supervisor(store)
            self.assertEqual(control.project(self.a["project"])["id"], self.a["project"])
            self.assertEqual(control.room(self.a["project"], self.a["room"])["room"], self.a["room"])
        finally:
            store.db.close()


if __name__ == "__main__":
    unittest.main()
