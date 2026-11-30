"""Export a consistent room file snapshot using an outside reader/manager credential."""

import argparse
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from uuid import UUID

from model_adapters import custom_url
from platform_runtime import verify_access


def fetch(base, project, room, token, after):
    server = urlsplit(custom_url(base))
    path = (
        server.path.rstrip("/")
        + f"/selfhost/v1/projects/{project}/rooms/{room}/delivery?after={after}"
    )
    kind = (
        http.client.HTTPSConnection
        if server.scheme == "https"
        else http.client.HTTPConnection
    )
    conn = kind(server.hostname, server.port, timeout=30)
    try:
        conn.request("GET", path, headers={"Authorization": "Bearer " + token})
        reply = conn.getresponse()
        if reply.status != 200:
            raise RuntimeError("File export HTTP " + str(reply.status))
        body = reply.read(6_000_001)
        if len(body) > 6_000_000:
            raise ValueError("File snapshot exceeds local limit")
        return json.loads(body)
    finally:
        conn.close()


def export(first, more, dest):
    boundary = first["snapshotSeq"]
    files = first["files"]
    if (
        type(boundary) is not int
        or boundary < 0
        or not isinstance(files, list)
        or len(files) > 16
    ):
        raise ValueError("Invalid room snapshot")
    metadata = []
    payload = {}
    for file in files:
        name = file["name"]
        if (
            not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}\.(txt|md|html|css|json)", name)
            or name in payload
        ):
            raise ValueError("Unexpected filename in snapshot")
        data = file["text"].encode("utf-8")
        if len(data) > 32768 or sha256(data).hexdigest() != file["sha256"]:
            raise ValueError("File checksum mismatch")
        metadata.append({k: file[k] for k in ("name", "sha256", "revision")})
        payload[name] = data
    page = first
    receipts = []
    last = 0
    while True:
        for row in page["receipts"]:
            seq = row["seq"]
            if type(seq) is not int or seq <= last:
                raise ValueError("Unordered receipt page")
            last = seq
            if seq <= boundary:
                receipts.append(row)
        cursor = page["nextAfter"]
        if cursor is None or last >= boundary:
            break
        if cursor != last or last <= 0:
            raise ValueError("Invalid server cursor")
        page = more(cursor)
    if boundary and (not receipts or receipts[-1]["seq"] != boundary):
        raise ValueError("Incomplete receipt range")
    dest.mkdir(mode=0o700, exist_ok=False)
    for name, data in payload.items():
        with (dest / name).open("xb") as output:
            output.write(data)
    record = dest / ".delivery"
    record.mkdir(mode=0o700)
    with (record / "receipt.json").open("x", encoding="utf-8") as out:
        json.dump(
            {"snapshotSeq": boundary, "files": metadata, "receipts": receipts},
            out,
            indent=2,
            ensure_ascii=False,
        )
    return len(files), len(receipts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("project", "room"):
        parser.add_argument("--" + field, required=True, type=UUID)
    parser.add_argument("--url", required=True)
    parser.add_argument("--token-file", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    cfg = parser.parse_args()
    os.umask(0o077)
    verify_access(cfg.token_file, True)
    token = cfg.token_file.read_text(encoding="utf-8").strip()

    def page(after):
        return fetch(cfg.url, cfg.project, cfg.room, token, after)

    amount, events = export(page(0), page, cfg.out)
    print(f"Exported {amount} files and {events} receipts")
