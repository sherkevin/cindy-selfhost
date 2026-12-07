"""Pull-only, project- and bot-scoped execution credentials for external text runners."""
import argparse
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time

from aiohttp import web
from store import ApiError, Store, check, digest, encode, natural, string, uid


SCHEMA = """
CREATE TABLE IF NOT EXISTS runner_grants (
    id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES control_projects(id),
    bot TEXT NOT NULL REFERENCES actors(id), token_hash TEXT UNIQUE, expires INTEGER NOT NULL,
    room TEXT REFERENCES control_rooms(room)
);
CREATE TABLE IF NOT EXISTS runner_leases (
    work TEXT PRIMARY KEY REFERENCES group_work(id), epoch INTEGER NOT NULL,
    grant_id TEXT NOT NULL REFERENCES runner_grants(id), executor TEXT NOT NULL,
    nonce TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runner_operations (
    grant_id TEXT NOT NULL REFERENCES runner_grants(id), op TEXT NOT NULL, fingerprint TEXT NOT NULL,
    work TEXT NOT NULL REFERENCES group_work(id), epoch INTEGER NOT NULL,
    PRIMARY KEY(grant_id,op)
);
"""
HISTORY_LIMIT = 50
RUNNER_ROUTE = "/selfhost/v1/runner"
# Safe, stable failure categories the runner may report.  The group UI and
# milestone wait logic can query the status after the turn; raw provider text is
# never accepted here.
FAILURE_CODES = {
    "usage_limit", "disconnected", "error", "media_unavailable",
    "media_unsupported", "media_too_large", "media_understanding_unavailable",
    "media_understanding_failed",
}


