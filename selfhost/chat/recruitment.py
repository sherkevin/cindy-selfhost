"""Project-owned, text-only role templates. Mutations run inside the caller's SQLite transaction."""

import hashlib
import hmac
import json
import re
import secrets
import time

from store import check, digest, encode, string, uid

SCHEMA = """
CREATE TABLE IF NOT EXISTS recruit_limits(project TEXT PRIMARY KEY REFERENCES control_projects(id), slots INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS recruit_hosts(id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES control_projects(id),
  label TEXT NOT NULL, secret TEXT UNIQUE, slots INTEGER NOT NULL, expires INTEGER NOT NULL, UNIQUE(project,label));
CREATE TABLE IF NOT EXISTS recruit_templates(project TEXT NOT NULL REFERENCES control_projects(id), key TEXT NOT NULL,
  role TEXT NOT NULL, host TEXT NOT NULL REFERENCES recruit_hosts(id), harness TEXT NOT NULL,
  bot TEXT UNIQUE REFERENCES actors(id), enabled INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(project,key), UNIQUE(project,role));
CREATE TABLE IF NOT EXISTS recruit_receipts(grant_id TEXT NOT NULL, op TEXT NOT NULL, payload TEXT NOT NULL,
  PRIMARY KEY(grant_id,op));
CREATE TABLE IF NOT EXISTS recruit_slots(id TEXT PRIMARY KEY, host TEXT NOT NULL REFERENCES recruit_hosts(id),
  bot TEXT NOT NULL REFERENCES actors(id), room TEXT NOT NULL REFERENCES control_rooms(room),
  grant_id TEXT NOT NULL REFERENCES runner_grants(id), op TEXT NOT NULL,
  worker TEXT NOT NULL, offers TEXT NOT NULL, expires INTEGER NOT NULL, released INTEGER NOT NULL DEFAULT 0, UNIQUE(host,op));
CREATE INDEX IF NOT EXISTS recruit_capacity ON recruit_slots(host,released,expires);
CREATE UNIQUE INDEX IF NOT EXISTS recruit_grant ON recruit_slots(grant_id);
CREATE TRIGGER IF NOT EXISTS retire_removed_recruit AFTER DELETE ON members BEGIN
  UPDATE runner_grants SET token_hash=NULL WHERE id IN (
    SELECT grant_id FROM recruit_slots WHERE bot=OLD.actor AND room=OLD.room AND released=0
  );
  UPDATE recruit_slots SET released=1 WHERE bot=OLD.actor AND room=OLD.room AND released=0;
END;
"""
TTL = 180


