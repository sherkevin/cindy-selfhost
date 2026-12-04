"""Opt-in room file delivery. Byte versions live below an operator-selected private directory."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from aiohttp import web
from delivery_checks import check_text

from store import Store, check, digest, encode

SCHEMA = """
CREATE TABLE IF NOT EXISTS delivery_rooms(room TEXT PRIMARY KEY REFERENCES control_rooms(room), root TEXT NOT NULL UNIQUE, manifest TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS delivery_files(room TEXT NOT NULL, name TEXT NOT NULL, sha TEXT NOT NULL, rev INTEGER NOT NULL, PRIMARY KEY(room,name));
CREATE TABLE IF NOT EXISTS delivery_ops(seq INTEGER PRIMARY KEY, room TEXT NOT NULL, work TEXT NOT NULL, role TEXT NOT NULL, bot TEXT NOT NULL,
 op TEXT NOT NULL, body_sha TEXT NOT NULL, action TEXT NOT NULL, name TEXT, sha TEXT, result TEXT NOT NULL, UNIQUE(room,work,op));
CREATE INDEX IF NOT EXISTS delivery_history ON delivery_ops(room,seq);
"""
MAX_BYTES = 32768


def filename(name):
    return isinstance(name, str) and bool(
        re.fullmatch(r"[a-z][a-z0-9_-]{0,39}\.(txt|md|html|css|json)", name)
    )


def safe_root(root):
    path = Path(root)
    check(
        path.is_absolute() and path.resolve(strict=True) == path and path.is_dir(),
        "UNSAFE_DELIVERY_DIRECTORY",
    )
    check(
        os.name == "posix"
        and path.stat().st_uid == os.geteuid()
        and stat.S_IMODE(path.stat().st_mode) & 0o077 == 0,
        "PRIVATE_POSIX_DIRECTORY_REQUIRED",
    )
    return path


def config(db, project, room, root, manifest):
    safe_root(root)
    check(
        db.execute(
            "SELECT 1 FROM control_rooms WHERE project=? AND room=?", (project, room)
        ).fetchone(),
        "ROOM_NOT_FOUND",
        404,
    )
    check(
        isinstance(manifest, dict) and set(manifest) == {"files", "roles", "checks"},
        "INVALID_FILE_POLICY",
    )
    files, roles, checks = (manifest[k] for k in ("files", "roles", "checks"))
    check(
        isinstance(files, list)
        and 1 <= len(files) <= 16
        and all(filename(f) for f in files)
        and len(set(files)) == len(files),
        "INVALID_FILE_POLICY",
    )
    check(
        isinstance(roles, dict)
        and 1 <= len(roles) <= 16
        and isinstance(checks, list)
        and len(checks) <= 32,
        "INVALID_FILE_POLICY",
    )
    for key, permits in roles.items():
        check(
            db.execute(
                "SELECT 1 FROM recruit_templates WHERE project=? AND key=? AND enabled=1",
                (project, key),
            ).fetchone(),
            "TEMPLATE_UNAVAILABLE",
            403,
        )
        check(
            isinstance(permits, dict) and set(permits) == {"read", "write", "check"},
            "INVALID_FILE_POLICY",
        )
        for mode in ("read", "write"):
            names = permits[mode]
            check(
                isinstance(names, list)
                and len(names) <= 16
                and all(isinstance(n, str) and n in files for n in names)
                and len(set(names)) == len(names),
                "INVALID_FILE_POLICY",
            )
        check(
            set(permits["write"]) <= set(permits["read"])
            and type(permits["check"]) is bool,
            "INVALID_FILE_POLICY",
        )
    for rule in checks:
        check(
            isinstance(rule, dict)
            and set(rule)
            in (
                {"name", "file", "contains"},
                {"name", "file", "format"},
                {"name", "file", "mustContain", "mustOmit"},
            )
            and isinstance(rule["name"], str)
            and 0 < len(rule["name"]) <= 100
            and rule["file"] in files
            and (
                (
                    isinstance(rule.get("contains"), str)
                    and 0 < len(rule["contains"]) <= 256
                )
                or rule.get("format") in ("plain-html", "local-css")
                or (
                    "mustContain" in rule
                    and all(
                        isinstance(rule[k], list)
                        and len(rule[k]) <= 16
                        and all(
                            isinstance(s, str) and 0 < len(s) <= 256 for s in rule[k]
                        )
                        for k in ("mustContain", "mustOmit")
                    )
                    and bool(rule["mustContain"] or rule["mustOmit"])
                )
            ),
            "INVALID_FILE_POLICY",
        )
    for permit in roles.values():
        check(
            not permit["check"]
            or all(rule["file"] in permit["read"] for rule in checks),
            "INVALID_FILE_POLICY",
        )
    check(not any(Path(root).iterdir()), "EMPTY_DELIVERY_DIRECTORY_REQUIRED")
    check(
        not db.execute(
            "SELECT 1 FROM delivery_rooms WHERE room=? OR root=?", (room, str(root))
        ).fetchone(),
        "DELIVERY_ALREADY_CONFIGURED",
        409,
    )
    db.execute(
        "INSERT INTO delivery_rooms VALUES(?,?,?)", (room, str(root), encode(manifest))
    )


def checksum(data):
    return hashlib.sha256(data).hexdigest()


class Delivery:
    def __init__(self, store, runner):
        self.store, self.db, self.runner = store, store.db, runner
        self.db.executescript(SCHEMA)

    def room(self, room):
        row = self.db.execute(
            "SELECT * FROM delivery_rooms WHERE room=?", (room,)
        ).fetchone()
        check(row, "DELIVERY_NOT_CONFIGURED", 404)
        return safe_root(row["root"]), json.loads(row["manifest"])

    def version(self, room, name):
        return self.db.execute(
            "SELECT sha,rev FROM delivery_files WHERE room=? AND name=?", (room, name)
        ).fetchone()

    def read(self, root, name, sha):
        target = root / (sha + "-" + name)
        try:
            descriptor = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            check(False, "VERSION_UNREADABLE", 409)
        with os.fdopen(descriptor, "rb") as handle:
            info = os.fstat(handle.fileno())
            check(
                stat.S_ISREG(info.st_mode)
                and info.st_nlink == 1
                and info.st_size <= MAX_BYTES,
                "VERSION_UNREADABLE",
                409,
            )
            data = handle.read(MAX_BYTES + 1)
        check(checksum(data) == sha, "VERSION_HASH_MISMATCH", 409)
        return data.decode("utf-8")

    def save(self, root, name, data, sha):
        filename = root / (sha + "-" + name)
        if os.path.lexists(filename):
            self.read(root, name, sha)
            return
        # The SQLite write transaction serializes cooperating writers. A crash
        # can leave a temporary object, but never a partially published version.
        handle, temporary = tempfile.mkstemp(dir=root, prefix=".pending-")
        try:
            with os.fdopen(handle, "wb") as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, filename)
        finally:
            Path(temporary).unlink(missing_ok=True)
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def gate(self, grant, work, body):
        """Refuse a file tool whose group grant is not `tools`, before the request transaction.

        The notice has to commit on its own: the caller's failed request transaction rolls
        back, so a notice written inside it would disappear before the owner could see it.
        """
        if not isinstance(body, dict):
            return
        executor, epoch = body.get("executorId"), body.get("epoch")
        if not isinstance(executor, str) or type(epoch) is not int:
            return
        job = self.runner.lease(grant, work, executor, epoch)
        room, actor = job["room"], grant["bot"]
        if self.store.access(room, actor)[0] == "tools":
            return
        with self.store.transaction(True):
            self.store.work.capability_notice(
                room, actor, work, job["epoch"], "GROUP_AUTHORIZATION_REQUIRED")
        check(False, "GROUP_AUTHORIZATION_REQUIRED", 403)

    def actions(self, grant, work, body):
        check(set(body) == {"executorId", "epoch", "operationId", "tool", "arguments"})
        check(
            isinstance(body["executorId"], str) and 0 < len(body["executorId"]) <= 256
        )
        job = self.runner.lease(grant, work, body["executorId"], body["epoch"])
        room, actor = job["room"], grant["bot"]
        check(self.store.access(room, actor)[0] == "tools", "GROUP_AUTHORIZATION_REQUIRED", 403)
        key = self.db.execute(
            "SELECT key FROM recruit_templates WHERE project=? AND bot=? AND enabled=1",
            (grant["project"], actor),
        ).fetchone()
        root, manifest = self.room(room)
        check(
            grant["room"] == room and key and key["key"] in manifest["roles"],
            "FILE_ROLE_FORBIDDEN",
            403,
        )
        role = key["key"]
        permit = manifest["roles"][role]
        tool = body["tool"]
        args = body["arguments"]
        op = body["operationId"]
        check(
            isinstance(op, str)
            and 1 <= len(op) <= 100
            and isinstance(args, dict)
            and isinstance(tool, str)
        )
        prior = self.db.execute(
            "SELECT * FROM delivery_ops WHERE room=? AND work=? AND op=?",
            (room, work, op),
        ).fetchone()
        fingerprint = digest(encode([tool, args]))
        if prior:
            check(prior["body_sha"] == fingerprint, "OPERATION_CONFLICT", 409)
            result = json.loads(prior["result"])
            if tool == "read_file" and result.get("sha256"):
                result["text"] = self.read(root, args["name"], result["sha256"])
            return result
        count = self.db.execute(
            "SELECT COUNT(*) FROM delivery_ops WHERE room=?", (room,)
        ).fetchone()[0]
        check(count < 4096, "ROOM_FILE_OPERATION_LIMIT", 409)
        name, sha = None, None
        if tool == "list_files":
            check(not args)
            result = {
                "files": [
                    {
                        "name": n,
                        "writable": n in permit["write"],
                        "exists": self.version(room, n) is not None,
                    }
                    for n in permit["read"]
                ]
            }
        elif tool in ("read_file", "write_file"):
            needed = (
                {"name"} if tool == "read_file" else {"name", "text", "previousSha256"}
            )
            check(set(args) == needed)
            name = args["name"]
            check(
                filename(name)
                and name in permit["read" if tool == "read_file" else "write"],
                "FILE_ROLE_FORBIDDEN",
                403,
            )
            previous = self.version(room, name)
            sha = previous["sha"] if previous else None
            revision = previous["rev"] if previous else 0
            if tool == "write_file":
                check(args["previousSha256"] == sha, "FILE_CHANGED_READ_AGAIN", 409)
                check(
                    isinstance(args["text"], str)
                    and len(args["text"]) <= MAX_BYTES
                    and "\x00" not in args["text"]
                )
                try:
                    data = args["text"].encode("utf-8")
                except UnicodeEncodeError:
                    check(False, "INVALID_UTF8")
                check(0 < len(data) <= MAX_BYTES)
                new = checksum(data)
                if new != sha:
                    check(revision < 64, "FILE_REVISION_LIMIT", 409)
                    self.save(root, name, data, new)
                    revision += 1
                    self.db.execute(
                        "INSERT OR REPLACE INTO delivery_files VALUES(?,?,?,?)",
                        (room, name, new, revision),
                    )
                sha = new
            result = {"name": name, "sha256": sha, "revision": revision}
        elif tool == "check_delivery":
            check(not args and permit["check"], "FILE_ROLE_FORBIDDEN", 403)
            outcomes = []
            for rule in manifest["checks"]:
                ver = self.version(room, rule["file"])
                problem = (
                    check_text(rule, self.read(root, rule["file"], ver["sha"]))
                    if ver
                    else "File is missing"
                )
                outcomes.append(
                    {
                        "check": rule["name"],
                        "file": rule["file"],
                        "sha256": ver["sha"] if ver else None,
                        "pass": problem is None,
                        "detail": problem,
                    }
                )
            result = {
                "passed": bool(outcomes) and all(c["pass"] for c in outcomes),
                "checks": outcomes,
            }
        else:
            check(False, "UNKNOWN_FILE_ACTION")
        self.db.execute(
            "INSERT INTO delivery_ops(room,work,role,bot,op,body_sha,action,name,sha,result) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (room, work, role, actor, op, fingerprint, tool, name, sha, encode(result)),
        )
        if tool == "read_file" and sha:
            result["text"] = self.read(root, name, sha)
        return result

    def original(self, room, name, sha):
        root, manifest = self.room(room)
        check(
            filename(name)
            and name in manifest["files"]
            and re.fullmatch(r"[0-9a-f]{64}", sha),
            "FILE_NOT_FOUND",
            404,
        )
        row = self.db.execute(
            "SELECT result FROM delivery_ops WHERE room=? AND name=? AND sha=? AND action='write_file' ORDER BY seq LIMIT 1",
            (room, name, sha),
        ).fetchone()
        check(row, "FILE_NOT_FOUND", 404)
        return {**json.loads(row["result"]), "text": self.read(root, name, sha)}

    def snapshot(self, room, after):
        root, manifest = self.room(room)
        files = []
        for name in manifest["files"]:
            v = self.version(room, name)
            if v:
                files.append(
                    {
                        "name": name,
                        "sha256": v["sha"],
                        "revision": v["rev"],
                        "text": self.read(root, name, v["sha"]),
                    }
                )
        entries = self.db.execute(
            "SELECT seq,work,role,bot,action,name,sha,result FROM delivery_ops WHERE room=? AND seq>? ORDER BY seq LIMIT 101",
            (room, after),
        ).fetchall()
        receipts = [
            {**dict(row), "result": json.loads(row["result"])} for row in entries[:100]
        ]
        return {
            "files": files,
            "receipts": receipts,
            "snapshotSeq": self.db.execute(
                "SELECT COALESCE(MAX(seq),0) FROM delivery_ops WHERE room=?", (room,)
            ).fetchone()[0],
            "nextAfter": entries[99]["seq"] if len(entries) > 100 else None,
        }


def install(app, service):
    from supervisor import Supervisor

    control = Supervisor(service.store)

    async def snapshot(request):
        headers = request.headers.getall("Authorization", [])
        check(
            len(headers) == 1
            and headers[0].startswith("Bearer ")
            and "X-Chat-Actor" not in request.headers,
            "INVALID_CREDENTIAL",
            401,
        )
        pid, room = request.match_info["project"], request.match_info["room"]
        after = request.query.get("after", "0")
        check(
            set(request.query) <= {"after"}
            and len(request.query) <= 1
            and after.isascii()
            and after.isdecimal()
            and len(after) <= 15
        )
        with service.store.transaction():
            who = control.identity(pid, headers[0][7:])
            check(
                who["role"] in ("manager", "reviewer", "reader"), "NOT_AUTHORIZED", 403
            )
            control.room(pid, room)
            if "name" in request.match_info:
                check(not request.query)
                result = service.original(
                    room, request.match_info["name"], request.match_info["sha"]
                )
            else:
                result = service.snapshot(room, int(after))
        return web.json_response(
            result,
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    app.router.add_get(
        "/selfhost/v1/projects/{project}/rooms/{room}/delivery",
        snapshot,
        allow_head=False,
    )
    app.router.add_get(
        "/selfhost/v1/projects/{project}/rooms/{room}/delivery/{name}/{sha}",
        snapshot,
        allow_head=False,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("db", "project", "room", "directory", "manifest"):
        parser.add_argument("--" + field, required=True)
    args = parser.parse_args()
    from runner_api import RunnerAPI

    db = Store(Path(args.db))
    try:
        service = Delivery(db, RunnerAPI(db))
        with db.transaction(True):
            config(
                db.db,
                args.project,
                args.room,
                args.directory,
                json.loads(Path(args.manifest).read_text(encoding="utf-8")),
            )
        print("Configured private room delivery")
    finally:
        db.db.close()