class RunnerAPI:
    def __init__(self, store):
        self.store = store
        self.db = store.db
        self.db.executescript(SCHEMA)
        # Databases created before room-scoped grants need the nullable column added in place.
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(runner_grants)")}
        if "room" not in columns:
            try:
                self.db.execute(
                    "ALTER TABLE runner_grants ADD COLUMN room TEXT REFERENCES control_rooms(room)"
                )
            except sqlite3.OperationalError as error:
                if "duplicate column name" not in str(error).lower():
                    raise
        from recruitment import SCHEMA as recruitment_schema
        self.db.executescript(recruitment_schema)
        self.store.work.host_managed = self.is_host_managed

    def is_host_managed(self, bot):
        return self.db.execute("SELECT 1 FROM recruit_templates WHERE bot=?", (bot,)).fetchone() is not None

    def grant(self, project, bot, days=7, room=None):
        check(not self.is_host_managed(bot), "TEMPLATE_HOST_REQUIRED", 403)
        approved = self.db.execute("""SELECT 1 FROM control_bots c JOIN actors b ON b.id=c.bot
            WHERE c.project=? AND c.bot=? AND b.kind='bot'""", (project, bot)).fetchone()
        check(approved, "BOT_NOT_APPROVED", 403)
        check(type(days) is int and 1 <= days <= 90)
        if room is not None:
            # A selected-room grant names one project room and requires the bot to be an
            # active member there at issuance; use is re-checked through the lease join.
            check(isinstance(room, str) and 0 < len(room) <= 100, "INVALID_PARAMS", 400)
            mapped = self.db.execute(
                "SELECT 1 FROM control_rooms WHERE project=? AND room=?", (project, room)
            ).fetchone()
            check(mapped, "ROOM_NOT_FOUND", 404)
            check(
                self.db.execute(
                    "SELECT 1 FROM members WHERE room=? AND actor=?", (room, bot)
                ).fetchone(),
                "BOT_NOT_IN_ROOM",
                403,
            )
            check(not self.store.banned(room, bot), "BOT_NOT_IN_ROOM", 403)
        gid, secret, expires = uid(), "rnr_" + secrets.token_urlsafe(48), int(time.time()) + days * 86400
        self.db.execute(
            "INSERT INTO runner_grants(id,project,bot,token_hash,expires,room) VALUES(?,?,?,?,?,?)",
            (gid, project, bot, digest(secret), expires, room),
        )
        return {"grantId":gid, "projectId":project, "botId":bot, "roomId":room, "expiresAt":expires}, secret

    def revoke(self, project, gid):
        changed = self.db.execute("""UPDATE runner_grants SET token_hash=NULL
            WHERE project=? AND id=? AND token_hash IS NOT NULL""", (project, gid)).rowcount
        check(changed, "GRANT_NOT_FOUND", 404)
        return {"revokedGrantId":gid}

    def identify(self, token):
        check(isinstance(token,str) and token.startswith("rnr_") and len(token) <= 128 and token.isascii(),
              "INVALID_RUNNER_TOKEN", 401)
        # A host slot's room takes precedence for recruitment grants; a manual grant carries
        # its own selected room, and a project-wide grant leaves both empty.
        grant = self.db.execute("""SELECT g.id,g.project,g.bot,g.token_hash,g.expires,
                g.room AS manual_room, s.room AS slot_room,
                COALESCE(s.room,g.room) AS room
            FROM runner_grants g LEFT JOIN recruit_slots s ON s.grant_id=g.id
            JOIN control_bots b ON b.project=g.project AND b.bot=g.bot
            WHERE g.token_hash=? AND g.expires>?""", (digest(token), int(time.time()))).fetchone()
        check(grant, "INVALID_RUNNER_TOKEN", 401)
        return grant

    def _room_authorized(self, project, room, bot):
        """Whether a manual room grant may act here now: mapping, membership, access and ban."""
        mapping = self.db.execute(
            "SELECT 1 FROM control_rooms WHERE project=? AND room=?", (project, room)
        ).fetchone()
        member = self.db.execute(
            "SELECT 1 FROM members WHERE room=? AND actor=?", (room, bot)
        ).fetchone()
        access = self.db.execute(
            "SELECT access FROM member_access WHERE room=? AND actor=?", (room, bot)
        ).fetchone()
        return (
            mapping is not None
            and member is not None
            and (access is None or access["access"] != "none")
            and not self.store.banned(room, bot)
        )

    def authorize(self, grant):
        """Gate every manual selected-room action on current active, unbanned membership.

        Project-wide manual grants and recruitment slot grants keep their existing lifecycle
        (the lease join already checks membership for their executions). A manual room grant is
        re-checked here before claim, retry, context, update, file tools or recruitment, so a
        token cannot act in a room after the bot leaves, is removed, loses access or is banned.
        """
        room = grant["manual_room"]
        if room is None:
            return
        # One opaque refusal for a missing membership, a restricted access or a ban.
        check(self._room_authorized(grant["project"], room, grant["bot"]),
              "ROOM_NOT_AUTHORIZED", 403)

    def _grant_view(self, row):
        active = bool(row["active"]) and row["expires"] > int(time.time())
        approved = self.db.execute(
            "SELECT 1 FROM control_bots WHERE project=? AND bot=?",
            (row["project"], row["bot"]),
        ).fetchone() is not None
        authorized = (
            active
            and approved
            and (row["room"] is None or self._room_authorized(row["project"], row["room"], row["bot"]))
        )
        return {
            "grantId": row["id"],
            "projectId": row["project"],
            "botId": row["bot"],
            "botName": row["bot_name"],
            "roomId": row["room"],
            "roomName": row["room_name"],
            "scope": "project" if row["room"] is None else "room",
            "status": "active" if active else ("expired" if row["active"] else "revoked"),
            "authorized": authorized,
            "expiresAt": row["expires"],
        }

    def list_grants(self, project, *, bot=None, room=None, include_revoked=False):
        """Sanitized operator view of one project's runner grants; never a token hash."""
        check(
            self.db.execute("SELECT 1 FROM control_projects WHERE id=?", (project,)).fetchone(),
            "PROJECT_NOT_FOUND",
            404,
        )
        for value, name in ((bot, "bot"), (room, "room")):
            if value is not None:
                check(isinstance(value, str) and 0 < len(value) <= 100, "INVALID_PARAMS", 400)
        sql = """SELECT g.id,g.project,g.bot,COALESCE(s.room,g.room) AS room,g.expires,
                    (g.token_hash IS NOT NULL) AS active,
                    a.name AS bot_name, r.name AS room_name
            FROM runner_grants g JOIN actors a ON a.id=g.bot
            LEFT JOIN recruit_slots s ON s.grant_id=g.id
            LEFT JOIN rooms r ON r.id=COALESCE(s.room,g.room)
            WHERE g.project=?"""
        args = [project]
        if bot is not None:
            sql += " AND g.bot=?"
            args.append(bot)
        if room is not None:
            sql += " AND COALESCE(s.room,g.room)=?"
            args.append(room)
        if not include_revoked:
            sql += " AND g.token_hash IS NOT NULL"
        sql += " ORDER BY g.rowid"
        return {"items": [self._grant_view(row) for row in self.db.execute(sql, args)]}

    def show_grant(self, project, grant_id):
        """One sanitized grant, including a revoked or expired one the operator names."""
        check(isinstance(grant_id, str) and 0 < len(grant_id) <= 100, "INVALID_PARAMS", 400)
        check(
            self.db.execute("SELECT 1 FROM control_projects WHERE id=?", (project,)).fetchone(),
            "PROJECT_NOT_FOUND",
            404,
        )
        row = self.db.execute("""SELECT g.id,g.project,g.bot,COALESCE(s.room,g.room) AS room,g.expires,
                    (g.token_hash IS NOT NULL) AS active,
                    a.name AS bot_name, r.name AS room_name
            FROM runner_grants g JOIN actors a ON a.id=g.bot
            LEFT JOIN recruit_slots s ON s.grant_id=g.id
            LEFT JOIN rooms r ON r.id=COALESCE(s.room,g.room)
            WHERE g.project=? AND g.id=?""", (project, grant_id)).fetchone()
        check(row, "GRANT_NOT_FOUND", 404)
        return self._grant_view(row)

    def lease(self, grant, work, executor, epoch, *, live=True):
        row = self.db.execute("""SELECT w.*,l.grant_id,l.executor AS worker,l.nonce,l.epoch AS issued_epoch
            FROM group_work w JOIN control_rooms r ON r.room=w.room
            JOIN members m ON m.room=w.room AND m.actor=w.bot
            LEFT JOIN runner_leases l ON l.work=w.id
            WHERE r.project=? AND w.bot=? AND w.id=?""", (grant["project"], grant["bot"], work)).fetchone()
        check(row, "EXECUTION_NOT_FOUND", 404)
        check(grant["room"] is None or grant["room"] == row["room"], "EXECUTION_NOT_FOUND", 404)
        check(row["grant_id"] == grant["id"] and row["worker"] == executor and row["executor"] == row["nonce"]
              and type(epoch) is int and epoch == row["epoch"] == row["issued_epoch"], "STALE_EXECUTOR", 409)
        if live:
            check(row["status"] == "running" and row["expires"] > self.store.work.clock(), "STALE_EXECUTOR", 409)
        return row

    def receipt(self, grant, operation, fingerprint):
        row = self.db.execute("SELECT * FROM runner_operations WHERE grant_id=? AND op=?",
                              (grant["id"], operation)).fetchone()
        if row:
            check(row["fingerprint"] == fingerprint, "OPERATION_CONFLICT", 409)
        return row

    def remember(self, grant, operation, fingerprint, work, epoch):
        self.db.execute("INSERT INTO runner_operations VALUES(?,?,?,?,?)",
                        (grant["id"], operation, fingerprint, work, epoch))

    def claim(self, grant, body):
        check(set(body) == {"executorId","operationId"})
        executor = string(body["executorId"], 256)
        operation = string(body["operationId"], 200)
        fingerprint = digest(encode(["claim", body]))
        prior = self.receipt(grant, operation, fingerprint)
        if prior:
            row = self.lease(grant, prior["work"], executor, prior["epoch"])
            return {"execution":self.store.work.view(row)}
        row = self.store.work.next_job(grant["bot"], project=grant["project"], room=grant["room"])
        if row is None:
            return {"execution":None}
        # This nonce is a native-queue executor ID. Never expose it through the runner API.
        nonce = secrets.token_urlsafe(32)
        execution = self.store.work.start(row, nonce)
        self.db.execute("""INSERT INTO runner_leases VALUES(?,?,?,?,?)
            ON CONFLICT(work) DO UPDATE SET epoch=excluded.epoch, grant_id=excluded.grant_id,
            executor=excluded.executor, nonce=excluded.nonce""",
            (row["id"], execution["epoch"], grant["id"], executor, nonce))
        self.remember(grant, operation, fingerprint, row["id"], execution["epoch"])
        return {"execution":execution}

    def context(self, grant, work, query):
        check(set(query) == {"executorId","epoch"} and len(query) == 2)
        executor, epoch = string(query["executorId"], 256), natural(query["epoch"])
        row = self.lease(grant, work, executor, epoch)
        room, bot = row["room"], grant["bot"]
        thread = row["lane"]
        limit = HISTORY_LIMIT - 1 if thread else HISTORY_LIMIT
        page = {"before":row["seq"]+1, "threadRootId":thread, "limit":limit}
        history = list(reversed(self.store.page(room, page, bot)))
        if thread:
            history.insert(0, self.store.message(room, thread, bot))
        room_row = self.db.execute("SELECT * FROM rooms WHERE id=?", (room,)).fetchone()
        source = self.store.message(room,row["source"],bot)
        # Image bytes stay in the operator-owned store.  Give the runner only a
        # short-lived, room-scoped grant for images on the triggering message; a
        # missing grant is reported as a stable item so the image turn fails closed.
        runner_media = getattr(self.store.media, "runner_media", None)
        if runner_media is not None:
            # A personal stand-in speaks under its owner's group membership.
            media = runner_media(room, row["mask_owner"] or bot, [source])
            if media:
                source = {**source, "media": media}
        elif any(isinstance(block, dict) and block.get("type") == "media"
                 for block in (source.get("content") or [])):
            source = {**source, "media": [
                {"mediaId": block.get("mediaId"), "error": "MEDIA_STORAGE_UNAVAILABLE"}
                for block in (source.get("content") or [])
                if isinstance(block, dict) and block.get("type") == "media"
            ]}
        return {"execution":self.store.work.view(row), "room":self.store.room_view(room_row), "members":self.store.members(room),
                "message":source, "history":history}

    def update(self, grant, work, body):
        check(not set(body) - {"operationId","executorId","epoch","action","content","mentions","failure","capabilities","acknowledged"})
        executor = string(body.get("executorId"), 256)
        operation = string(body.get("operationId"), 200)
        epoch, action = body.get("epoch"), body.get("action")
        check(type(epoch) is int and epoch > 0 and action in ("heartbeat","complete","fail","cancel"))
        check(body.get("failure") is None
              or (action == "fail" and isinstance(body["failure"], str)
                  and body["failure"] in FAILURE_CODES),
              "INVALID_FAILURE")
        check(body.get("capabilities") is None
              or (action == "heartbeat" and isinstance(body["capabilities"], list)
                  and all(item in ("pause", "interject") for item in body["capabilities"])),
              "INVALID_CAPABILITY")
        check(body.get("acknowledged") is None
              or (action == "heartbeat" and isinstance(body["acknowledged"], list)
                  and len(body["acknowledged"]) <= 50
                  and all(isinstance(item, str) and 0 < len(item) <= 100
                          for item in body["acknowledged"])),
              "INVALID_INTERJECTION_ACK")
        if action != "complete":
            check("content" not in body and "mentions" not in body)
        elif "content" in body or "mentions" in body:
            check(isinstance(body.get("content"),list) and body["content"])
        fingerprint = digest(encode(["update", work, body]))
        prior = self.receipt(grant, operation, fingerprint)
        row = self.lease(grant, work, executor, epoch, live=(action == "heartbeat"))
        if prior:
            return {}
        mentions = body.get("mentions", [])
        check(isinstance(mentions, list) and len(mentions) <= 100)
        for target in mentions:
            actor = self.store.actor(string(target,100))
            if actor["kind"] == "bot":
                check(self.db.execute("SELECT 1 FROM control_bots WHERE project=? AND bot=?",
                      (grant["project"], target)).fetchone(), "BOT_NOT_APPROVED", 403)
        result = self.store.work.update(
            row["room"], grant["bot"], work, {**body, "executorId": row["nonce"]})
        self.remember(grant, operation, fingerprint, work, epoch)
        return result or {}


