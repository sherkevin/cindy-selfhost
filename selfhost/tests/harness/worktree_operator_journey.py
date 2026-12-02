"""Reusable operator acceptance for a single project's Git worktree delivery.

Reproduces the ordinary journey: merge into a checked-out main branch, then
abandon a delivery that still holds an in-progress draft. Synthetic local repo
and loopback SQLite only; identities come from the existing project grants.
"""

import argparse
import json
from pathlib import Path
import sys
import tempfile

SELFHOST = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SELFHOST / "chat"))

from test_worktree_delivery import git, make_project, make_repo, run_cli  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, required=True, help="Existing private parent directory")
    parser.add_argument("--output", type=Path, required=True, help="Receipt path")
    args = parser.parse_args()
    parent = args.dir.resolve(strict=True)
    with tempfile.TemporaryDirectory(dir=parent, prefix="worktree-journey-") as temporary:
        root = Path(temporary)
        db = root / "project.sqlite"
        repo = make_repo(root / "repo")
        project = make_project(db, "Journey")
        code, created = run_cli(
            db,
            "init",
            project["project"],
            project["room"],
            str(repo),
            "--developer",
            project["developer"],
            "--manager-token-file",
            str(project["manager"]),
        )
        assert code == 0, created
        delivery, worktree = created["delivery"], Path(created["worktree"])
        (worktree / "brief.md").write_text("accepted revision\n", encoding="utf-8")
        code, committed = run_cli(
            db,
            "commit",
            delivery,
            "--message",
            "Ordinary update",
            "--runner-token-file",
            str(project["runner"]),
        )
        assert code == 0 and committed["changed"], committed
        code, reviewed = run_cli(
            db,
            "review",
            delivery,
            "--decision",
            "accepted",
            "--note",
            "Looks right",
            "--reviewer-token-file",
            str(project["reviewer"]),
            "--expect-commit",
            committed["commit"],
        )
        assert code == 0, reviewed
        code, merged = run_cli(
            db,
            "merge",
            delivery,
            "--operation-id",
            "journey-merge",
            "--expect-main",
            created["baseCommit"],
            "--confirm",
            "--manager-token-file",
            str(project["manager"]),
        )
        record = {
            "mergeCode": code,
            "mergeState": merged.get("state"),
            "mainCommitContainsAcceptedRevision": git(repo, "show", "main:brief.md").stdout
            == "accepted revision\n",
            "mainCheckoutContainsAcceptedRevision": (repo / "brief.md").read_text(
                encoding="utf-8"
            )
            == "accepted revision\n",
            "localNotesStillPresent": (repo / "local-notes.txt").exists(),
            "statusAfterMerge": git(repo, "status", "--porcelain").stdout.splitlines(),
            "reviewerName": reviewed.get("reviewer", {}).get("name"),
            "reviewerId": reviewed.get("reviewer", {}).get("id"),
            "developerId": project["developer"],
        }
        code, second = run_cli(
            db,
            "init",
            project["project"],
            project["room"],
            str(repo),
            "--developer",
            project["developer"],
            "--manager-token-file",
            str(project["manager"]),
        )
        assert code == 0, second
        draft_worktree = Path(second["worktree"])
        (draft_worktree / "uncommitted-draft.txt").write_text(
            "ordinary work in progress\n", encoding="utf-8"
        )
        code, abandoned = run_cli(
            db,
            "abandon",
            second["delivery"],
            "--operation-id",
            "journey-abandon",
            "--manager-token-file",
            str(project["manager"]),
        )
        record["abandonCode"] = code
        record["abandonError"] = abandoned.get("error", {}).get("code")
        record["draftSurvived"] = (draft_worktree / "uncommitted-draft.txt").is_file()
        code, discarded = run_cli(
            db,
            "abandon",
            second["delivery"],
            "--operation-id",
            "journey-discard",
            "--manager-token-file",
            str(project["manager"]),
            "--discard",
        )
        record["discardCode"] = code
        record["discardState"] = discarded.get("state")
        record["discardRemovedWorktree"] = not draft_worktree.exists()
        args.output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        args.output.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(record, indent=2))


if __name__ == "__main__":
    main()
