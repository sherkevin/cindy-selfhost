"""Local operator CLI for the existing finite goal (milestone) and its quota wait.

This only drives the existing Milestones work-queue control; it does not build a
scheduler. The token is an existing project grant file: manager for start/pause/
resume/cancel, any valid project grant for status.
"""

import argparse
import json
import os
from pathlib import Path

from milestones import Milestones
from store import ApiError, Store
from supervisor import Supervisor


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--room", required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("status")
    for name in ("start", "pause", "resume", "cancel"):
        action = actions.add_parser(name)
        action.add_argument("--operation-id", required=True)
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("Supply an existing private project database")
    if os.name == "posix" and args.token_file.stat().st_mode & 0o077:
        parser.error("The grant file must be readable only by the operator")
    token = args.token_file.read_text(encoding="ascii").strip()
    store = Store(args.db)
    try:
        control = Supervisor(store)
        service = Milestones(store)
        who = control.identity(args.project, token)
        # Validate the room/project binding before any read or change.
        control.room(args.project, args.room)
        with store.transaction(args.action != "status"):
            if args.action == "status":
                result = service.status(args.room, project=args.project)
            else:
                result = service.command(
                    args.room, who, args.action, args.operation_id, project=args.project
                )
    except ApiError as error:
        print(json.dumps({"error": {"code": error.code}}))
        raise SystemExit(1)
    except (OSError, ValueError):
        print(json.dumps({"error": {"code": "GOAL_UNAVAILABLE"}}))
        raise SystemExit(1)
    finally:
        store.db.close()
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
