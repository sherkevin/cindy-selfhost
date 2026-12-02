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
  label TEXT NOT NULL, secret TEXT UNIQUE, slots INTEGER NOT NULL, expires INTEGER NOT NULL, last_seen INTEGER,
  offers TEXT, capabilities TEXT, UNIQUE(project,label));
CREATE TABLE IF NOT EXISTS recruit_templates(project TEXT NOT NULL REFERENCES control_projects(id), key TEXT NOT NULL,
  role TEXT NOT NULL, host TEXT NOT NULL REFERENCES recruit_hosts(id), harness TEXT NOT NULL,
  bot TEXT UNIQUE REFERENCES actors(id), enabled INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(project,key), UNIQUE(project,role));
CREATE TABLE IF NOT EXISTS recruit_host_events(id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES control_projects(id),
  template TEXT NOT NULL, from_host TEXT, to_host TEXT NOT NULL, created TEXT NOT NULL, operation TEXT, operator TEXT);
CREATE TABLE IF NOT EXISTS recruit_handover_receipts(project TEXT NOT NULL, key TEXT NOT NULL, operation TEXT NOT NULL,
  fingerprint TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(project,key,operation));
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
OBSERVED_SECONDS = 90


def role_key(value):
    check(isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", value), "INVALID_TEMPLATE")
    return value


class Recruitment:
    def __init__(self, store, runners, *, initialize=True):
        self.store, self.runners, self.db = store, runners, store.db
        if initialize:
            self.db.executescript(SCHEMA)
        # Databases created before host observation tracking need the nullable columns in place.
        if self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='recruit_hosts'"
        ).fetchone():
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(recruit_hosts)")}
            if "last_seen" not in columns:
                self.db.execute("ALTER TABLE recruit_hosts ADD COLUMN last_seen INTEGER")
            if "capabilities" not in columns:
                self.db.execute("ALTER TABLE recruit_hosts ADD COLUMN capabilities TEXT")
            if "offers" not in columns:
                self.db.execute("ALTER TABLE recruit_hosts ADD COLUMN offers TEXT")
        if self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='recruit_host_events'"
        ).fetchone():
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(recruit_host_events)")}
            if "operator" not in columns:
                self.db.execute("ALTER TABLE recruit_host_events ADD COLUMN operator TEXT")
            if "operation" not in columns:
                self.db.execute("ALTER TABLE recruit_host_events ADD COLUMN operation TEXT")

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
            "INSERT INTO recruit_hosts(id,project,label,secret,slots,expires) VALUES(?,?,?,?,?,?)",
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

    def preflight_handover(self, project, key, new_host, expected_host=None):
        """Check whether an explicitly approved standby can take one role, without moving it."""
        self._project(project)
        template = self.db.execute(
            "SELECT * FROM recruit_templates WHERE project=? AND key=?", (project, key)
        ).fetchone()
        check(template, "TEMPLATE_NOT_FOUND", 404)
        check(isinstance(new_host, str) and 0 < len(new_host) <= 100, "INVALID_PARAMS", 400)
        host = self.db.execute(
            "SELECT * FROM recruit_hosts WHERE id=? AND project=?", (new_host, project)
        ).fetchone()
        check(host, "HOST_NOT_IN_PROJECT", 403)
        view = self._host_view(host, project, int(time.time()))
        now = int(time.time())
        counts = self.db.execute(
            """SELECT COUNT(*) AS used, COUNT(CASE WHEN s.bot=? AND s.host<>? THEN 1 END) AS retiring
               FROM recruit_slots s JOIN recruit_hosts h ON h.id=s.host
               WHERE h.project=? AND s.released=0 AND s.expires>?""",
            (template["bot"], new_host, project, now),
        ).fetchone()
        project_slots = self.db.execute("SELECT slots FROM recruit_limits WHERE project=?", (project,)).fetchone()[0]
        project_free = max(0, project_slots - counts["used"])
        reason = None
        if expected_host is not None and expected_host != template["host"]:
            reason = "SOURCE_HOST_CHANGED"
        elif view["credential"] != "active":
            reason = "HOST_NOT_IN_PROJECT"
        elif view["reportState"] == "missing":
            reason = "STANDBY_REPORT_MISSING"
        elif view["reportState"] == "stale":
            reason = "STANDBY_REPORT_STALE"
        elif view["reportedTemplates"].get(key) != {"role": template["role"], "harness": template["harness"]}:
            reason = "STANDBY_CAPABILITY_UNVERIFIED"
        elif view["available"] <= 0:
            reason = "HOST_AT_CAPACITY"
        elif project_free + counts["retiring"] == 0:
            reason = "PROJECT_AT_CAPACITY"
        return {
            "currentHostId": template["host"],
            "projectSlots": project_slots, "projectUsed": counts["used"], "projectFree": project_free,
            "retiringForMove": counts["retiring"],
            "projectId": project,
            "key": key,
            "role": template["role"],
            "harness": template["harness"],
            "hostId": view["hostId"],
            "hostLabel": view["label"],
            "credential": view["credential"],
            "observed": view["observed"],
            "reportState": view["reportState"],
            "lastSeen": view["lastSeen"],
            "reportedTemplates": view["reportedTemplates"],
            "reportedMaxWorkers": view["reportedMaxWorkers"],
            "reportedBusy": view["reportedBusy"],
            "available": view["available"],
            "offeredTemplates": view["offeredTemplates"],
            "used": view["used"],
            "free": view["free"],
            "ready": reason is None,
            "reason": reason,
        }

    def _remember_handover(self, project, key, operation, fingerprint, result):
        self.db.execute(
            """INSERT OR REPLACE INTO recruit_handover_receipts(project,key,operation,fingerprint,result)
                VALUES(?,?,?,?,?)""",
            (project, key, operation, fingerprint, encode(result)),
        )

    def assign_host(self, project, key, new_host, *, operation=None, operator=None, expected_host=None):
        """Move one template to an approved standby, with operation-level retry semantics."""
        self._project(project)
        template = self.db.execute(
            "SELECT * FROM recruit_templates WHERE project=? AND key=?", (project, key)
        ).fetchone()
        check(template, "TEMPLATE_NOT_FOUND", 404)
        check(isinstance(new_host, str) and 0 < len(new_host) <= 100, "INVALID_PARAMS", 400)
        # A legacy CLI call without an operation ID derives one from the target, so replaying
        # the same move is idempotent; a genuinely new move must name a new operation.
        legacy = operation is None
        if legacy:
            operation = "assign-host:" + project + ":" + key + ":" + new_host
        check(isinstance(operation, str) and 0 < len(operation) <= 200, "INVALID_PARAMS", 400)
        request = [project, key, new_host]
        if expected_host is not None:
            request.append(expected_host)
        fingerprint = digest(encode(request))
        prior = self.db.execute(
            "SELECT fingerprint,result FROM recruit_handover_receipts WHERE project=? AND key=? AND operation=?",
            (project, key, operation),
        ).fetchone()
        if prior:
            check(prior["fingerprint"] == fingerprint, "OPERATION_CONFLICT", 409)
            result = json.loads(prior["result"])
            # The handover already happened; a replay changes nothing, including a later disable.
            result.update(changed=False, replayed=True, retiredSlots=0, expiredWork=0)
            return result
        if legacy:
            # Pre-receipt versions persisted completed moves but had no request IDs.
            # An old CLI delivery to the same target must preserve subsequent moves.
            old = self.db.execute(
                """SELECT id,from_host FROM recruit_host_events WHERE project=? AND template=? AND to_host=?
                   AND operation IS NULL ORDER BY rowid DESC LIMIT 1""", (project, key, new_host)
            ).fetchone()
            if old:
                return {"projectId": project, "key": key, "fromHost": old["from_host"], "toHost": new_host,
                        "changed": False, "replayed": True, "retiredSlots": 0, "expiredWork": 0,
                        "eventId": old["id"], "operation": operation}
        preflight = self.preflight_handover(project, key, new_host, expected_host)
        check(
            preflight["ready"],
            preflight["reason"],
            403 if preflight["reason"] == "HOST_NOT_IN_PROJECT" else 409,
        )
        from_host = template["host"]
        if from_host == new_host and template["enabled"]:
            # Retrying the same handover is a no-op; the operator still gets the current scope.
            result = {
                "projectId": project,
                "key": key,
                "fromHost": from_host,
                "toHost": new_host,
                "changed": False,
                "replayed": False,
                "retiredSlots": 0,
                "expiredWork": 0,
                "eventId": None,
                "operation": operation,
            }
            self._remember_handover(project, key, operation, fingerprint, result)
            return result
        retired = expired = 0
        if template["bot"]:
            for old in list(
                self.db.execute("SELECT * FROM recruit_slots WHERE bot=? AND released=0", (template["bot"],))
            ):
                self._retire(old)
                retired += 1
                expired += self.db.execute(
                    """UPDATE group_work SET expires=0 WHERE status='running' AND id IN
                    (SELECT work FROM runner_leases WHERE grant_id=?)""",
                    (old["grant_id"],),
                ).rowcount
            self.db.execute("INSERT OR IGNORE INTO control_bots VALUES(?,?)", (project, template["bot"]))
        self.db.execute(
            "UPDATE recruit_templates SET host=?,enabled=1 WHERE project=? AND key=?",
            (new_host, project, key),
        )
        event = uid()
        self.db.execute(
            """INSERT INTO recruit_host_events(id,project,template,from_host,to_host,created,operation,operator)
               VALUES(?,?,?,?,?,?,?,?)""",
            (event, project, key, from_host, new_host, int(time.time()), operation, operator),
        )
        result = {
            "projectId": project,
            "key": key,
            "fromHost": from_host,
            "toHost": new_host,
            "changed": True,
            "replayed": False,
            "retiredSlots": retired,
            "expiredWork": expired,
            "eventId": event,
            "operation": operation,
        }
        self._remember_handover(project, key, operation, fingerprint, result)
        return result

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

    def _project(self, project):
        check(
            self.db.execute("SELECT 1 FROM control_projects WHERE id=?", (project,)).fetchone(),
            "PROJECT_NOT_FOUND",
            404,
        )

    def _host_view(self, host, project, now):
        """Evidence for one registered host: capacity, last acquire and credential state."""
        leases = {row[0] for row in self.db.execute(
            "SELECT id FROM recruit_slots WHERE host=? AND released=0 AND expires>?", (host["id"], now)
        )}
        used = len(leases)
        templates = [
            row[0]
            for row in self.db.execute(
                "SELECT key FROM recruit_templates WHERE host=? AND project=? ORDER BY key",
                (host["id"], project),
            )
        ]
        credential = (
            "revoked" if host["secret"] is None
            else ("expired" if host["expires"] <= now else "active")
        )
        # What the computer last said it can run is distinct from what the project assigned.
        offered = json.loads(host["offers"]) if host["offers"] else None
        report = json.loads(host["capabilities"]) if host["capabilities"] else None
        seen = host["last_seen"]
        fresh = seen is not None and 0 <= now - seen <= OBSERVED_SECONDS
        if seen is None:
            state = "missing"
        elif not fresh:
            state = "stale"
        else:
            state = "current" if report else "legacy"
        available = None
        if fresh and report:
            available = max(0, min(host["slots"], report["maxWorkers"]) - len(leases.union(report["activeSlots"])))
        return {
            "hostId": host["id"],
            "label": host["label"],
            "credential": credential,
            "expiresAt": host["expires"],
            "slots": host["slots"],
            "used": used,
            "free": max(host["slots"] - used, 0),
            "lastSeen": host["last_seen"],
            # A recent acquire is evidence the host is polling; a free slot alone is not.
            "observed": fresh,
            "reportState": state,
            "reportedTemplates": report["templates"] if report else {},
            "reportedMaxWorkers": report["maxWorkers"] if report else None,
            "reportedBusy": len(report["activeSlots"]) if report else None,
            "available": available,
            "offeredTemplates": offered,
            "templates": templates,
        }

    def hosts(self, project):
        """Registered hosts and observable capacity, never a credential or an online claim."""
        self._project(project)
        now = int(time.time())
        return {
            "items": [
                self._host_view(host, project, now)
                for host in self.db.execute(
                    "SELECT * FROM recruit_hosts WHERE project=? ORDER BY label,id", (project,)
                )
            ]
        }

    def host(self, project, host_id):
        check(isinstance(host_id, str) and 0 < len(host_id) <= 100, "INVALID_PARAMS", 400)
        self._project(project)
        now = int(time.time())
        for host in self.db.execute(
            "SELECT * FROM recruit_hosts WHERE project=? AND id=?", (project, host_id)
        ):
            return self._host_view(host, project, now)
        check(False, "HOST_NOT_FOUND", 404)

    def _template_view(self, row, now):
        rooms, running, occupied = [], 0, 0
        if row["bot"]:
            rooms = [
                result[0]
                for result in self.db.execute(
                    "SELECT DISTINCT room FROM recruit_slots WHERE bot=? AND released=0 AND expires>?",
                    (row["bot"], now),
                )
            ]
            occupied = self.db.execute(
                "SELECT COUNT(*) FROM recruit_slots WHERE bot=? AND released=0 AND expires>?",
                (row["bot"], now),
            ).fetchone()[0]
            running = self.db.execute(
                """SELECT COUNT(*) FROM group_work w JOIN runner_leases l ON l.work=w.id
                    JOIN recruit_slots s ON s.grant_id=l.grant_id
                    WHERE s.bot=? AND w.status='running' AND w.expires>?""",
                (row["bot"], now),
            ).fetchone()[0]
        credential = (
            "revoked" if row["host_secret"] is None
            else ("expired" if row["host_expires"] <= now else "active")
        )
        return {
            "key": row["key"],
            "role": row["role"],
            "hostId": row["host"],
            "hostLabel": row["host_label"],
            "hostCredential": credential,
            "harness": row["harness"],
            "botId": row["bot"],
            "enabled": bool(row["enabled"]),
            "rooms": rooms,
            "occupied": occupied,
            "running": running,
        }

    def templates(self, project, host=None):
        """Template assignment and current occupancy for one project, optionally one host."""
        self._project(project)
        if host is not None:
            check(isinstance(host, str) and 0 < len(host) <= 100, "INVALID_PARAMS", 400)
        now = int(time.time())
        sql = """SELECT t.*, h.label AS host_label, h.secret AS host_secret, h.expires AS host_expires
            FROM recruit_templates t JOIN recruit_hosts h ON h.id=t.host
            WHERE t.project=?"""
        args = [project]
        if host is not None:
            sql += " AND t.host=?"
            args.append(host)
        sql += " ORDER BY t.key"
        return {"items": [self._template_view(row, now) for row in self.db.execute(sql, args)]}

    def template(self, project, key):
        check(isinstance(key, str) and 0 < len(key) <= 100, "INVALID_PARAMS", 400)
        self._project(project)
        now = int(time.time())
        row = self.db.execute(
            """SELECT t.*, h.label AS host_label, h.secret AS host_secret, h.expires AS host_expires
                FROM recruit_templates t JOIN recruit_hosts h ON h.id=t.host
                WHERE t.project=? AND t.key=?""",
            (project, key),
        ).fetchone()
        check(row, "TEMPLATE_NOT_FOUND", 404)
        return self._template_view(row, now)

    def host_events(self, project, key=None):
        """Recorded handovers in insertion order."""
        self._project(project)
        if key is not None:
            check(isinstance(key, str) and 0 < len(key) <= 100, "INVALID_PARAMS", 400)
        sql = "SELECT * FROM recruit_host_events WHERE project=?"
        args = [project]
        if key is not None:
            sql += " AND template=?"
            args.append(key)
        sql += " ORDER BY rowid"
        return {
            "items": [
                {
                    "eventId": row["id"],
                    "key": row["template"],
                    "fromHost": row["from_host"],
                    "toHost": row["to_host"],
                    "operation": row["operation"],
                    "operator": row["operator"],
                    "createdAt": row["created"],
                }
                for row in self.db.execute(sql, args)
            ]
        }

    @staticmethod
    def slot_key(host_token, slot):
        return "rnr_" + hmac.new(host_token.encode(), ("slot:" + slot).encode(), hashlib.sha256).hexdigest()

    def acquire(self, host, host_token, body):
        check(set(body) in ({"operationId", "workerId"}, {"operationId", "workerId", "templateKeys"},
                            {"operationId", "workerId", "templateKeys", "capabilities"}))
        op, worker = string(body["operationId"], 200), string(body["workerId"], 100)
        keys = body.get("templateKeys")
        if keys is not None:
            check(isinstance(keys, list) and len(keys) <= 64, "INVALID_TEMPLATE_LIST")
            keys = sorted({role_key(k) for k in keys})
        report = body.get("capabilities")
        if "capabilities" in body:
            check(isinstance(report, dict) and set(report) == {"maxWorkers", "activeSlots", "templates"}, "INVALID_HOST_REPORT")
            limit, active, templates = report["maxWorkers"], report["activeSlots"], report["templates"]
            check(type(limit) is int and 1 <= limit <= 16 and isinstance(active, list) and len(active) <= limit
                  and all(isinstance(slot, str) and 0 < len(slot) <= 100 for slot in active)
                  and len(set(active)) == len(active), "INVALID_HOST_REPORT")
            check(isinstance(templates, dict) and set(templates) == set(keys or []), "INVALID_HOST_REPORT")
            for entry in templates.values():
                check(isinstance(entry, dict) and set(entry) == {"role", "harness"}
                      and isinstance(entry["role"], str) and 0 < len(entry["role"]) <= 100
                      and entry["harness"] in ("claude", "codex"), "INVALID_HOST_REPORT")
        offers = encode(keys)
        now = int(time.time())
        # An acquire is the operator-visible evidence that this host is reachable and polling,
        # and it names the local templates the host is offering to run.
        self.db.execute(
            "UPDATE recruit_hosts SET last_seen=?, offers=?, capabilities=? WHERE id=?",
            (now, offers, encode(report) if report is not None else None, host["id"]),
        )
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
        if report:
            occupied = {row[0] for row in self.db.execute(
                "SELECT id FROM recruit_slots WHERE host=? AND released=0 AND expires>?", (host["id"], now)
            )}.union(report["activeSlots"])
            if len(occupied) >= min(host["slots"], report["maxWorkers"]):
                return {"assignment": None}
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
            if report and report["templates"][t["key"]] != {"role": t["role"], "harness": t["harness"]}:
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
