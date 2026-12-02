"""Synthetic approved host process: one pull-only acquire or slot action over loopback HTTP."""

import argparse
import json
import sys
import urllib.error
import urllib.request
import uuid


def call(url, token, body):
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        method="POST",
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True, help=".../selfhost/v1/hosts")
    parser.add_argument("--report", help="Non-secret local capabilities JSON")
    parser.add_argument("--worker", required=True)
    parser.add_argument("--action", choices=("acquire", "renew", "release"), default="acquire")
    parser.add_argument("--templates", default="", help="Comma-separated local template keys")
    parser.add_argument("--slot")
    args = parser.parse_args()
    token = sys.stdin.readline().strip()
    try:
        if args.action == "acquire":
            body = {"operationId": uuid.uuid4().hex, "workerId": args.worker}
            keys = [key for key in args.templates.split(",") if key]
            if keys:
                body["templateKeys"] = keys
            if args.report:
                body["capabilities"] = json.loads(args.report)
                body["templateKeys"] = keys
            result = call(args.url + "/acquire", token, body)
        else:
            if not args.slot:
                parser.error("--slot is required for renew/release")
            result = call(
                args.url + "/slots/" + args.slot,
                token,
                {"workerId": args.worker, "action": args.action},
            )
    except urllib.error.HTTPError as error:
        print(error.read().decode())
        raise SystemExit(1)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
