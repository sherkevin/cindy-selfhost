"""List the network destinations declared by an upstream Cindy config directory."""

import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit


def destinations(config_dir):
    for filename in ("endpoint.json", "endpoint.global.json", "endpoint-manifest-mirrors.json"):
        document = json.loads((config_dir / filename).read_text(encoding="utf-8-sig"))
        if not isinstance(document, dict):
            raise ValueError(f"{filename}: expected a JSON object")
        if filename == "endpoint-manifest-mirrors.json":
            for region, mirrors in sorted(document.items()):
                if not isinstance(mirrors, list):
                    raise ValueError(f"{filename}/{region}: expected an array")
                for index, url in enumerate(mirrors):
                    yield filename, f"{region}[{index}]", url
        else:
            if document.get("schemaVersion") != 1:
                raise ValueError(f"{filename}: expected endpoint schema version 1")
            for field, url in sorted(document.items()):
                if field.lower().endswith("url") and url != "":
                    yield filename, field, url


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config_dir", type=Path, help="path to the upstream config directory")
    parser.add_argument("--allow-host", action="append", metavar="HOST",
                        help="exit with status 1 on hosts outside these exact names (repeatable)")
    args = parser.parse_args()
    allowed = {host.lower() for host in args.allow_host or []}
    rows = []
    try:
        for filename, field, url in destinations(args.config_dir):
            if not isinstance(url, str):
                raise ValueError(f"{filename}/{field}: expected a URL string")
            parsed = urlsplit(url)
            if parsed.scheme not in {"http", "https", "ws", "wss"} or not parsed.hostname:
                raise ValueError(f"{filename}/{field}: expected an absolute HTTP or WebSocket URL")
            rows.append({"file": filename, "field": field, "scheme": parsed.scheme,
                         "host": parsed.hostname, "port": parsed.port})
    except (OSError, ValueError) as error:
        parser.exit(2, f"Inventory error: {error}\n")
    unexpected = sorted({row["host"] for row in rows} - allowed) if allowed else []
    print(json.dumps({"destinations": rows, "outside_allowlist": unexpected}, indent=2))
    return int(bool(unexpected))


if __name__ == "__main__":
    raise SystemExit(main())