def install_runner(app, store):
    api = RunnerAPI(store)
    from delivery import Delivery, install as install_delivery
    delivery = Delivery(store, api)
    install_delivery(app, delivery)
    from milestones import Milestones, install as install_milestones
    milestones = Milestones(store)
    # Startup catch-up: a due quota wait that is still authorized resumes on
    # the existing queue path before the service accepts requests.
    with store.transaction(True):
        milestones.sweep()
    install_milestones(app, milestones)
    from recruitment import Recruitment, install_hosts
    recruiting = Recruitment(store, api, initialize=False)
    store.work.recruitment = recruiting
    install_hosts(app, recruiting)

    async def handle(request):
        headers = request.headers.getall("Authorization", [])
        check(len(headers) == 1 and headers[0][:7].lower() == "bearer ", "INVALID_RUNNER_TOKEN", 401)
        check("X-Chat-Actor" not in request.headers, "ACTOR_OVERRIDE_FORBIDDEN", 403)
        token = headers[0][7:]
        api.identify(token)
        write = request.method == "POST"
        if write:
            check(not request.query)
            check(request.content_type == "application/json", "INVALID_CONTENT_TYPE", 415)
            try:
                body = await request.json()
            except (ValueError, UnicodeError, RecursionError):
                raise ApiError(400, "INVALID_JSON") from None
            check(isinstance(body, dict))
        with store.transaction(write):
            if write:
                milestones.sweep()
            grant = api.identify(token)
            # Every runner action passes this gate before it can claim, retry, read, write,
            # use file tools or recruit. It denies a manual room token after leave/ban.
            api.authorize(grant)
            work = request.match_info.get("execution")
            if not write:
                result = api.context(grant, work, request.query)
                choices = recruiting.choices(grant, result["room"]["id"])
                if choices:
                    result["recruitTemplates"] = choices
            elif work is None:
                result = api.claim(grant, body)
            elif request.match_info.route.name == "project-file-tool":
                result = delivery.actions(grant, work, body)
            elif request.match_info.route.name in ("recruit-companions","release-companions"):
                result = recruiting.recruit(grant, work, body, remove=request.match_info.route.name=="release-companions")
            else:
                result = api.update(grant, work, body)
        return web.json_response(result, headers={"Cache-Control":"no-store"})

    app.router.add_post(RUNNER_ROUTE + "/claim", handle)
    app.router.add_get(RUNNER_ROUTE + "/executions/{execution}/context", handle, allow_head=False)
    app.router.add_post(RUNNER_ROUTE + "/executions/{execution}", handle)
    app.router.add_post(RUNNER_ROUTE + "/executions/{execution}/files", handle, name="project-file-tool")
    app.router.add_post(RUNNER_ROUTE + "/executions/{execution}/recruit", handle, name="recruit-companions")
    app.router.add_post(RUNNER_ROUTE + "/executions/{execution}/release-roles", handle, name="release-companions")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    commands = parser.add_subparsers(dest="action", required=True)
    grant = commands.add_parser("grant")
    grant.add_argument("project")
    grant.add_argument("bot")
    grant.add_argument("--days", type=int, default=7)
    grant.add_argument("--room", help="Optional project room; the grant then sees only its work")
    grant.add_argument("--token-file", type=Path, required=True)
    revoke = commands.add_parser("revoke")
    revoke.add_argument("project")
    revoke.add_argument("grant")
    listing = commands.add_parser("list")
    listing.add_argument("project")
    listing.add_argument("--bot", help="Only grants for this partner")
    listing.add_argument("--room", help="Only grants selected to this room")
    listing.add_argument("--include-revoked", action="store_true",
                         help="Include revoked grants (rotation audit)")
    show = commands.add_parser("show")
    show.add_argument("project")
    show.add_argument("grant")
    args = parser.parse_args()
    os.umask(0o077)
    if not args.db.is_file():
        parser.exit(1, "Project database does not exist\n")
    store = Store(args.db)
    created = False
    try:
        from supervisor import Supervisor
        Supervisor(store)
        api = RunnerAPI(store)
        with store.transaction(args.action in ("grant", "revoke")):
            if args.action == "grant":
                result, secret = api.grant(args.project, args.bot, args.days, room=args.room)
                with args.token_file.open("x", encoding="ascii") as output:
                    created = True
                    output.write(secret + "\n")
            elif args.action == "list":
                result = api.list_grants(
                    args.project, bot=args.bot, room=args.room,
                    include_revoked=args.include_revoked,
                )
            elif args.action == "show":
                result = api.show_grant(args.project, args.grant)
            else:
                result = api.revoke(args.project, args.grant)
    except (ApiError,OSError,sqlite3.Error) as error:
        if created:
            args.token_file.unlink(missing_ok=True)
        parser.exit(1, "Runner administration failed: " + (error.code if isinstance(error,ApiError)
                    else type(error).__name__) + "\n")
    finally:
        store.db.close()
    print(json.dumps(result))


if __name__ == "__main__":
    main()
