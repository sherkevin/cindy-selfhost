"""Personal AI proxy replies (个人代答) and the personal mention inbox, one human in one group.

A person binds one of their own companions to a group. When someone mentions that person, the
companion answers in their place: the message is written by the companion and carries the
attribution that says whose stand-in it is. The companion never joins the member list, and the
people asking gain nothing from the person they asked.

The newer stock clients put the settings screen of this feature away; the server still keeps the
configuration, still answers mentions for a client that turned it on, and the mention inbox stays
live for every client.
"""
import json
import re
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from store import ApiError, check, natural

SCHEMA = """
CREATE TABLE IF NOT EXISTS mask_settings (
    room TEXT NOT NULL REFERENCES rooms(id), human TEXT NOT NULL REFERENCES actors(id),
    settings TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>0),
    paused_until TEXT, digest TEXT NOT NULL DEFAULT 'idle', PRIMARY KEY(room,human)
);
CREATE TABLE IF NOT EXISTS mention_reads (
    room TEXT NOT NULL, human TEXT NOT NULL REFERENCES actors(id), message TEXT NOT NULL REFERENCES messages(id),
    PRIMARY KEY(room,human,message)
);
CREATE TABLE IF NOT EXISTS mask_answers (
    room TEXT NOT NULL, source TEXT NOT NULL REFERENCES messages(id), human TEXT NOT NULL REFERENCES actors(id),
    answer TEXT NOT NULL UNIQUE REFERENCES messages(id), PRIMARY KEY(room,source)
);
"""
CLOCK = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
DEFAULTS = {"companionId": None, "enabled": False, "trigger": "manual", "start": "09:00", "end": "18:00",
            "timeZone": "UTC", "resumeMinutes": 30, "collectTodos": False, "digest": "manual"}
FIELDS = set(DEFAULTS) | {"access"}
# Long enough that a pause only ends when the person resumes it themselves.
FOREVER = datetime.max.replace(tzinfo=timezone.utc)


def stamp(moment):
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def window(settings, moment):
    """Whether a scheduled day window covers this moment; a window may cross midnight."""
    local = moment.astimezone(ZoneInfo(settings["timeZone"]))
    start = time(*map(int, settings["start"].split(":")))
    end = time(*map(int, settings["end"].split(":")))
    if start == end:
        return True
    if start < end:
        return start <= local.time() < end
    return local.time() >= start or local.time() < end


def next_start(settings, moment):
    """When the schedule next enters its window, so a pause taken inside one ends with it."""
    zone = ZoneInfo(settings["timeZone"])
    local = moment.astimezone(zone)
    candidate = datetime.combine(local.date(), time(*map(int, settings["start"].split(":"))), tzinfo=zone)
    if candidate <= local:
        candidate += timedelta(days=1)
    return candidate


