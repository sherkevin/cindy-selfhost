"""Offline project administrator for role templates and pull-only host credentials."""

import argparse
import json
import os
from pathlib import Path

from recruitment import Recruitment
from runner_api import RunnerAPI
from store import Store
from supervisor import Supervisor


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    actions = parser.add_subparsers(dest="action", required=True)
    cap = actions.add_parser("set-limit")
    cap.add_argument("project")
    cap.add_argument("slots", type=int)
    host = actions.add_parser("add-host")
    host.add_argument("project")
    host.add_argument("label")
    host.add_argument("--slots", type=int, required=True)
    host.add_argument("--days", type=int, default=7)
    host.add_argument("--token-file", type=Path, required=True)
    template = actions.add_parser("add-template")
    for key in ("project", "key", "role", "host", "harness"):
        template.add_argument(key)
    assign = actions.add_parser("assign-host")
    for key in ("project", "key", "host"):
        assign.add_argument(key)
    for command, attr in (("disable-template", "key"), ("revoke-host", "host")):
        sub = actions.add_parser(command)
        sub.add_argument("project")
        sub.add_argument(attr)
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("Supply an existing private service database")
    if args.action == "add-host" and os.name != "posix":
        parser.error("Issue the private host credential on the POSIX service host")
    os.umask(0o077)
    store = Store(args.db)
    wrote = False
    try:
        Supervisor(store)
        api = Recruitment(store, RunnerAPI(store), initialize=False)
        result = {"action": args.action, "project": args.project}
        with store.transaction(True):
            if args.action == "set-limit":
                api.limit(args.project, args.slots)
            elif args.action == "add-host":
                result["hostId"], token = api.add_host(args.project, args.label, args.slots, args.days)
                with args.token_file.open("x", encoding="ascii") as destination:
                    wrote = True
                    destination.write(token + "\n")
            elif args.action == "add-template":
                api.add_template(args.project, args.key, args.role, args.host, args.harness)
            elif args.action == "assign-host":
                api.assign_host(args.project, args.key, args.host)
            elif args.action == "revoke-host":
                api.revoke(args.project, host=args.host)
            else:
                api.revoke(args.project, key=args.key)
    except Exception:
        if wrote:
            args.token_file.unlink(missing_ok=True)
        raise
    finally:
        store.db.close()
    print(json.dumps(result))


if __name__ == "__main__":
    main()