def role_key(value):
    check(isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", value), "INVALID_TEMPLATE")
    return value


class Recruitment:
    def __init__(self, store, runners, *, initialize=True):
        self.store, self.runners, self.db = store, runners, store.db
        if initialize:
            self.db.executescript(SCHEMA)

    def limit(self, project, slots):
        check(
            self.db.execute("SELECT 1 FROM control_projects WHERE id=?", (project,)).fetchone(),
            "PROJECT_NOT_FOUND",
            404,
        )
        check(type(slots) is int and 1 <= slots <= 32, "INVALID_SLOT_LIMIT")
        self.db.execute(
            "INSERT INTO recruit_limits VALUES(?,?) ON CONFLICT(project) DO UPDATE SET slots=excluded.slots",
            (project, slots),
        )

    def add_host(self, project, label, slots, days=7):
        check(
            self.db.execute("SELECT 1 FROM recruit_limits WHERE project=?", (project,)).fetchone(),
            "SET_PROJECT_LIMIT_FIRST",
        )
        check(type(slots) is int and 1 <= slots <= 16 and type(days) is int and 1 <= days <= 90)
        label = string(label, 64, True)
        check(
            not self.db.execute(
                "SELECT 1 FROM recruit_hosts WHERE project=? AND label=?", (project, label)
            ).fetchone(),
            "HOST_EXISTS",
            409,
        )
        host, key = uid(), "hst_" + secrets.token_urlsafe(48)
        self.db.execute(
            "INSERT INTO recruit_hosts VALUES(?,?,?,?,?,?)",
            (host, project, label, digest(key), slots, int(time.time()) + days * 86400),
        )
        return host, key

    def add_template(self, project, key, role, host, harness):
        key, role = role_key(key), string(role, 100, True)
        check(harness in ("claude", "codex"), "UNSUPPORTED_HARNESS")
        check(
            self.db.execute(
                "SELECT 1 FROM recruit_hosts WHERE id=? AND project=? AND secret IS NOT NULL", (host, project)
            ).fetchone(),
            "HOST_NOT_IN_PROJECT",
            403,
        )
        check(
            not self.db.execute(
                "SELECT 1 FROM recruit_templates WHERE project=? AND (key=? OR role=?)", (project, key, role)
            ).fetchone(),
            "TEMPLATE_EXISTS",
            409,
        )
        check(
            not self.db.execute(
                "SELECT 1 FROM actors a JOIN control_bots b ON b.bot=a.id WHERE b.project=? AND a.name=?",
                (project, role),
            ).fetchone(),
            "ROLE_NAME_IN_USE",
            409,
        )
        self.db.execute(
            "INSERT INTO recruit_templates(project,key,role,host,harness) VALUES(?,?,?,?,?)",
            (project, key, role, host, harness),
        )

    def host_identity(self, token):
        check(
            isinstance(token, str) and token.startswith("hst_") and len(token) <= 128,
            "INVALID_HOST_TOKEN",
            401,
        )
        row = self.db.execute(
            "SELECT * FROM recruit_hosts WHERE secret=? AND expires>?", (digest(token), int(time.time()))
        ).fetchone()
        check(row, "INVALID_HOST_TOKEN", 401)
        return row

    def choices(self, grant, room):
        leader = self.db.execute(
            "SELECT 1 FROM control_rooms WHERE room=? AND project=? AND leader=?",
            (room, grant["project"], grant["bot"]),
        ).fetchone()
        if not leader:
            return []
        rows = self.db.execute(
            """SELECT t.key,t.role,EXISTS(SELECT 1 FROM members m WHERE m.actor=t.bot AND m.room=?) AS joined
            FROM recruit_templates t JOIN recruit_hosts h ON h.id=t.host
            WHERE t.project=? AND t.enabled=1 AND h.secret IS NOT NULL AND h.expires>? ORDER BY t.key""",
            (room, grant["project"], int(time.time())),
        )
        return [{"key": r["key"], "role": r["role"], "joined": bool(r["joined"])} for r in rows]

    def recruit(self, grant, work, body, *, remove=False):
        check(set(body) == {"operationId", "executorId", "epoch", "templateKeys", "text"})
        op = string(body["operationId"], 200)
        executor = string(body["executorId"], 256)
        text = string(body["text"], 16000, True)
        keys = body["templateKeys"]
        check(isinstance(keys, list) and 1 <= len(keys) <= 4, "INVALID_TEMPLATE_LIST")
        keys = [role_key(k) for k in keys]
        check(len(set(keys)) == len(keys), "DUPLICATE_TEMPLATE")
        fingerprint = digest(encode(["release-roles" if remove else "recruit", work, body]))
        prior = self.runners.receipt(grant, op, fingerprint)
        row = self.runners.lease(grant, work, executor, body["epoch"], live=not prior)
        room, project = row["room"], grant["project"]
        owner = self.db.execute(
            """SELECT p.owner FROM control_rooms r JOIN control_projects p ON p.id=r.project
            WHERE r.room=? AND r.project=? AND r.leader=?""",
            (room, project, grant["bot"]),
        ).fetchone()
        check(owner, "ROOM_LEADER_REQUIRED", 403)
        if prior:
            receipt = self.db.execute(
                "SELECT payload FROM recruit_receipts WHERE grant_id=? AND op=?", (grant["id"], op)
            ).fetchone()
            check(receipt, "OPERATION_CONFLICT", 409)
            return json.loads(receipt["payload"])
        roles = []
        if remove:
            for key in keys:
                template = self.db.execute(
                    """SELECT t.* FROM recruit_templates t JOIN members m ON m.actor=t.bot
                    WHERE t.project=? AND t.key=? AND m.room=?""",
                    (project, key, room),
                ).fetchone()
                check(template and template["bot"] != grant["bot"], "RECRUITED_ROLE_NOT_IN_ROOM", 404)
                roles.append({"key": key, "role": template["role"], "actorId": template["bot"]})
            self.store.work.update(
                room,
                grant["bot"],
                work,
                {
                    "epoch": row["epoch"],
                    "executorId": row["nonce"],
                    "action": "complete",
                    "content": [{"type": "text", "text": text}],
                    "mentions": [],
                },
            )
            for role in roles:
                self.store.change_member(
                    room,
                    owner["owner"],
                    owner["owner"],
                    "owner",
                    {"action": "remove", "actorId": role["actorId"]},
                )
            result = {"removed": roles}
            self.runners.remember(grant, op, fingerprint, work, row["epoch"])
            self.db.execute("INSERT INTO recruit_receipts VALUES(?,?,?)", (grant["id"], op, encode(result)))
            return result
        for key in keys:
            template = self.db.execute(
                """SELECT t.* FROM recruit_templates t JOIN recruit_hosts h ON h.id=t.host
                WHERE t.project=? AND t.key=? AND t.enabled=1 AND h.secret IS NOT NULL AND h.expires>?""",
                (project, key, int(time.time())),
            ).fetchone()
            check(template, "TEMPLATE_UNAVAILABLE", 403)
            bot = template["bot"]
            if not bot:
                collision = self.db.execute(
                    """SELECT 1 FROM control_bots c JOIN actors a ON a.id=c.bot
                    WHERE c.project=? AND a.name=?""",
                    (project, template["role"]),
                ).fetchone()
                check(not collision, "ROLE_NAME_IN_USE", 409)
                bot = self.store.register_bot(
                    owner["owner"],
                    {"kind": "bot", "externalId": "recruited-" + uid(), "name": template["role"]},
                )["id"]
                self.db.execute(
                    "UPDATE recruit_templates SET bot=? WHERE project=? AND key=?", (bot, project, key)
                )
                self.db.execute("INSERT INTO control_bots VALUES(?,?)", (project, bot))
            existing = self.db.execute(
                "SELECT 1 FROM members WHERE actor=? AND room=?", (bot, room)
            ).fetchone()
            if not existing:
                self.store.change_member(
                    room, owner["owner"], owner["owner"], "owner", {"action": "invite", "actorId": bot}
                )
            roles.append({"key": key, "role": template["role"], "actorId": bot, "joined": not bool(existing)})
        actors = [r["actorId"] for r in roles]
        self.store.work.update(
            room,
            grant["bot"],
            work,
            {
                "epoch": row["epoch"],
                "executorId": row["nonce"],
                "action": "complete",
                "content": [{"type": "text", "text": text}],
                "mentions": actors,
            },
        )
        message = self.db.execute(
            "SELECT id FROM messages WHERE room=? ORDER BY seq DESC LIMIT 1", (room,)
        ).fetchone()
        queued = {
            r["bot"] for r in self.db.execute("SELECT bot FROM group_work WHERE source=?", (message["id"],))
        }
        check(queued == set(actors), "HANDOFF_BUDGET_EXHAUSTED", 409)
        result = {"roles": roles, "messageId": message["id"]}
        self.runners.remember(grant, op, fingerprint, work, row["epoch"])
        self.db.execute("INSERT INTO recruit_receipts VALUES(?,?,?)", (grant["id"], op, encode(result)))
        return result

    def _retire(self, slot):
        self.db.execute("UPDATE recruit_slots SET released=1 WHERE id=?", (slot["id"],))
        self.db.execute("UPDATE runner_grants SET token_hash=NULL WHERE id=?", (slot["grant_id"],))

    def retire_room(self, room):
        for slot in self.db.execute("SELECT * FROM recruit_slots WHERE room=? AND released=0", (room,)).fetchall():
            self._retire(slot)

    def assign_host(self, project, key, new_host):
        template = self.db.execute(
            "SELECT * FROM recruit_templates WHERE project=? AND key=?", (project, key)
        ).fetchone()
        check(template, "TEMPLATE_NOT_FOUND", 404)
        check(
            self.db.execute(
                "SELECT 1 FROM recruit_hosts WHERE id=? AND project=? AND secret IS NOT NULL AND expires>?",
                (new_host, project, int(time.time())),
            ).fetchone(),
            "HOST_NOT_IN_PROJECT",
            403,
        )
        if template["host"] == new_host and template["enabled"]:
            return
        if template["bot"]:
            for old in list(
                self.db.execute("SELECT * FROM recruit_slots WHERE bot=? AND released=0", (template["bot"],))
            ):
                self._retire(old)
                self.db.execute(
                    """UPDATE group_work SET expires=0 WHERE status='running' AND id IN
                    (SELECT work FROM runner_leases WHERE grant_id=?)""",
                    (old["grant_id"],),
                )
            self.db.execute("INSERT OR IGNORE INTO control_bots VALUES(?,?)", (project, template["bot"]))
        self.db.execute(
            "UPDATE recruit_templates SET host=?,enabled=1 WHERE project=? AND key=?",
            (new_host, project, key),
        )

    def revoke(self, project, *, host=None, key=None):
        if host:
            row = self.db.execute(
                "SELECT * FROM recruit_hosts WHERE id=? AND project=?", (host, project)
            ).fetchone()
            check(row, "HOST_NOT_FOUND", 404)
            self.db.execute("UPDATE recruit_hosts SET secret=NULL WHERE id=?", (host,))
            templates = list(
                self.db.execute("SELECT * FROM recruit_templates WHERE host=? AND project=?", (host, project))
            )
        else:
            row = self.db.execute(
                "SELECT * FROM recruit_templates WHERE key=? AND project=?", (key, project)
            ).fetchone()
            check(row, "TEMPLATE_NOT_FOUND", 404)
            templates = [row]
        owner = self.db.execute("SELECT owner FROM control_projects WHERE id=?", (project,)).fetchone()[
            "owner"
        ]
        for t in templates:
            self.db.execute(
                "UPDATE recruit_templates SET enabled=0 WHERE project=? AND key=?", (project, t["key"])
            )
            if not t["bot"]:
                continue
            for s in list(
                self.db.execute("SELECT * FROM recruit_slots WHERE bot=? AND released=0", (t["bot"],))
            ):
                self._retire(s)
            for r in list(
                self.db.execute(
                    """SELECT r.room FROM control_rooms r JOIN members m ON m.room=r.room
                          WHERE r.project=? AND m.actor=?""",
                    (project, t["bot"]),
                )
            ):
                self.store.change_member(
                    r["room"], owner, owner, "owner", {"action": "remove", "actorId": t["bot"]}
                )
            self.db.execute("DELETE FROM control_bots WHERE project=? AND bot=?", (project, t["bot"]))

    @staticmethod
    def slot_key(host_token, slot):
        return "rnr_" + hmac.new(host_token.encode(), ("slot:" + slot).encode(), hashlib.sha256).hexdigest()

    def acquire(self, host, host_token, body):
        check(set(body) in ({"operationId", "workerId"}, {"operationId", "workerId", "templateKeys"}))
        op, worker = string(body["operationId"], 200), string(body["workerId"], 100)
        keys = body.get("templateKeys")
        if keys is not None:
            check(isinstance(keys, list) and len(keys) <= 64, "INVALID_TEMPLATE_LIST")
            keys = sorted({role_key(k) for k in keys})
        offers = encode(keys)
        now = int(time.time())
        for stale in list(
            self.db.execute(
                "SELECT * FROM recruit_slots WHERE host=? AND released=0 AND expires<=?", (host["id"], now)
            )
        ):
            self._retire(stale)
        prior = self.db.execute(
            "SELECT * FROM recruit_slots WHERE host=? AND op=?", (host["id"], op)
        ).fetchone()
        if prior:
            check(prior["worker"] == worker and prior["offers"] == offers, "OPERATION_CONFLICT", 409)
            check(not prior["released"] and prior["expires"] > now, "SLOT_EXPIRED", 409)
            template = self.db.execute(
                "SELECT * FROM recruit_templates WHERE host=? AND bot=? AND enabled=1",
                (host["id"], prior["bot"]),
            ).fetchone()
            check(template, "TEMPLATE_UNAVAILABLE", 403)
            return self.envelope(prior, template, host_token)
        slots = self.db.execute(
            """SELECT COUNT(*) AS project_count,COALESCE(SUM(s.host=?),0) AS host_count
            FROM recruit_slots s JOIN recruit_hosts h ON h.id=s.host WHERE h.project=? AND s.expires>? AND s.released=0""",
            (host["id"], host["project"], now),
        ).fetchone()
        project_limit = self.db.execute(
            "SELECT slots FROM recruit_limits WHERE project=?", (host["project"],)
        ).fetchone()[0]
        if slots["project_count"] >= project_limit or slots["host_count"] >= host["slots"]:
            return {"assignment": None}
        templates = self.db.execute(
            """SELECT t.* FROM recruit_templates t WHERE t.host=? AND t.enabled=1 AND t.bot IS NOT NULL
            AND NOT EXISTS (SELECT 1 FROM recruit_slots s WHERE s.bot=t.bot AND s.released=0 AND s.expires>?) ORDER BY t.key""",
            (host["id"], now),
        )
        selected = None
        for t in templates:
            if keys is not None and t["key"] not in keys:
                continue
            work = self.store.work.next_job(t["bot"], project=host["project"])
            if work is not None:
                selected = (t, work["room"])
                break
        if selected is None:
            return {"assignment": None}
        template, room = selected
        slot, gid = uid(), uid()
        expires = min(now + TTL, host["expires"])
        secret = self.slot_key(host_token, slot)
        self.db.execute(
            "INSERT INTO runner_grants(id,project,bot,token_hash,expires) VALUES(?,?,?,?,?)",
            (gid, host["project"], template["bot"], digest(secret), expires),
        )
        self.db.execute(
            "INSERT INTO recruit_slots VALUES(?,?,?,?,?,?,?,?,?,0)",
            (slot, host["id"], template["bot"], room, gid, op, worker, offers, expires),
        )
        row = self.db.execute("SELECT * FROM recruit_slots WHERE id=?", (slot,)).fetchone()
        return self.envelope(row, template, host_token)

    def envelope(self, slot, t, token):
        return {
            "assignment": {
                "slotId": slot["id"],
                "templateKey": t["key"],
                "role": t["role"],
                "actorId": t["bot"],
                "harness": t["harness"],
                "roomId": slot["room"],
                "expires": slot["expires"],
                "runnerToken": self.slot_key(token, slot["id"]),
            }
        }

    def slot_update(self, host, slot, body):
        check(set(body) == {"workerId", "action"} and body["action"] in ("renew", "release"))
        row = self.db.execute(
            "SELECT * FROM recruit_slots WHERE id=? AND host=?", (slot, host["id"])
        ).fetchone()
        check(row and row["worker"] == body["workerId"], "SLOT_NOT_FOUND", 404)
        if body["action"] == "release":
            self._retire(row)
            return {}
        now = int(time.time())
        check(not row["released"] and row["expires"] > now, "SLOT_EXPIRED", 409)
        prior = self.db.execute(
            "SELECT 1 FROM runner_grants WHERE id=? AND token_hash IS NOT NULL", (row["grant_id"],)
        ).fetchone()
        check(prior, "SLOT_REVOKED", 403)
        expires = min(now + TTL, host["expires"])
        self.db.execute("UPDATE recruit_slots SET expires=? WHERE id=?", (expires, slot))
        self.db.execute("UPDATE runner_grants SET expires=? WHERE id=?", (expires, row["grant_id"]))
        return {"expires": expires}


def install_hosts(app, api):
    from aiohttp import web
    from store import ApiError

    async def host_request(request):
        headers = request.headers.getall("Authorization", [])
        check(len(headers) == 1 and headers[0][:7].lower() == "bearer ", "INVALID_HOST_TOKEN", 401)
        check(not request.query and "X-Chat-Actor" not in request.headers)
        token = headers[0][7:]
        api.host_identity(token)
        check(request.content_type == "application/json", "INVALID_CONTENT_TYPE", 415)
        try:
            body = await request.json()
        except (ValueError, UnicodeError, RecursionError):
            raise ApiError(400, "INVALID_JSON") from None
        check(isinstance(body, dict))
        with api.store.transaction(True):
            host = api.host_identity(token)
            slot = request.match_info.get("slot")
            result = api.slot_update(host, slot, body) if slot else api.acquire(host, token, body)
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    app.router.add_post("/selfhost/v1/hosts/acquire", host_request)
    app.router.add_post("/selfhost/v1/hosts/slots/{slot}", host_request)
