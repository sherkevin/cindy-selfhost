"""Offline project administrator for role templates and pull-only host credentials."""

import argparse
import getpass
import json
import os
from pathlib import Path

from recruitment import Recruitment
from runner_api import RunnerAPI
from store import Store
from supervisor import Supervisor

WRITE_ACTIONS = {
    "set-limit",
    "add-host",
    "add-template",
    "assign-host",
    "revoke-host",
    "disable-template",
}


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
    assign.add_argument("--operation-id", help="Stable request ID; reuse it when retrying")
    check = actions.add_parser("check-handover")
    for key in ("project", "key", "host"):
        check.add_argument(key)
    for sub in (assign, check):
        sub.add_argument("--from-host", help="Proceed only while the template is still bound to this host")
    for command, attr in (("disable-template", "key"), ("revoke-host", "host")):
        sub = actions.add_parser(command)
        sub.add_argument("project")
        sub.add_argument(attr)
    listing = actions.add_parser("list-hosts")
    listing.add_argument("project")
    show_host = actions.add_parser("show-host")
    show_host.add_argument("project")
    show_host.add_argument("host")
    templates = actions.add_parser("list-templates")
    templates.add_argument("project")
    templates.add_argument("--host")
    show_template = actions.add_parser("show-template")
    show_template.add_argument("project")
    show_template.add_argument("key")
    events = actions.add_parser("list-host-events")
    events.add_argument("project")
    events.add_argument("--key")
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
        with store.transaction(args.action in WRITE_ACTIONS):
            if args.action == "set-limit":
                api.limit(args.project, args.slots)
            elif args.action == "add-host":
                result["hostId"], token = api.add_host(
                    args.project, args.label, args.slots, args.days
                )
                with args.token_file.open("x", encoding="ascii") as destination:
                    wrote = True
                    destination.write(token + "\n")
            elif args.action == "add-template":
                api.add_template(args.project, args.key, args.role, args.host, args.harness)
            elif args.action == "assign-host":
                result.update(
                    api.assign_host(
                        args.project,
                        args.key,
                        args.host,
                        operation=args.operation_id,
                        expected_host=args.from_host,
                        operator=f"uid:{os.getuid()}" if hasattr(os, "getuid") else getpass.getuser(),
                    )
                )
            elif args.action == "check-handover":
                result = api.preflight_handover(
                    args.project,
                    args.key,
                    args.host, args.from_host,
                )
            elif args.action == "revoke-host":
                api.revoke(args.project, host=args.host)
            elif args.action == "disable-template":
                api.revoke(args.project, key=args.key)
            elif args.action == "list-hosts":
                result = api.hosts(args.project)
            elif args.action == "show-host":
                result = api.host(args.project, args.host)
            elif args.action == "list-templates":
                result = api.templates(args.project, host=args.host)
            elif args.action == "show-template":
                result = api.template(args.project, args.key)
            else:
                result = api.host_events(args.project, key=args.key)
    except Exception:
        if wrote:
            args.token_file.unlink(missing_ok=True)
        raise
    finally:
        store.db.close()
    print(json.dumps(result))


if __name__ == "__main__":
    main()