class PersonalMask:
    def __init__(self, store, clock=None):
        self.store, self.db = store, store.db
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.db.executescript(SCHEMA)
        store.work.mask = self

    # -- reading one person's binding ------------------------------------------------------------
    def row(self, room, human):
        return self.db.execute("SELECT * FROM mask_settings WHERE room=? AND human=?", (room, human)).fetchone()

    def settings(self, room, human):
        row = self.row(room, human)
        return {**DEFAULTS, **json.loads(row["settings"])} if row else dict(DEFAULTS)

    def companion(self, room, human, settings):
        """The bound companion when it still may act for this person."""
        bot = settings.get("companionId")
        if not isinstance(bot, str) or not bot:
            return None
        found = self.db.execute("SELECT * FROM actors WHERE id=? AND owner=? AND kind='bot'",
                                (bot, human)).fetchone()
        return found if found and not found["disabled"] else None

    def paused(self, row, moment):
        if not row or not row["paused_until"]:
            return False
        until = row["paused_until"]
        return moment < (FOREVER if until == "forever" else parse(until))

    def active(self, room, human):
        """The settings under which this person's companion answers right now, or None."""
        row = self.row(room, human)
        if row is None or self.store.actor(human)["kind"] != "human":
            return None
        settings = self.settings(room, human)
        if not settings["enabled"] or self.companion(room, human, settings) is None:
            return None
        moment = self.clock()
        if self.paused(row, moment):
            return None
        if settings["trigger"] == "scheduled" and not window(settings, moment):
            return None
        return settings

    # -- what a posted message does to a proxy ---------------------------------------------------
    def offer(self, room, message):
        """Queue one proxy reply per person this message mentions, when their own setting says so."""
        if self.store.direct_room(room):
            return
        for human in message["mentions"]:
            if human == message["authorId"]:
                continue
            settings = self.active(room, human)
            if settings is None or settings["companionId"] == message["authorId"]:
                continue
            self.store.work.enqueue_mask(room, message, human, settings["companionId"])
            self.changed(room, human, {"status": "answering"})

    def took_over(self, room, human):
        """The person speaks for themselves: scheduled and manual replies stop, and only those."""
        row = self.row(room, human)
        if row is None:
            return
        settings = self.settings(room, human)
        if not settings["enabled"] or settings["trigger"] == "always":
            return
        until = "forever" if settings["trigger"] == "manual" else stamp(next_start(settings, self.clock()))
        self.db.execute("UPDATE mask_settings SET paused_until=? WHERE room=? AND human=?", (until, room, human))
        self.store.work.revoke_mask(room, human)
        self.changed(room, human, {"status": "paused"})

    def attribution(self, human, bot):
        """The immutable record of whose stand-in wrote a message."""
        return {"self": self.identity(human), "companion": self.identity(bot)}

    def identity(self, actor):
        a = self.store.actor(actor)
        row = self.db.execute("SELECT avatar FROM actor_profiles WHERE actor=?", (actor,)).fetchone()
        return {"id": a["id"], "name": a["name"], "avatarUrl": row["avatar"] if row else None}

    def answer(self, room, source, human, message):
        self.db.execute("INSERT OR IGNORE INTO mask_answers VALUES(?,?,?,?)", (room, source, human, message))

    def changed(self, room, human, data):
        self.store.emit("actor:" + human, "mask.changed", room, data)

    # -- the settings document -------------------------------------------------------------------
    def validate(self, settings, human):
        check(isinstance(settings, dict) and set(DEFAULTS) <= set(settings) <= FIELDS, "INVALID_PARAMS", 400)
        check(type(settings["enabled"]) is bool and type(settings["collectTodos"]) is bool)
        check(settings["trigger"] in ("scheduled", "manual", "always"), "INVALID_PARAMS", 400)
        check(settings["digest"] in ("daily", "manual"), "INVALID_PARAMS", 400)
        check("access" not in settings or settings["access"] in ("chat", "tools"))
        check(isinstance(settings["start"], str) and CLOCK.match(settings["start"])
              and isinstance(settings["end"], str) and CLOCK.match(settings["end"]), "INVALID_PARAMS", 400)
        check(type(settings["resumeMinutes"]) is int and 0 <= settings["resumeMinutes"] <= 1440)
        check(isinstance(settings["timeZone"], str) and 0 < len(settings["timeZone"]) <= 64)
        try:
            ZoneInfo(settings["timeZone"])
        except (ZoneInfoNotFoundError, ValueError):
            raise ApiError(400, "INVALID_TIME_ZONE") from None
        if settings["companionId"] is not None:
            check(isinstance(settings["companionId"], str) and 0 < len(settings["companionId"]) <= 100)
            check(self.db.execute("SELECT 1 FROM actors WHERE id=? AND owner=? AND kind='bot' AND disabled=0",
                                  (settings["companionId"], human)).fetchone(), "COMPANION_NOT_OWNED", 403)
        return settings

    # -- endpoints -------------------------------------------------------------------------------
    def state(self, room, user, actor):
        actor_row = self.store.actor(actor)
        check(user == actor and actor_row["kind"] == "human", "FORBIDDEN", 403)
        check(not self.store.direct_room(room), "FIXED_DIRECT_ROOM", 403)
        self.store.require_active_room(room)
        row, settings = self.row(room, actor), self.settings(room, actor)
        owned = self.db.execute("SELECT id FROM actors WHERE owner=? AND kind='bot' AND disabled=0 ORDER BY id",
                                (actor,)).fetchall()
        bound = self.companion(room, actor, settings)
        if bound is None:
            status = "unbound"
        elif not settings["enabled"]:
            status = "off"
        elif self.paused(row, self.clock()):
            status = "paused"
        elif settings["trigger"] == "scheduled" and not window(settings, self.clock()):
            status = "waiting"
        else:
            status = "enabled"
        return {"homeDeviceId": bound["home_device"] if bound else None,
                "defaultCompanionId": owned[0]["id"] if len(owned) == 1 else None,
                "toolAccessSupported": False,
                "settings": settings, "revision": row["revision"] if row else 1, "status": status,
                "manualRunning": status == "enabled" and settings["trigger"] == "manual",
                "self": self.identity(actor),
                "companions": [self.identity(r["id"]) for r in owned],
                "digestStatus": row["digest"] if row else "idle"}

    def act(self, room, user, actor, body):
        self.state(room, user, actor)
        check(isinstance(body.get("type"), str), "INVALID_PARAMS", 400)
        kind, row = body["type"], self.row(room, actor)
        if kind == "save":
            check(set(body) == {"operationId", "type", "expectedRevision", "settings"}, "INVALID_PARAMS", 400)
            expected = body["expectedRevision"]
            check(type(expected) is int and expected >= 1)
            current = row["revision"] if row else 1
            check(expected == current, "REVISION_CONFLICT", 409)
            settings = json.dumps(self.validate(body["settings"], actor), sort_keys=True)
            if row:
                self.db.execute("UPDATE mask_settings SET settings=?,revision=? WHERE room=? AND human=?",
                                (settings, current + 1, room, actor))
            else:
                self.db.execute("INSERT INTO mask_settings VALUES(?,?,?,?,NULL,'idle')", (room, actor, settings, current + 1))
            self.changed(room, actor, {"status": "saved"})
        elif kind in ("stop", "participate"):
            check(set(body) == {"operationId", "type"}, "INVALID_PARAMS", 400)
            check(row, "MASK_NOT_CONFIGURED", 409)
            settings = self.settings(room, actor)
            if self.companion(room, actor, settings):
                until = "forever" if settings["trigger"] != "scheduled" else stamp(next_start(settings, self.clock()))
                self.db.execute("UPDATE mask_settings SET paused_until=? WHERE room=? AND human=?", (until, room, actor))
                self.store.work.revoke_mask(room, actor)
                self.changed(room, actor, {"status": "paused"})
        elif kind == "resume":
            check(set(body) == {"operationId", "type"}, "INVALID_PARAMS", 400)
            check(row, "MASK_NOT_CONFIGURED", 409)
            self.db.execute("UPDATE mask_settings SET paused_until=NULL WHERE room=? AND human=?", (room, actor))
            self.changed(room, actor, {"status": "resumed"})
        else:
            check(kind == "digest", "INVALID_PARAMS", 400)
            # A digest is a separate private report; it is not issued by this server yet.
            check(False, "UNSUPPORTED_CAPABILITY", 400)
        return self.state(room, user, actor)

    def mentions(self, room, user, actor, query):
        actor_row = self.store.actor(actor)
        check(user == actor and actor_row["kind"] == "human", "FORBIDDEN", 403)
        check(not self.store.direct_room(room), "FIXED_DIRECT_ROOM", 403)
        scope = query.get("scope", "personal-unread")
        check(scope in ("personal-unread", "personal-history"), "INVALID_PARAMS", 400)
        limit = natural(query.get("limit", 100), 100)
        check(limit > 0)
        before = natural(query.get("before", 2**63 - 1))
        # A broadcast is not addressed to this person, even when a client that has no mention
        # audiences names them in the list to mean "@everyone".
        where = ["m.room=?", "m.seq<?", "coalesce(json_extract(m.body,'$.deleted'),0)=0",
                 "coalesce(json_extract(m.body,'$.mentionAudience'),'') NOT IN ('everyone','humans')",
                 "EXISTS (SELECT 1 FROM json_each(m.body,'$.mentions') j WHERE j.value=?)"]
        args = [room, before, actor]
        if scope == "personal-unread":
            where.append("NOT EXISTS (SELECT 1 FROM mention_reads r WHERE r.room=m.room AND r.human=? AND r.message=m.id)")
            args.append(actor)
        rows = self.db.execute("SELECT m.id,m.body FROM messages m WHERE " + " AND ".join(where)
                               + " ORDER BY m.seq DESC LIMIT ?", (*args, limit + 1)).fetchall()
        messages = []
        for row in rows[:limit]:
            message = json.loads(row["body"])
            answer = self.db.execute("SELECT answer FROM mask_answers WHERE room=? AND source=?",
                                     (room, row["id"])).fetchone()
            if answer:
                reply = self.store.message(room, answer["answer"])
                message["reply"] = {"content": reply["content"], "maskAttribution": reply["maskAttribution"]}
            messages.append(message)
        return {"messages": messages, "hasMore": len(rows) > limit}

    def read(self, room, user, actor, body):
        check(set(body) == {"operationId", "messageIds"}, "INVALID_PARAMS", 400)
        ids = body["messageIds"]
        check(isinstance(ids, list) and 0 < len(ids) <= 100 and len(set(ids)) == len(ids))
        actor_row = self.store.actor(actor)
        check(user == actor and actor_row["kind"] == "human", "FORBIDDEN", 403)
        for ident in ids:
            check(isinstance(ident, str) and 0 < len(ident) <= 100)
            check(self.db.execute("""SELECT 1 FROM messages m WHERE m.room=? AND m.id=? AND EXISTS (
                SELECT 1 FROM json_each(m.body,'$.mentions') j WHERE j.value=?)""",
                (room, ident, actor)).fetchone(), "NOT_MENTIONED", 404)
            self.db.execute("INSERT OR IGNORE INTO mention_reads VALUES(?,?,?)", (room, actor, ident))
        return {}
