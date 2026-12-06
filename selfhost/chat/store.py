"""Independent implementation of the public Cindy desktop/mobile group chat contract."""
import hashlib
import json
import os
import secrets
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone


class ApiError(Exception):
    def __init__(self, status, code, details=None):
        super().__init__(code)
        self.status, self.code, self.details = status, code, details


def check(condition, code="INVALID_PARAMS", status=400, details=None):
    if not condition:
        raise ApiError(status, code, details)


def string(value, length, strip=False):
    check(isinstance(value, str))
    value = value.strip() if strip else value
    check(0 < len(value) <= length)
    return value


def natural(value, maximum=2**63 - 1):
    raw = str(value)
    check(len(raw) <= 19 and raw.isascii() and raw.isdecimal())
    result = int(raw)
    check(result <= maximum)
    return result


def uid():
    return str(uuid.uuid4())


# §9: the public Cindy is one actor, not one per group. Desktop names it once through
# `/me.groupAssistantActorId` and runs its turns only for the member who asked.
GROUP_ASSISTANT_ID = str(uuid.uuid5(uuid.NAMESPACE_URL, "aindy:group-assistant"))


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def encode(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


SCHEMA = """
CREATE TABLE IF NOT EXISTS actors (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES actors(id), kind TEXT NOT NULL,
    name TEXT NOT NULL, external TEXT, home_device TEXT, disabled INTEGER NOT NULL DEFAULT 0,
    UNIQUE(owner,external)
);
CREATE TABLE IF NOT EXISTS actor_profiles (
    actor TEXT PRIMARY KEY REFERENCES actors(id) ON DELETE CASCADE, avatar TEXT, source TEXT
);
CREATE TABLE IF NOT EXISTS credentials (
    hash TEXT PRIMARY KEY, actor TEXT NOT NULL REFERENCES actors(id)
);
CREATE TABLE IF NOT EXISTS rooms (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1, seq INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS room_settings (
    room TEXT PRIMARY KEY REFERENCES rooms(id), topic TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '', archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1)),
    response_mode TEXT NOT NULL DEFAULT 'all' CHECK(response_mode IN ('all','mentioned')),
    speaking_mode TEXT NOT NULL DEFAULT 'auto' CHECK(speaking_mode IN ('auto','sequential')),
    assistant INTEGER NOT NULL DEFAULT 1 CHECK(assistant IN (0,1))
);
CREATE TABLE IF NOT EXISTS room_assistants (
    room TEXT PRIMARY KEY REFERENCES rooms(id), actor TEXT NOT NULL REFERENCES actors(id)
);
CREATE TABLE IF NOT EXISTS account_devices (
    actor TEXT NOT NULL REFERENCES actors(id), device TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '', updated TEXT NOT NULL, PRIMARY KEY(actor, device)
);
CREATE TABLE IF NOT EXISTS room_assistant_devices (
    room TEXT NOT NULL REFERENCES rooms(id), member TEXT NOT NULL REFERENCES actors(id),
    device TEXT NOT NULL, updated TEXT NOT NULL, PRIMARY KEY(room, member)
);
CREATE TABLE IF NOT EXISTS device_presence (
    actor TEXT NOT NULL REFERENCES actors(id), device TEXT NOT NULL,
    seen REAL NOT NULL, PRIMARY KEY(actor, device)
);
CREATE TABLE IF NOT EXISTS members (
    room TEXT NOT NULL REFERENCES rooms(id), actor TEXT NOT NULL REFERENCES actors(id),
    role TEXT NOT NULL, PRIMARY KEY(room,actor)
);
CREATE TABLE IF NOT EXISTS room_bans (
    room TEXT NOT NULL REFERENCES rooms(id), actor TEXT NOT NULL REFERENCES actors(id),
    PRIMARY KEY(room,actor)
);
CREATE TABLE IF NOT EXISTS capability_notices (
    work TEXT NOT NULL REFERENCES group_work(id), epoch INTEGER NOT NULL,
    code TEXT NOT NULL, message TEXT NOT NULL, PRIMARY KEY(work,epoch,code)
);
CREATE TABLE IF NOT EXISTS member_access (
    room TEXT NOT NULL REFERENCES rooms(id), actor TEXT NOT NULL REFERENCES actors(id),
    access TEXT NOT NULL CHECK(access IN ('none','chat','tools')),
    revision INTEGER NOT NULL CHECK(revision>0), PRIMARY KEY(room,actor)
);
CREATE TABLE IF NOT EXISTS room_dissolutions (
    room TEXT PRIMARY KEY REFERENCES rooms(id), dissolved_at TEXT NOT NULL,
    dissolved_by TEXT NOT NULL REFERENCES actors(id)
);
CREATE TABLE IF NOT EXISTS room_account_history (
    room TEXT NOT NULL REFERENCES rooms(id), account TEXT NOT NULL REFERENCES actors(id),
    PRIMARY KEY(room,account)
);
CREATE TRIGGER IF NOT EXISTS remember_room_account AFTER INSERT ON members BEGIN
    INSERT OR IGNORE INTO room_account_history(room,account)
      SELECT NEW.room,a.owner FROM actors a JOIN actors u ON u.id=a.owner
      WHERE a.id=NEW.actor AND u.kind='human';
END;
CREATE TABLE IF NOT EXISTS conversation_list_state (
    account TEXT NOT NULL REFERENCES actors(id), room TEXT NOT NULL REFERENCES rooms(id),
    hidden INTEGER NOT NULL CHECK(hidden IN (0,1)), revision INTEGER NOT NULL CHECK(revision>0),
    PRIMARY KEY(account,room)
);
CREATE TABLE IF NOT EXISTS selfhost_chat_migrations (name TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS companion_rooms (
    room TEXT PRIMARY KEY REFERENCES rooms(id), owner TEXT NOT NULL REFERENCES actors(id),
    bot TEXT NOT NULL UNIQUE REFERENCES actors(id)
);
CREATE TABLE IF NOT EXISTS companion_imports (
    room TEXT NOT NULL REFERENCES companion_rooms(room), source TEXT NOT NULL,
    message TEXT NOT NULL REFERENCES messages(id), fingerprint TEXT NOT NULL, PRIMARY KEY(room,source)
);
CREATE TABLE IF NOT EXISTS messages (
    room TEXT NOT NULL REFERENCES rooms(id), id TEXT PRIMARY KEY, seq INTEGER NOT NULL,
    root TEXT REFERENCES messages(id), body TEXT NOT NULL, UNIQUE(room,seq)
);
CREATE INDEX IF NOT EXISTS thread_page ON messages(room,root,seq);
CREATE TABLE IF NOT EXISTS message_deferrals (
    room TEXT NOT NULL REFERENCES rooms(id), message TEXT NOT NULL REFERENCES messages(id),
    created TEXT NOT NULL, released TEXT, PRIMARY KEY(room,message)
);
CREATE INDEX IF NOT EXISTS deferral_open ON message_deferrals(released,created);
CREATE TABLE IF NOT EXISTS message_reactions (
    message TEXT NOT NULL REFERENCES messages(id), emoji TEXT NOT NULL,
    actor TEXT NOT NULL REFERENCES actors(id), PRIMARY KEY(message,emoji,actor)
);
CREATE TABLE IF NOT EXISTS reads (
    room TEXT NOT NULL, actor TEXT NOT NULL, thread TEXT NOT NULL, seq INTEGER NOT NULL,
    notification_mode TEXT CHECK(notification_mode IN ('all','mentions','none')),
    PRIMARY KEY(room,actor,thread)
);
CREATE TABLE IF NOT EXISTS thread_follows (
    room TEXT NOT NULL, actor TEXT NOT NULL, thread TEXT NOT NULL,
    following INTEGER NOT NULL CHECK(following IN (0,1)), PRIMARY KEY(room,actor,thread)
);
CREATE TABLE IF NOT EXISTS events (
    scope TEXT NOT NULL, seq INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY(scope,seq)
);
CREATE TABLE IF NOT EXISTS receipts (
    actor TEXT NOT NULL,path TEXT NOT NULL,op TEXT NOT NULL,hash TEXT NOT NULL,result TEXT NOT NULL,
    PRIMARY KEY(actor,path,op)
);
CREATE TABLE IF NOT EXISTS message_card_devices (
    message TEXT PRIMARY KEY REFERENCES messages(id), room TEXT NOT NULL REFERENCES rooms(id),
    actor TEXT NOT NULL REFERENCES actors(id), device TEXT
);
"""


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path, isolation_level=None, timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.create_function("unicode_fold",1,lambda value: value.casefold() if isinstance(value,str) else "",deterministic=True)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        # Older releases removed member rows. Their own membership-change events are
        # authoritative evidence of former membership, not authorization to read history.
        with self.transaction(True):
            if not self.db.execute("SELECT 1 FROM selfhost_chat_migrations WHERE name='room-account-history-v1'").fetchone():
                self.db.execute("""INSERT OR IGNORE INTO room_account_history(room,account)
                    SELECT m.room,a.owner FROM members m JOIN actors a ON a.id=m.actor
                    JOIN actors u ON u.id=a.owner AND u.kind='human'""")
                self.db.execute("""INSERT OR IGNORE INTO room_account_history(room,account)
                    SELECT r.id,a.id FROM events e JOIN actors a ON e.scope='actor:'||a.id AND a.kind='human'
                    JOIN rooms r ON r.id=json_extract(e.data,'$.entityId')
                    WHERE json_extract(e.data,'$.type')='membership.changed'""")
                self.db.execute("INSERT INTO selfhost_chat_migrations VALUES('room-account-history-v1')")
            # A companion's main computer and its retirement flag. New databases get both
            # columns from SCHEMA; databases created before this release are upgraded in place.
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(actors)")}
            if "home_device" not in columns:
                self.db.execute("ALTER TABLE actors ADD COLUMN home_device TEXT")
            if "disabled" not in columns:
                self.db.execute("ALTER TABLE actors ADD COLUMN disabled INTEGER NOT NULL DEFAULT 0")
            # A group's reply mode decides whether an unaddressed message wakes anyone. New
            # databases get both columns from SCHEMA; older ones default to the product's
            # "everyone may answer" setting, which is what they were missing.
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(room_settings)")}
            if "response_mode" not in columns:
                self.db.execute("ALTER TABLE room_settings ADD COLUMN response_mode TEXT NOT NULL DEFAULT 'all'")
            if "speaking_mode" not in columns:
                self.db.execute("ALTER TABLE room_settings ADD COLUMN speaking_mode TEXT NOT NULL DEFAULT 'auto'")
            if "assistant" not in columns:
                self.db.execute("ALTER TABLE room_settings ADD COLUMN assistant INTEGER NOT NULL DEFAULT 1 CHECK(assistant IN (0,1))")
            if "notification_mode" not in {row[1] for row in self.db.execute("PRAGMA table_info(reads)")}:
                self.db.execute("ALTER TABLE reads ADD COLUMN notification_mode TEXT CHECK(notification_mode IN ('all','mentions','none'))")
        self.share_invites = None
        # A deployment flag, not a room setting: §4.0 replaces the discussion rounds with a
        # server-driven turn queue and is advertised to clients as `groupSingleSpeaker`.
        self.single_speaker = os.environ.get("AINDY_SINGLE_SPEAKER") == "1"
        # §9 group Cindy: every group gets one public assistant member. The flag keeps the
        # existing small-group behaviour unchanged until the assistant slice ships.
        self.group_assistant = os.environ.get("AINDY_GROUP_ASSISTANT") == "1"
        # §9's second half: each member runs the group Cindy on a computer they choose. The
        # deployment names the capability only when both halves are on; without it the turn
        # is claimed the earlier way, by the account itself.
        self.group_assistant_device = (self.group_assistant
                                       and os.environ.get("AINDY_GROUP_ASSISTANT_DEVICE") == "1")
        self.assistant_actor_id = GROUP_ASSISTANT_ID
        from auth import EmailAuth
        self.auth = EmailAuth(self)
        from work_queue import GroupWork
        self.work = GroupWork(self)
        from plans import Plans
        self.plans = Plans(self)
        self.work.plans = self.plans
        from media import MediaRecords
        self.media = MediaRecords(self)
        from mask import PersonalMask
        self.mask = PersonalMask(self)
        from member_cards import MemberCards
        self.member_cards = MemberCards(self)
        if self.group_assistant:
            self.enable_assistants()

    def enable_assistants(self):
        """Introduce §9 once: pre-upgrade groups stay off, new groups start on (§9)."""
        with self.transaction(True):
            if not self.db.execute(
                    "SELECT 1 FROM selfhost_chat_migrations WHERE name='group-assistant'").fetchone():
                # Only groups that already existed when this server learned §9 keep the old
                # dispatch until their manager turns the switch on.
                rows = self.db.execute("""SELECT r.id FROM rooms r
                    LEFT JOIN companion_rooms c ON c.room=r.id WHERE c.room IS NULL""").fetchall()
                for row in rows:
                    self.db.execute("""INSERT INTO room_settings(room,assistant) VALUES(?,0)
                        ON CONFLICT(room) DO UPDATE SET assistant=0""", (row[0],))
                self.db.execute("INSERT INTO selfhost_chat_migrations VALUES('group-assistant')")
            rows = self.db.execute("""SELECT r.id FROM rooms r
                LEFT JOIN companion_rooms c ON c.room=r.id
                LEFT JOIN room_settings s ON s.room=r.id
                WHERE c.room IS NULL AND COALESCE(s.assistant,1)=1
                  AND COALESCE(s.archived,0)=0
                  AND r.id NOT IN (SELECT room FROM room_dissolutions)""").fetchall()
            for row in rows:
                self._ensure_assistant(row["id"])

    def _ensure_assistant(self, room):
        # One public Cindy serves every group. Its account row is a stable system identity,
        # never returned by /actors or usable to claim it like a companion.
        found = self.db.execute("SELECT actor FROM room_assistants WHERE room=?", (room,)).fetchone()
        actor = found["actor"] if found else GROUP_ASSISTANT_ID
        self.db.execute("INSERT OR IGNORE INTO actors(id,owner,kind,name) VALUES('system-cindy','system-cindy','human','Cindy')")
        self.db.execute("INSERT OR IGNORE INTO actors(id,owner,kind,name,external) VALUES(?,?,'bot','Cindy','assistant')",
                        (actor, "system-cindy"))
        self.db.execute("INSERT OR IGNORE INTO room_assistants VALUES(?,?)", (room, actor))
        self.db.execute("INSERT OR IGNORE INTO members VALUES(?,?,'member')", (room, actor))
        return actor

    def assistant_for(self, room):
        """The group's public Cindy, only while the group switch is on."""
        if not self.group_assistant:
            return None
        row = self.db.execute("""SELECT a.* FROM room_assistants x JOIN actors a ON a.id=x.actor
            LEFT JOIN room_settings s ON s.room=x.room
            WHERE x.room=? AND COALESCE(s.assistant,1)=1
              AND EXISTS(SELECT 1 FROM members m WHERE m.room=x.room AND m.actor=x.actor)""",
            (room,)).fetchone()
        return row

    def is_assistant(self, room, actor):
        return bool(self.db.execute("SELECT 1 FROM room_assistants WHERE room=? AND actor=?",
                                    (room, actor)).fetchone())

    def is_assistant_actor(self, actor):
        """Whether this actor is some group's public assistant, which no account owns."""
        return bool(self.db.execute("SELECT 1 FROM room_assistants WHERE actor=?", (actor,)).fetchone())

    def note_device(self, actor, device, name=""):
        """Remember a computer this account signed in on, so it can be offered by name."""
        check(isinstance(device, str) and 0 < len(device) <= 256, "INVALID_PARAMS")
        name = string(name, 160) if name else ""
        self.db.execute("""INSERT INTO account_devices VALUES(?,?,?,?)
            ON CONFLICT(actor,device) DO UPDATE SET
                name=CASE WHEN excluded.name='' THEN account_devices.name ELSE excluded.name END,
                updated=excluded.updated""",
            (actor, device, name, now()))

    def assistant_computers(self, actor):
        """The account's own computers as `{id,name}`; a session device is always one of them."""
        names = {row["device"]: row["name"] for row in self.db.execute(
            "SELECT device,name FROM account_devices WHERE actor=?", (actor,))}
        for row in self.db.execute("SELECT DISTINCT device FROM login_sessions WHERE actor=? ORDER BY device",
                                   (actor,)):
            names.setdefault(row["device"], "")
        return [{"id": device, "name": name or device} for device, name in names.items()]

    def assistant_device_for(self, room, member):
        """The computer this member chose for the group's Cindy here, or None."""
        row = self.db.execute("SELECT device FROM room_assistant_devices WHERE room=? AND member=?",
                              (room, member)).fetchone()
        return row["device"] if row else None

    def note_presence(self, actor, device, seen):
        """Remember when this computer last answered a work probe (§9 offline reason)."""
        self.db.execute("""INSERT INTO device_presence VALUES(?,?,?)
            ON CONFLICT(actor,device) DO UPDATE SET seen=excluded.seen""",
            (actor, device, seen))

    def device_seen(self, actor, device):
        """The last probe time of this computer, or None if it never probed."""
        row = self.db.execute("SELECT seen FROM device_presence WHERE actor=? AND device=?",
                              (actor, device)).fetchone()
        return row["seen"] if row else None

    def bind_assistant_device(self, room, user, device, *, from_desktop=False):
        """Choose the member's own computer for the group Cindy (§9 device binding)."""
        check(self.group_assistant_device, "UNSUPPORTED_CAPABILITY")
        check(not self.direct_room(room), "FIXED_DIRECT_ROOM", 403)
        self.role(room, user)
        check(self.assistant_for(room) is not None, "ASSISTANT_NOT_ENABLED", 409)
        device = string(device, 256)
        owned = {row["id"] for row in self.assistant_computers(user)}
        check(from_desktop or device in owned, "DEVICE_NOT_OWNED", 403)
        self.note_device(user, device)
        self.db.execute("""INSERT INTO room_assistant_devices VALUES(?,?,?,?)
            ON CONFLICT(room,member) DO UPDATE SET device=excluded.device,updated=excluded.updated""",
            (room, user, device, now()))
        # The choice itself releases what waited for it (§9: the request continues).
        self.work.release_waits(room, user)
        return {"assistantDeviceId": device}

    def assistant_notice(self, room, actor, member, reason):
        """Tell the requester that the group Cindy waits for their computer (§9, non-terminal)."""
        stamp, mid = now(), uid()
        self.db.execute("UPDATE rooms SET seq=seq+1,updated=? WHERE id=?", (stamp, room))
        seq = self.db.execute("SELECT seq FROM rooms WHERE id=?", (room,)).fetchone()[0]
        body = {"id": mid, "seq": str(seq), "authorId": actor,
                "author": {"kind": "bot", "name": self.actor(actor)["name"]},
                # §9: the notice speaks for the member whose turn waits, like any Cindy reply.
                "actingFor": {"actorId": member, "name": self.actor(member)["name"]},
                "content": [{"type": "card", "namespace": "cindy.group-assistant", "schemaRevision": 1,
                             "fallback": "Cindy needs a computer to answer this",
                             "data": {"type": "executor_unavailable", "requesterId": member,
                                      "reason": reason}}],
                "createdAt": stamp, "deleted": False, "revision": 1, "threadRootId": None,
                "mentions": [], "reactions": [], "replyCount": 0}
        self.db.execute("INSERT INTO messages VALUES(?,?,?,?,?)", (room, mid, seq, None, encode(body)))
        self.emit("conversation:"+room, "message.created", mid, {"message": body})
        return body

    @contextmanager
    def transaction(self, write=False):
        self.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def create_user(self, name):
        name = string(name, 100, strip=True)
        actor, token = uid(), secrets.token_urlsafe(32)
        with self.transaction(True):
            self.db.execute("INSERT INTO actors(id,owner,kind,name,external) VALUES(?,?,'human',?,NULL)", (actor, actor, name))
            self.db.execute("INSERT INTO credentials VALUES(?,?)", (digest(token), actor))
        return {"actorId": actor, "token": token}

    def authenticate(self, token):
        check(isinstance(token, str) and 0 < len(token) <= 4096, "INVALID_TOKEN", 401)
        row = self.db.execute("SELECT actor FROM credentials WHERE hash=?", (digest(token),)).fetchone()
        if row is None:
            row = self.auth.access(token)
            check(row, "INVALID_TOKEN", 401)
        return row[0]

    def actor(self, actor):
        row = self.db.execute("SELECT * FROM actors WHERE id=?", (actor,)).fetchone()
        check(row, "ACTOR_NOT_FOUND", 404)
        return row

    def actor_view(self, a):
        profile = self.db.execute("SELECT avatar,source FROM actor_profiles WHERE actor=?", (a["id"],)).fetchone()
        return {"id": a["id"], "kind": a["kind"], "name": a["name"], "externalId": a["external"],
                "avatar": profile["avatar"] if profile else None, "avatarSource": profile["source"] if profile else None,
                "homeDeviceId": a["home_device"], "disabled": bool(a["disabled"])}

    def role(self, room, actor):
        row = self.db.execute("SELECT role FROM members WHERE room=? AND actor=?", (room, actor)).fetchone()
        check(row, "NOT_MEMBER", 403)
        return row[0]

    def participant(self, room, actor, parts):
        """Membership, or a stand-in that may only reach back to the one execution it owns.

        A personal companion answers in a group without joining it, so the only group route it
        may touch is the completion of its own stand-in turn.
        """
        row = self.db.execute("SELECT role FROM members WHERE room=? AND actor=?", (room, actor)).fetchone()
        if row:
            return row[0]
        if len(parts) == 4 and parts[2] == "executions":
            work = self.db.execute("SELECT mask_owner FROM group_work WHERE id=? AND room=? AND bot=?",
                                   (parts[3], room, actor)).fetchone()
            if work and work["mask_owner"]:
                return "mask"
        raise ApiError(403, "NOT_MEMBER")

    def access(self, room, actor):
        """How one member may be used in one group. A member with no explicit grant talks, without tools."""
        row = self.db.execute("SELECT access,revision FROM member_access WHERE room=? AND actor=?",
                              (room, actor)).fetchone()
        return (row["access"], row["revision"]) if row else ("chat", 1)

    def direct_room(self, room):
        return self.db.execute("SELECT owner,bot FROM companion_rooms WHERE room=?",(room,)).fetchone()

    def room_view(self, row):
        direct = self.direct_room(row["id"])
        settings = self.db.execute("SELECT * FROM room_settings WHERE room=?", (row["id"],)).fetchone()
        dissolved = self.dissolution(row["id"])
        return {"id": row["id"], "name": row["name"], "kind": "direct" if direct else "group", "state": "joined",
                **({"allow_member_invites":self.share_invites.members_may_invite(row["id"])} if self.share_invites and not direct else {}),
                **({"default_notification_scope": self.default_notification_scope(row["id"])} if not direct else {}),
                "topic": settings["topic"] if settings else "", "description": settings["description"] if settings else "",
                # A direct room has one companion and nothing to address; the reply mode is a
                # group setting. A group keeps its own value, "all" unless its manager chose
                # "mentioned".
                "response_mode": (settings["response_mode"] if settings else "all") if not direct else "mentioned",
                "speaking_mode": (settings["speaking_mode"] if settings else "auto") if not direct else "auto",
                "created_at": row["created"], "updated_at": row["updated"], "revision": row["revision"],
                "head": str(row["seq"]), "archived": bool(dissolved or (settings and settings["archived"])),
                "dissolved_at": dissolved["dissolved_at"] if dissolved else None,
                # A group with no settings row yet keeps the assistant the deployment opened;
                # otherwise turning the switch off could never take effect.
                "assistant": bool(not direct and self.group_assistant
                                  and (settings["assistant"] if settings else 1))}

    def answering_bots(self, room):
        """Companions that can answer here, in member order."""
        return [row[0] for row in self.db.execute("""SELECT a.id FROM members m
            JOIN actors a ON a.id=m.actor WHERE m.room=? AND a.kind='bot'
              AND a.id NOT IN (SELECT actor FROM room_assistants WHERE room=?)
            ORDER BY m.rowid""", (room, room))]

    def start_replies(self, room, message):
        """Answer a released or ordinary request by the dispatch the deployment declares."""
        targets = self.response_targets(room, message)
        if self.single_speaker:
            return self.work.start_talk(room, message, targets)
        return self.work.start_discussion(room, message, targets)

    def response_targets(self, room, message):
        """Who one group message wakes under the room's reply mode.

        Explicit mentions always win. A message that names nobody wakes every answering
        companion only in an "all" group, and only when a person wrote it: a companion's
        answer must not fan out again by itself, or each reply would start another round
        nobody asked for.
        """
        if message["mentions"]:
            return message["mentions"]
        author = self.db.execute("SELECT kind FROM actors WHERE id=?",
                                 (message["authorId"],)).fetchone()
        if self.direct_room(room) or author is None or author[0] != "human":
            return []
        if message.get("mentionsAll"):
            return self.answering_bots(room)
        settings = self.db.execute("SELECT response_mode FROM room_settings WHERE room=?",
                                   (room,)).fetchone()
        if (settings["response_mode"] if settings else "all") != "all":
            return []
        # §9: an unaddressed message in an "all" group is answered by the group's Cindy alone,
        # not by the companion queue. Turning the assistant off restores the old dispatch.
        assistant = self.assistant_for(room)
        if assistant is not None:
            return [assistant["id"]]
        # Who actually answers is settled by the dispatch: §4.1 gives every companion a turn
        # in a discussion round, while a §4.0 server queues the main timeline and lets only
        # the first companion answer a topic that names nobody (work_queue.start_talk).
        return self.answering_bots(room)

    def dissolution(self, room):
        return self.db.execute("SELECT * FROM room_dissolutions WHERE room=?", (room,)).fetchone()

    def is_archived(self, room):
        if self.dissolution(room):
            return True
        row = self.db.execute("SELECT archived FROM room_settings WHERE room=?", (room,)).fetchone()
        return bool(row and row[0])

    def require_active_room(self, room):
        check(not self.dissolution(room), "CONVERSATION_DISSOLVED", 409)
        check(not self.is_archived(room), "CONVERSATION_ARCHIVED", 409)

    def emit_room_updated(self, room, data=None):
        self.emit("conversation:"+room, "conversation.updated", room, data)
        owners = self.db.execute("SELECT DISTINCT a.owner FROM members m JOIN actors a ON a.id=m.actor WHERE m.room=?", (room,)).fetchall()
        for owner in owners:
            self.emit("actor:"+owner[0], "conversation.updated", room, data)

    def authorize_list_state(self, room, user, actor):
        check(user == actor and self.actor(user)["kind"] == "human", "FORBIDDEN", 403)
        check(not self.direct_room(room) and self.db.execute(
            "SELECT 1 FROM room_account_history WHERE room=? AND account=?",(room,user)).fetchone(),
            "CONVERSATION_NOT_FOUND",404)

    def list_states(self, user, actor, query):
        check(user == actor and self.actor(user)["kind"] == "human", "FORBIDDEN", 403)
        limit = natural(query.get("limit",100),100)
        after = query.get("after","")
        check(limit > 0 and isinstance(after,str) and len(after)<=36)
        return [{"conversationId":r["room"],"hidden":bool(r["hidden"]),"revision":r["revision"]}
                for r in self.db.execute("SELECT * FROM conversation_list_state WHERE account=? AND room>? ORDER BY room LIMIT ?",(user,after,limit))]

    def set_list_state(self, room, user, actor, body):
        self.authorize_list_state(room,user,actor)
        check(set(body)=={"operationId","hidden","expectedRevision"})
        value,expected=body["hidden"],body["expectedRevision"]
        check(type(value) is bool and type(expected) is int and expected>=0)
        row=self.db.execute("SELECT * FROM conversation_list_state WHERE account=? AND room=?",(user,room)).fetchone()
        rev=row["revision"] if row else 0
        check(expected==rev,"REVISION_CONFLICT",409)
        result={"conversationId":room,"hidden":value,"revision":rev+1}
        self.db.execute("""INSERT INTO conversation_list_state VALUES(?,?,?,?) ON CONFLICT(account,room)
            DO UPDATE SET hidden=excluded.hidden,revision=excluded.revision""",(user,room,int(value),rev+1))
        self.emit("actor:"+user,"conversation.list.changed",room,result)
        return result

    def dissolve_room(self, room, user, actor, body):
        check(not self.direct_room(room),"FIXED_DIRECT_ROOM",403)
        check(self.actor(actor)["owner"]==user and self.role(room,actor)=="owner","OWNER_REQUIRED",403)
        check(set(body)=={"operationId","expectedRevision"})
        rev=body["expectedRevision"]
        check(type(rev) is int and rev>0)
        check(not self.dissolution(room),"CONVERSATION_DISSOLVED",409)
        current=self.db.execute("SELECT revision FROM rooms WHERE id=?",(room,)).fetchone()
        check(current and current[0]==rev,"REVISION_CONFLICT",409)
        stamp=now()
        self.db.execute("INSERT INTO room_dissolutions VALUES(?,?,?)",(room,stamp,actor))
        self.db.execute("INSERT INTO room_settings(room,archived) VALUES(?,1) ON CONFLICT(room) DO UPDATE SET archived=1",(room,))
        self.db.execute("UPDATE rooms SET revision=revision+1,updated=? WHERE id=?",(stamp,room))
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_invites'").fetchone():
            self.db.execute("UPDATE chat_invites SET revoked=1 WHERE room=?",(room,))
        self.work.archive_room(room,permanent=True)
        result={"revision":rev+1,"dissolvedAt":stamp,"dissolvedBy":actor}
        self.emit_room_updated(room,result)
        return result

    def update_room(self, room, actor, role, body):
        check(not self.direct_room(room), "FIXED_DIRECT_ROOM", 403)
        check(role in ("owner", "admin"), "FORBIDDEN", 403)
        check(not self.dissolution(room),"CONVERSATION_DISSOLVED",409)
        allowed = {"operationId", "expectedRevision", "name", "topic", "description", "archived", "allowMemberInvites", "responseMode", "speakingMode", "assistant"}
        check(not set(body)-allowed, "UNSUPPORTED_CAPABILITY")
        check(bool(set(body)-{"operationId", "expectedRevision"}))
        rev = body.get("expectedRevision")
        check(type(rev) is int and rev > 0)
        row = self.db.execute("SELECT * FROM rooms WHERE id=?", (room,)).fetchone()
        check(row and row["revision"] == rev, "REVISION_CONFLICT", 409)
        before = self.room_view(row)
        # "all" wakes every answering companion for a message that names nobody; "mentioned"
        # leaves it quiet. Speaking order has one implemented value (auto), so an explicit
        # request for sequential is refused instead of being stored as if it worked.
        response_mode = body.get("responseMode", before["response_mode"])
        check(response_mode in ("all", "mentioned"), "INVALID_PARAMS")
        check(body.get("speakingMode", "auto") == "auto", "UNSUPPORTED_CAPABILITY")
        assistant_on = body.get("assistant", before["assistant"])
        check(type(assistant_on) is bool, "INVALID_PARAMS")
        if "assistant" in body:
            check(self.group_assistant, "UNSUPPORTED_CAPABILITY")
        name = string(body["name"], 40, True) if "name" in body else row["name"]
        topic, desc = body.get("topic", before["topic"]), body.get("description", before["description"])
        check(isinstance(topic,str) and len(topic)<=250 and isinstance(desc,str) and len(desc)<=2000)
        check(not any(0xD800 <= ord(c) <= 0xDFFF for c in name+topic+desc))
        archived = body.get("archived", before["archived"])
        check(type(archived) is bool)
        if "allowMemberInvites" in body:
            check(self.share_invites is not None, "UNSUPPORTED_CAPABILITY")
            check(type(body["allowMemberInvites"]) is bool)
            self.share_invites.set_member_invites(room, body["allowMemberInvites"])
        self.db.execute("""INSERT INTO room_settings(room,topic,description,archived,response_mode,assistant)
            VALUES(?,?,?,?,?,?) ON CONFLICT(room) DO UPDATE SET topic=excluded.topic,
            description=excluded.description,archived=excluded.archived,
            response_mode=excluded.response_mode,assistant=excluded.assistant""",
            (room,topic,desc,int(archived),response_mode,int(assistant_on)))
        if assistant_on != before["assistant"]:
            actor = self._ensure_assistant(room) if assistant_on else None
            if actor is None:
                row = self.db.execute("SELECT actor FROM room_assistants WHERE room=?", (room,)).fetchone()
                if row is not None:
                    self.work.revoke_bot(room, row["actor"])
                    self.db.execute("DELETE FROM members WHERE room=? AND actor=?", (room, row["actor"]))
            else:
                self.db.execute("INSERT OR IGNORE INTO members VALUES(?,?,'member')", (room, actor))
        self.db.execute("UPDATE rooms SET name=?,revision=revision+1,updated=? WHERE id=?", (name,now(),room))
        if archived and not before["archived"]:
            self.work.archive_room(room)
        self.emit_room_updated(room)
        return {"revision":rev+1}

    def banned(self, room, actor):
        return bool(self.db.execute("SELECT 1 FROM room_bans WHERE room=? AND actor=?", (room,actor)).fetchone())

    def members(self, room, *, include_banned=False):
        rows = self.db.execute("""SELECT a.*,m.role,o.name AS owner_name FROM members m
            JOIN actors a ON a.id=m.actor JOIN actors o ON o.id=a.owner WHERE m.room=?
            ORDER BY m.rowid""", (room,))
        cards = self.member_cards.cards(room)
        assistants = {row[0] for row in self.db.execute("SELECT actor FROM room_assistants WHERE room=?", (room,))}
        def view(a, state):
            access, revision = self.access(room, a["id"])
            card = cards.get(a["id"], {})
            # This group's own name wins over the account name; displayName keeps the account one.
            # The public Cindy belongs to no account: clients show it plainly instead of
            # appending an owner name, so both owner fields stay empty.
            assistant = a["id"] in assistants
            return dict(self.actor_view(a), name=card.get("nickname") or a["name"], state=state, role=a["role"],
                        displayName=a["name"], nickname=card.get("nickname"), groupAvatar=card.get("avatar"),
                        defaultAvatarUrl=None, ownerActorId="" if assistant else a["owner"],
                        ownerName="" if assistant else a["owner_name"],
                        **({"assistant": True} if assistant else {}),
                        guestAccess=access, accessRevision=revision)
        result = [view(a,"joined") for a in rows]
        if include_banned:
            banned = self.db.execute("""SELECT a.*,'member' AS role,o.name AS owner_name FROM room_bans b
                JOIN actors a ON a.id=b.actor JOIN actors o ON o.id=a.owner WHERE b.room=? ORDER BY a.id""",(room,))
            result.extend(view(a,"banned") for a in banned)
        return result

    def owned_bot(self, user, actor):
        a = self.actor(string(actor, 100))
        check(a["owner"] == user and a["kind"] == "bot", "ACTOR_NOT_OWNED", 403)
        return a

    def emit(self, scope, kind, entity, data=None):
        event = {"type": kind, "entityId": entity, "data": data or {}}
        self.db.execute("""INSERT INTO events(scope,seq,data)
            SELECT ?,COALESCE(MAX(seq),0)+1,? FROM events WHERE scope=?""", (scope, encode(event), scope))

    def cursor(self, scope):
        return self.db.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE scope=?", (scope,)).fetchone()[0]

    def changes(self, user, scope, after, limit=100):
        after = natural(after)
        check(isinstance(scope, str) and len(scope) <= 128)
        section, _, key = scope.partition(":")
        if section == "conversation":
            self.role(key, user)
        else:
            check(section == "actor" and key == user, "FORBIDDEN", 403)
        check(after <= self.cursor(scope), "INVALID_CURSOR", 400)
        rows = list(self.db.execute("""SELECT seq,data FROM events WHERE scope=? AND seq>?
            ORDER BY seq LIMIT ?""", (scope, after, limit+1)))
        result = rows[:limit]
        changes = [json.loads(row["data"]) for row in result]
        updated = [change["data"]["message"] for change in changes if change["type"] == "message.updated"
                   and isinstance(change["data"].get("message"), dict)]
        self.add_reactions(updated, user)
        return {"changes": changes,
                "cursor": str(result[-1]["seq"] if result else after), "hasMore": len(rows) > limit}

    def register_bot(self, user, body):
        check(body.get("kind") == "bot")
        external, name = string(body.get("externalId"), 256), string(body.get("name"), 100, True)
        self.db.execute("""INSERT INTO actors(id,owner,kind,name,external) VALUES(?,?,'bot',?,?)
            ON CONFLICT(owner,external) DO NOTHING""", (uid(), user, name, external))
        a = self.db.execute("SELECT * FROM actors WHERE owner=? AND external=?", (user, external)).fetchone()
        return self.actor_view(a)

    def set_home(self, user, ident, body, device=None):
        """Point a companion at its main computer, only if it is still where the caller last saw it.

        Compare-and-set: two devices racing for the same companion produce exactly one
        winner, and the loser is told the winner's device instead of overwriting it.
        Retiring a companion travels the same comparison, so a copy on a computer that
        has since lost the companion cannot retire the real one.

        A first claim is a computer taking the companion it runs, so it may only name the
        device the caller is signed in on. Moving a companion later quotes its current
        home and is chosen from the account's device list, so it may name another device.
        An account key with no session device keeps the earlier unrestricted behaviour.
        """
        check(set(body) in ({"homeDeviceId","expectedHomeDeviceId"},
                            {"homeDeviceId","expectedHomeDeviceId","disabled"}))
        a = self.owned_bot(user, ident)
        home, expected = body["homeDeviceId"], body["expectedHomeDeviceId"]
        check(home is None or (isinstance(home,str) and 0 < len(home) <= 100))
        check(expected is None or isinstance(expected,str))
        disabled = body.get("disabled", bool(a["disabled"]))
        check(isinstance(disabled,bool))
        current = a["home_device"]
        check(current == expected, "HOME_DEVICE_CONFLICT", 409, {"homeDeviceId": current})
        if expected is None and home is not None and device is not None:
            check(home == device, "HOME_DEVICE_MISMATCH", 403)
        if home != current or disabled != bool(a["disabled"]):
            self.db.execute("UPDATE actors SET home_device=?, disabled=? WHERE id=?",
                            (home, int(disabled), a["id"]))
            if disabled and not bool(a["disabled"]):
                # Retiring a companion stops its queued and in-flight turns in every group.
                # Restoring it reuses the same actor, membership and history.
                for row in self.db.execute(
                    "SELECT DISTINCT room FROM group_work WHERE bot=? AND status IN "
                    "('queued','running','stopping','needs_input')", (a["id"],)
                ).fetchall():
                    self.work.revoke_bot(row["room"], a["id"])
            self.emit("actor:"+user, "actor.updated", a["id"],
                      {"homeDeviceId": home, "disabled": disabled})
        return {"homeDeviceId": home}

    def create_room(self, user, body, *, device=None, desktop=False):
        if body.get("kind") == "direct":
            check(set(body) == {"kind","operationId","name","participants","sourceId"})
            bot = self.owned_bot(user,body.get("sourceId"))["id"]
            check(body["participants"] == [bot])
            name = string(body.get("name"),160,True)
            existing = self.db.execute("SELECT room FROM companion_rooms WHERE owner=? AND bot=?",(user,bot)).fetchone()
            if existing:
                return {"id":existing["room"]}
            room, stamp = uid(), now()
            self.db.execute("INSERT INTO rooms(id,name,created,updated) VALUES(?,?,?,?)",(room,name,stamp,stamp))
            self.db.execute("INSERT INTO companion_rooms VALUES(?,?,?)",(room,user,bot))
            self.db.executemany("INSERT INTO members VALUES(?,?,?)",[(room,user,"owner"),(room,bot,"member")])
            self.emit("actor:"+user,"membership.changed",room)
            self.emit("conversation:"+room,"conversation.updated",room)
            return {"id":room}
        check(body.get("kind") == "group")
        name = string(body.get("name"), 40, True)
        participants = body.get("participants", [])
        check(isinstance(participants, list) and len(participants) <= 6)
        # Keep the order the members were given in: it is the order companions answer in, and
        # each circle of a round turns its start over (§4.1). A set would scramble it.
        ids = list(dict.fromkeys(self.owned_bot(user, actor)["id"] for actor in participants))
        room, created = uid(), now()
        self.db.execute("INSERT INTO rooms(id,name,created,updated) VALUES(?,?,?,?)",
                        (room, name, created, created))
        self.db.execute("INSERT INTO members VALUES(?,?,'owner')", (room, user))
        self.db.executemany("INSERT INTO members VALUES(?,?,'member')", [(room, a) for a in ids])
        if self.group_assistant:
            self._ensure_assistant(room)
        # A desktop that creates a group has already named the computer it runs on; a member
        # joining from another client chooses one later (§9 device binding).
        if self.group_assistant_device and desktop and device:
            self.bind_assistant_device(room, user, device, from_desktop=True)
        self.emit("actor:"+user, "membership.changed", room)
        self.emit("conversation:"+room, "conversation.updated", room)
        return {"id": room}

    def managed_room(self, room):
        # Store can also be used before the optional project extension is installed.
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='control_rooms'").fetchone():
            return None
        return self.db.execute("SELECT * FROM control_rooms WHERE room=?", (room,)).fetchone()

    def notify_members_changed(self, room, changed, owners):
        if not changed:
            return
        self.db.execute("UPDATE rooms SET revision=revision+1,updated=? WHERE id=?", (now(),room))
        for target in changed:
            self.emit("conversation:"+room,"membership.changed",target)
        owners = set(owners)
        owners.update(row[0] for row in self.db.execute("SELECT DISTINCT a.owner FROM members m JOIN actors a ON a.id=m.actor WHERE m.room=?",(room,)))
        for owner in sorted(owners):
            self.emit("actor:"+owner,"membership.changed",room)

    def set_bot_access(self, room, user, actor, body):
        """Choose how one's own companion may be used in one group, against the revision the caller saw.

        Revoking it is not just a label: whatever the companion still has queued or running in
        this group is cancelled in the same transaction, and a retried mention produces no work.
        """
        check(not self.direct_room(room),"FIXED_DIRECT_ROOM",403)
        check(not self.dissolution(room),"CONVERSATION_DISSOLVED",409)
        self.require_active_room(room)
        check(set(body) == {"operationId","actorId","access","expectedRevision"})
        check(self.actor(actor)["owner"] == user,"ACTOR_NOT_OWNED",403)
        target = self.owned_bot(user, string(body.get("actorId"),100))["id"]
        check(self.db.execute("SELECT 1 FROM members WHERE room=? AND actor=?", (room,target)).fetchone(),
              "NOT_MEMBER", 403)
        wanted = body.get("access")
        check(wanted in ("none","chat","tools"))
        expected = body.get("expectedRevision")
        check(type(expected) is int and expected >= 1)
        current, revision = self.access(room, target)
        check(expected == revision, "REVISION_CONFLICT", 409)
        if wanted != current:
            self.db.execute("""INSERT INTO member_access VALUES(?,?,?,?)
                ON CONFLICT(room,actor) DO UPDATE SET access=excluded.access,revision=excluded.revision""",
                (room, target, wanted, revision+1))
            revision += 1
            if wanted == "none":
                self.work.revoke_bot(room, target)
            self.notify_members_changed(room, [target], [user])
        return {"actorId": target, "guestAccess": wanted, "accessRevision": revision}

    def change_member(self, room, user, actor, role, body):
        check(not self.direct_room(room),"FIXED_DIRECT_ROOM",403)
        action = body.get("action")
        check(action in ("invite","remove","leave","role","ban","unban"),"UNSUPPORTED_CAPABILITY")
        if action != "leave":
            check(not self.dissolution(room),"CONVERSATION_DISSOLVED",409)
        allowed = {"operationId","actorId","action"} | ({"role"} if action == "role" else set())
        check(not set(body)-allowed)
        check(self.actor(actor)["owner"] == user,"ACTOR_NOT_OWNED",403)
        # Never trust a previously read or caller-provided role for a mutation.
        role = self.role(room,actor)
        target = string(body.get("actorId"),100)
        subject = self.actor(target)
        # The public Cindy is a group fixture, not a member anyone can remove, ban, or re-role;
        # the group's assistant switch is the only way to turn it off.
        if self.is_assistant(room, target):
            check(action == "unban", "ROLE_REQUIRED", 403)
        managed = self.managed_room(room)
        if action == "invite":
            self.require_active_room(room)
            check(actor == user and self.actor(user)["kind"] == "human","FORBIDDEN",403)
            self.owned_bot(user,target)
            self.role(room,user)
            check(not self.banned(room,target),"MEMBER_BANNED",403)
            if managed:
                check(self.db.execute("SELECT 1 FROM control_bots WHERE project=? AND bot=?",(managed["project"],target)).fetchone(),"BOT_NOT_APPROVED",403)
            changed = self.db.execute("INSERT OR IGNORE INTO members VALUES(?,?,'member')",(room,target)).rowcount
            if changed:
                self.notify_members_changed(room,[target],[user])
            return {}
        if action in ("ban","unban"):
            check(role in ("owner","admin") and actor != target,"FORBIDDEN",403)
            if action == "unban":
                # Lifting a ban is not consent to rejoin and never restores old work or roles.
                changed = self.db.execute("DELETE FROM room_bans WHERE room=? AND actor=?",(room,target)).rowcount
                if changed:
                    self.notify_members_changed(room,[target],[user,subject["owner"]])
                return {}
            if self.banned(room,target):
                return {}
        current = self.role(room,target)
        check(current != "owner","OWNER_REQUIRED",403)
        if action == "role":
            check(role in ("owner","admin") and actor != target,"FORBIDDEN",403)
            value = body.get("role")
            check(value in ("admin","member"))
            if value != current:
                self.db.execute("UPDATE members SET role=? WHERE room=? AND actor=?",(value,room,target))
                self.notify_members_changed(room,[target],[subject["owner"],user])
            return {}
        if action == "leave":
            check(actor == target,"FORBIDDEN",403)
        else:
            own_bot = actor == user and subject["kind"] == "bot" and subject["owner"] == user
            check((role in ("owner","admin") and actor != target) or own_bot,"FORBIDDEN",403)
        removed = [target]
        if subject["kind"] == "human":
            removed.extend(r[0] for r in self.db.execute("SELECT a.id FROM members m JOIN actors a ON a.id=m.actor WHERE m.room=? AND a.owner=? AND a.kind='bot' ORDER BY a.id",(room,target)))
        if managed:
            # The project extension's control-plane leader must remain valid; there is no native leader migration yet.
            check(managed["leader"] not in removed,"PROJECT_LEADER_REQUIRED",409)
        if action == "ban":
            self.db.execute("INSERT INTO room_bans VALUES(?,?)",(room,target))
        for member in removed:
            self.db.execute("DELETE FROM members WHERE room=? AND actor=?",(room,member))
            self.work.revoke(room,member)
            # Revoked invitations never regain validity if the actor later rejoins.
            if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_invites'").fetchone():
                self.db.execute("UPDATE chat_invites SET revoked=1 WHERE room=? AND inviter=?",(room,member))
        self.notify_members_changed(room,removed,[user,subject["owner"]])
        return {}

    def transfer_room(self, room, user, actor, body):
        check(not self.direct_room(room),"FIXED_DIRECT_ROOM",403)
        check(not set(body)-{"operationId","actorId"})
        check(actor == user and self.actor(actor)["kind"] == "human" and self.role(room,actor) == "owner","OWNER_REQUIRED",403)
        check(not self.dissolution(room),"CONVERSATION_DISSOLVED",409)
        # Changing a project room's human owner independently of its project grants would split authority.
        check(not self.managed_room(room),"PROJECT_OWNER_TRANSFER_UNSUPPORTED",409)
        target = string(body.get("actorId"),100)
        check(target != actor and self.actor(target)["kind"] == "human","HUMAN_OWNER_REQUIRED",403)
        check(self.role(room,target) in ("admin","member"),"FORBIDDEN",403)
        self.db.execute("UPDATE members SET role='member' WHERE room=? AND actor=?",(room,actor))
        self.db.execute("UPDATE members SET role='owner' WHERE room=? AND actor=?",(room,target))
        self.notify_members_changed(room,[actor,target],[actor,target])
        return {}

    def message(self, room, message_id, viewer=None):
        row = self.db.execute("SELECT body FROM messages WHERE room=? AND id=?", (room, message_id)).fetchone()
        check(row, "MESSAGE_NOT_FOUND", 404)
        result = json.loads(row[0])
        if viewer is not None:
            self.add_reactions([result], viewer)
        return result

    def add_reactions(self, messages, viewer):
        if not messages:
            return
        by_id = {message["id"]: [] for message in messages}
        for message in messages:
            message["reactions"] = by_id[message["id"]]
        placeholders = ",".join("?" for _ in by_id)
        rows = self.db.execute(f"""SELECT message,emoji,count(*) AS total,
            max(actor=?) AS mine FROM message_reactions WHERE message IN ({placeholders})
            GROUP BY message,emoji ORDER BY message,emoji""", (viewer, *by_id))
        for row in rows:
            by_id[row["message"]].append({
                "emoji": row["emoji"], "count": row["total"], "me": bool(row["mine"])})

    def reactions(self, room, message_id, viewer, method, params):
        self.message(room, message_id)
        emoji = string(params.get("emoji"), 128)
        try:
            units = len(emoji.encode("utf-16-le")) // 2
        except UnicodeEncodeError:
            raise ApiError(400, "INVALID_PARAMS") from None
        check(units <= 128)
        if method == "GET":
            limit = natural(params.get("limit", 100), 100)
            check(limit > 0)
            rows = self.db.execute("""SELECT actor FROM message_reactions
                WHERE message=? AND emoji=? AND actor>? ORDER BY actor LIMIT ?""",
                (message_id, emoji, params.get("after", ""), limit))
            return [{"actor_id": row["actor"]} for row in rows]
        self.require_active_room(room)
        present = params.get("present")
        check(isinstance(present, bool))
        if present:
            change = self.db.execute("INSERT OR IGNORE INTO message_reactions VALUES(?,?,?)",
                                     (message_id, emoji, viewer))
        else:
            change = self.db.execute("DELETE FROM message_reactions WHERE message=? AND emoji=? AND actor=?",
                                     (message_id, emoji, viewer))
        if change.rowcount:
            self.emit("conversation:"+room, "reaction.changed", message_id, {"emoji": emoji, "present": present})
        return {}

    def post(self, room, actor, body, *, depth=0, origin=None, historical_at=None,
             mask_attribution=None, quiet=False, source_round="", acting_for=None):
        self.require_active_room(room)
        allowed = {"operationId", "content", "mentions", "threadRootId", "deferExecution",
                   "namedMentions", "mentionAudience", "mentionsAll", "planningMode"}
        check(not (set(body)-allowed), "UNSUPPORTED_CAPABILITY", 400)
        deferred = body.get("deferExecution", False)
        check(isinstance(deferred, bool), "INVALID_PARAMS", 400)
        # A held request belongs to a group arranging its answer; a private chat has one companion
        # and nothing to arrange.
        check(not (deferred and self.direct_room(room)), "UNSUPPORTED_CAPABILITY", 400)
        # The group discussion parity client names @everyone separately and says whether the
        # sender asked for an arrangement or the host judged one. This server runs no planner,
        # so the hint is validated and not stored; dispatch still follows the mentions list.
        mentions_all = body.get("mentionsAll")
        check(mentions_all is None or isinstance(mentions_all, bool), "INVALID_PARAMS", 400)
        planning = body.get("planningMode")
        check(planning is None or planning in ("explicit", "auto"), "INVALID_PARAMS", 400)
        check(not (self.direct_room(room) and (mentions_all is not None or planning is not None)),
              "UNSUPPORTED_CAPABILITY", 400)
        blocks = body.get("content")
        check(isinstance(blocks, list) and 0 < len(blocks) <= 32)
        a = self.actor(actor)
        text_limit = 16000 if a["kind"] == "bot" else 8000
        for block in blocks:
            check(isinstance(block, dict))
            if block.get("type") == "media":
                self.media.attach(room, actor, block)
                continue
            if block.get("type") == "card" and block.get("namespace") == "cindy.task":
                # §9: only the group's Cindy writes its live task card, on a running turn.
                self.check_card(room, actor, block)
                continue
            # The stock host retries without its optional work-record locator on INVALID_PARAMS.
            check(isinstance(block, dict) and set(block) == {"type","text"} and block["type"] == "text",
                  "INVALID_PARAMS", 400)
            string(block["text"], text_limit)
        check(sum(len(b["text"]) for b in blocks if b["type"] == "text") <= text_limit)
        mentions = body.get("mentions", [])
        check(isinstance(mentions, list) and len(mentions) <= 100)
        for mentioned in mentions:
            self.role(room, string(mentioned,100))
        named = body.get("namedMentions", [])
        check(isinstance(named, list) and len(named) <= 100 and all(isinstance(x,str) and 0 < len(x) <= 100 for x in named))
        audience = body.get("mentionAudience")
        check(audience is None or audience in ("humans", "bots", "everyone"))
        root = body.get("threadRootId")
        if root is not None:
            original = self.message(room, string(root, 100))
            check(original["threadRootId"] is None, "INVALID_THREAD")
        stamp, mid = now(), uid()
        self.db.execute("UPDATE rooms SET seq=seq+1,updated=? WHERE id=?", (stamp,room))
        seq = self.db.execute("SELECT seq FROM rooms WHERE id=?", (room,)).fetchone()[0]
        result = {"id": mid, "seq": str(seq), "authorId": actor,
                  "author": {"kind": a["kind"], "name": a["name"]}, "content": blocks,
                  "createdAt": historical_at or stamp, "deleted": False, "revision": 1, "threadRootId": root,
                  "mentions": list(dict.fromkeys(mentions)), "reactions": [], "replyCount": 0}
        if audience:
            result["mentionAudience"] = audience
        if mentions_all:
            # Every named companion is also the "@everyone" audience, which survives later
            # membership changes for readers that render the original intent.
            result["mentionsAll"] = True
        if mask_attribution:
            result["maskAttribution"] = mask_attribution
        if acting_for:
            # §9: a message the group's Cindy writes names the member it spoke for. Readers
            # use it to judge whose work the answer belongs to; the author stays plain Cindy.
            check(self.is_assistant(room, actor), "ASSISTANT_REQUIRED", 403)
            result["actingFor"] = {"actorId": acting_for,
                                   "name": self.actor(acting_for)["name"]}
        self.db.execute("INSERT INTO messages VALUES(?,?,?,?,?)", (room,mid,seq,root,encode(result)))
        if root:
            original["replyCount"] += 1
            self.db.execute("UPDATE messages SET body=? WHERE room=? AND id=?", (encode(original),room,root))
            self.emit("conversation:"+room, "message.updated", root, {"message": original})
        self.emit("conversation:"+room, "message.created", mid, {"message": result})
        if any(block.get("type") == "card" and block.get("namespace") == "cindy.task"
               for block in blocks):
            # A card reports on work already running: it never opens a turn or a round (§9).
            return result
        if historical_at is not None:
            return result
        if quiet:
            # A note on a running plan stays in the timeline but is delivered to that step,
            # not to every companion the way a fresh group message would be.
            if a["kind"] == "human":
                self.mask.took_over(room, actor)
            return result
        direct = self.direct_room(room)
        if not direct and depth == 0 and a["kind"] == "human":
            if not self.single_speaker:
                # A new person's message supersedes the discussion the group was in the middle
                # of (§4.2): its queued turns are withdrawn instead of answering an older
                # question. A §4.0 queue settles per message in start_talk instead.
                self.work.end_rounds(room)
            # It also ends an arrangement still being decided for an older request; that
            # request's two-minute fallback must not answer a question the group moved past.
            # This message's own hold, if any, is recorded below and is not touched.
            self.db.execute("""UPDATE message_deferrals SET released=?
                WHERE room=? AND released IS NULL""", (now(), room))
        if deferred:
            # The sender is arranging the answer: nobody is woken until the arrangement opens a
            # plan or releases the request through messages/{id}/continue.
            self.db.execute("INSERT INTO message_deferrals(room,message,created) VALUES(?,?,?)",
                            (room, mid, stamp))
            if a["kind"] == "human":
                self.mask.took_over(room, actor)
        elif direct:
            if actor == direct["owner"]:
                self.work.enqueue(room,result,depth,origin,targets=[direct["bot"]])
        else:
            # A person writing here speaks for themselves: their own stand-in steps back first.
            if a["kind"] == "human":
                self.mask.took_over(room, actor)
            if depth == 0 and a["kind"] == "human":
                # §4.2 opens a discussion round on a server that does not declare the queue;
                # §4.0 gives the same message one turn at a time and no automatic circles.
                self.start_replies(room, result)
            else:
                self.work.enqueue(room,result,depth,origin,source_round=source_round)
            if mask_attribution is None:
                self.mask.offer(room, result)
        return result

    def check_card(self, room, actor, block):
        """The group Cindy's live task card: she reports, and the server keeps it as sent."""
        check(self.is_assistant(room, actor), "ASSISTANT_REQUIRED", 403)
        check(block.get("type") == "card", "INVALID_PARAMS", 400)
        check(set(block) <= {"type", "namespace", "schemaRevision", "data", "fallback"},
              "UNSUPPORTED_CAPABILITY", 400)
        check(isinstance(block.get("namespace"), str) and 0 < len(block["namespace"]) <= 120,
              "INVALID_PARAMS", 400)
        check(type(block.get("schemaRevision")) is int and block["schemaRevision"] > 0,
              "INVALID_PARAMS", 400)
        check(isinstance(block.get("data"), dict), "INVALID_PARAMS", 400)
        check(len(encode(block)) <= 16000, "PAYLOAD_TOO_LARGE", 413)

    def post_as_assistant(self, room, bot, user, device, body):
        """A group's Cindy posts while running one of this member's turns (§9 cards)."""
        # Cindy's membership is not the requester's: the human whose turn this reports must
        # still be in the group before the assistant identity writes in their name.
        self.role(room, user)
        check(self.is_assistant(room, bot), "ASSISTANT_REQUIRED", 403)
        row = self.work.live_turn(room, bot, user, device)
        check(row is not None, "NO_ACTIVE_EXECUTION", 409)
        # The cards the desktop reports with carry no request of their own: no deferral, no
        # planner hint, nothing but the live task card and where it goes.
        check(set(body) <= {"operationId", "content", "mentions", "threadRootId"},
              "UNSUPPORTED_CAPABILITY", 400)
        blocks = body.get("content")
        check(isinstance(blocks, list) and len(blocks) == 1
              and isinstance(blocks[0], dict) and blocks[0].get("type") == "card"
              and blocks[0].get("namespace") == "cindy.task", "INVALID_PARAMS", 400)
        result = self.post(room, bot, body, acting_for=row["requested_by"])
        # Bind the card to the computer that ran this turn. A matching actingFor is not enough
        # to keep it current: another computer of the same account must not edit it (§9).
        self.db.execute(
            "INSERT OR REPLACE INTO message_card_devices(message,room,actor,device) VALUES(?,?,?,?)",
            (result["id"], room, user, device))
        return result

    def _card_edit(self, room, user, actor, message_id, device):
        """Authorize keeping one live task card current; shared with its receipt replay."""
        # The human whose turn the card reports must still be in the group. Cindy's own
        # membership is not the requester's membership.
        self.role(room, user)
        check(self.is_assistant(room, actor), "ASSISTANT_REQUIRED", 403)
        current = self.message(room, message_id)
        check(not current["deleted"], "MESSAGE_NOT_FOUND", 404)
        check(current["authorId"] == actor, "FORBIDDEN", 403)
        # The card reports on one member's turn: only that member's account keeps it current,
        # even though the message itself is written in Cindy's name.
        check((current.get("actingFor") or {}).get("actorId") == user, "FORBIDDEN", 403)
        # The account alone is not enough: a card is bound to the computer that posted it while
        # holding the turn, so another computer of the same account is refused (§9). Cards posted
        # without a device (non-device deployments) keep their actingFor-only compatibility.
        binding = self.db.execute(
            "SELECT device FROM message_card_devices WHERE message=? AND room=? AND actor=?",
            (message_id, room, user)).fetchone()
        check(binding is not None, "DEVICE_NOT_ASSIGNED", 403)
        if binding["device"] is not None:
            check(device is not None and device == binding["device"],
                  "DEVICE_NOT_ASSIGNED", 403)
        # Only the live task card is edited in place: an ordinary reply stays what its turn said.
        check(isinstance(current["content"], list) and len(current["content"]) == 1
              and current["content"][0].get("type") == "card"
              and current["content"][0].get("namespace") == "cindy.task",
              "INVALID_PARAMS", 400)
        return current

    def authorize_card_receipt(self, room, user, actor, parts, device, stored):
        """Authorize a card write before its idempotency receipt is disclosed.

        A stored receipt names the card message and the revision it reached. Returning it must
        not bypass the same group/actor/device/card checks a fresh write performs, including
        legitimate post-completion retries from the bound computer.
        """
        check(len(parts) >= 3 and parts[0] == "conversations" and parts[2] == "messages",
              "INVALID_PARAMS", 400)
        if len(parts) == 4:
            self._card_edit(room, user, actor, parts[3], device)
            return
        # Create: the stored result is the card message. A replay after the turn completed
        # still has its device binding, so the same requester/computer recovers the card.
        self.role(room, user)
        check(self.is_assistant(room, actor), "ASSISTANT_REQUIRED", 403)
        check(isinstance(stored, dict) and isinstance(stored.get("id"), str),
              "INVALID_PARAMS", 400)
        current = self.message(room, stored["id"])
        check(current["authorId"] == actor, "FORBIDDEN", 403)
        check((current.get("actingFor") or {}).get("actorId") == user, "FORBIDDEN", 403)
        binding = self.db.execute(
            "SELECT device FROM message_card_devices WHERE message=? AND room=? AND actor=?",
            (stored["id"], room, user)).fetchone()
        check(binding is not None, "DEVICE_NOT_ASSIGNED", 403)
        if binding["device"] is not None:
            check(device is not None and device == binding["device"],
                  "DEVICE_NOT_ASSIGNED", 403)
        check(isinstance(current["content"], list) and len(current["content"]) == 1
              and current["content"][0].get("type") == "card"
              and current["content"][0].get("namespace") == "cindy.task",
              "INVALID_PARAMS", 400)

    def edit_message(self, room, user, actor, message_id, body, device=None):
        """Edit a card its author posted, at the revision the client last saw (§9)."""
        check(set(body) == {"operationId", "expectedRevision", "content"},
              "UNSUPPORTED_CAPABILITY", 400)
        check(type(body["expectedRevision"]) is int, "INVALID_PARAMS", 400)
        current = self._card_edit(room, user, actor, message_id, device)
        check(current["revision"] == body["expectedRevision"], "EDIT_CONFLICT", 409,
              {"revision": current["revision"]})
        blocks = body["content"]
        check(isinstance(blocks, list) and len(blocks) == 1
              and isinstance(blocks[0], dict) and blocks[0].get("namespace") == "cindy.task",
              "INVALID_PARAMS", 400)
        self.check_card(room, actor, blocks[0])
        current["content"] = blocks
        current["revision"] += 1
        self.db.execute("UPDATE messages SET body=? WHERE room=? AND id=?",
                        (encode(current), room, message_id))
        self.emit("conversation:"+room, "message.updated", message_id, {"message": current})
        return {"revision": current["revision"]}

    def continue_message(self, room, user, actor, message_id, body):
        """Release a request the sender held for an arrangement, exactly once.

        The desktop client posts an unaddressed group request with `deferExecution: true`, asks
        its planner whether the work needs steps, then either opens a plan from that message or
        calls this route so the ordinary chat rules answer it. A plan consumes the hold, so a
        late or repeated release never queues a second, unplanned turn.
        """
        self.require_active_room(room)
        check(not self.direct_room(room), "GROUP_REQUIRED", 400)
        check(set(body) <= {"operationId", "automatic"}, "INVALID_PARAMS", 400)
        check(isinstance(body.get("automatic", False), bool), "INVALID_PARAMS", 400)
        message = self.message(room, message_id)
        check(not message.get("deleted"), "INVALID_PARAMS", 400)
        row = self.db.execute("SELECT * FROM message_deferrals WHERE room=? AND message=?",
                              (room, message_id)).fetchone()
        if row is None or (row["released"] is not None and self.work.has_round(room, message_id)):
            # §4.2: only a person starts another round. A delayed automatic release is never a
            # new user request, a companion cannot continue by itself, and a companion's own
            # message is not a discussion source.
            check(self.actor(actor)["kind"] == "human", "ROLE_REQUIRED", 403)
            check(self.actor(message["authorId"])["kind"] == "human", "INVALID_PARAMS", 400)
            self.role(room, actor)
            if body.get("automatic", False):
                return message
            if self.single_speaker:
                # §4.0 has no circles. An old client's 继续讨论 only asks the named companions,
                # or the first answering one, for one more ordinary turn; it never opens a queue.
                assistant = self.assistant_for(room)
                targets = message["mentions"] or ([assistant["id"]] if assistant is not None
                                                  else self.answering_bots(room)[:1])
                self.work.enqueue(room, message, 0, None, targets=targets, slot=uid())
                return message
            # Not a held request — or one that already ran the round its release opened: this is
            # 「继续讨论」 on a finished one (§4.2). Any member may continue it; the same
            # companions answer again in the same order, taking turns with a fresh quota. A
            # click while such a round still runs changes nothing. A request a plan consumed
            # (released, no round) stays with its plan instead.
            self.work.continue_discussion(room, message)
            return message
        role = self.role(room, actor)
        check(actor == message["authorId"] or role in ("owner", "admin"), "ROLE_REQUIRED", 403)
        if row["released"] is not None:
            return message
        self.db.execute("UPDATE message_deferrals SET released=? WHERE room=? AND message=?",
                        (now(), room, message_id))
        # A plan owns this request now; only a released request wakes companions.
        if not self.db.execute("SELECT 1 FROM group_plans WHERE room=? AND source=?",
                               (room, message_id)).fetchone():
            self.start_replies(room, message)
            self.mask.offer(room, message)
        return message

    def cancel_planning(self, room, user, actor, message_id, body):
        """Stop a held request from being arranged or answered later.

        The parity desktop posts here when a newer message or a stop replaces the arrangement
        it was deciding, when an explicit 安排分工 fails, and when a round stops while the
        planner still runs. The message stays in the timeline, but it must not open a plan, wake
        companions, or fall back to an ordinary turn two minutes later. The client retries a
        failed cancel until it lands and re-sends the same operation afterwards, so an already
        released or never held request answers success instead of an error.
        """
        self.require_active_room(room)
        check(not self.direct_room(room), "GROUP_REQUIRED", 400)
        check(set(body) <= {"operationId", "failed"}, "INVALID_PARAMS", 400)
        check(isinstance(body.get("failed", False), bool), "INVALID_PARAMS", 400)
        message = self.message(room, message_id)
        check(not message.get("deleted"), "INVALID_PARAMS", 400)
        role = self.role(room, actor)
        check(actor == message["authorId"] or role in ("owner", "admin"), "ROLE_REQUIRED", 403)
        row = self.db.execute("SELECT * FROM message_deferrals WHERE room=? AND message=?",
                              (room, message_id)).fetchone()
        if row is None:
            # Not a held request: nothing to cancel, and a retry must not fail.
            return {}
        if self.db.execute("SELECT 1 FROM group_plans WHERE room=? AND source=?",
                           (room, message_id)).fetchone():
            # A plan already owns the request; stopping it is a plan action, not this route.
            return {}
        if row["released"] is None:
            self.db.execute("""UPDATE message_deferrals SET released=?
                WHERE room=? AND message=? AND released IS NULL""", (now(), room, message_id))
        # The two-minute fallback may already have queued an ordinary answer (or a stand-in
        # reply). Withdraw what has not started; a running turn is stopped through executors.
        rows = self.db.execute("""SELECT id,bot FROM group_work
            WHERE room=? AND source=? AND plan='' AND status='queued'""",
            (room, message_id)).fetchall()
        for work in rows:
            self.work.finish(room, work["bot"], work["id"], "cancelled", ends_round=True)
        # A fallback release may already have opened this request's round, and its first turn
        # can be running; stopping the arrangement must stop that turn too, not just the queue.
        self.work.cancel_source_round(room, message_id)
        return {}

    def release_due_deferrals(self, seconds=120):
        """A held request falls back to an ordinary one when its arrangement never resolves.

        The pinned desktop holds a request while it decides on a plan, and the server it was
        written against only delayed that execution for two minutes. A crashed or abandoned
        decision must not strand the message, so the next request after the delay releases it;
        a plan that already owns the message keeps it silent.
        """
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat(
            timespec="milliseconds").replace("+00:00", "Z")
        rows = self.db.execute("""SELECT d.room,d.message FROM message_deferrals d
            JOIN messages m ON m.id=d.message
            WHERE d.released IS NULL AND d.created<=?
            ORDER BY CAST(m.seq AS INTEGER) DESC""", (cutoff,)).fetchall()
        if not rows:
            return 0
        released = 0
        with self.transaction(True):
            for row in rows:
                changed = self.db.execute("""UPDATE message_deferrals SET released=?
                    WHERE room=? AND message=? AND released IS NULL""",
                    (now(), row["room"], row["message"]))
                if not changed.rowcount:
                    continue
                message = self.message(row["room"], row["message"])
                if message.get("deleted"):
                    continue
                if self.db.execute("SELECT 1 FROM group_plans WHERE room=? AND source=?",
                                   (row["room"], row["message"])).fetchone():
                    continue
                try:
                    self.require_active_room(row["room"])
                except ApiError:
                    continue
                if self.work.has_active_round(row["room"]):
                    # A newer message already opened a round; an older held request must not
                    # run a second one beside it (§4.2: one question at a time).
                    continue
                self.start_replies(row["room"], message)
                self.mask.offer(row["room"], message)
                released += 1
        return released

    def import_direct(self, room, user, body):
        direct = self.direct_room(room)
        check(direct and direct["owner"] == user,"FORBIDDEN",403)
        batch = body.get("messages")
        check(set(body) == {"messages","operationId"} and isinstance(batch,list) and 0 < len(batch) <= 50)
        count = 0
        for entry in batch:
            check(isinstance(entry,dict) and set(entry) == {"sourceId","authorId","createdAt","content"})
            source = string(entry["sourceId"],200)
            check(entry["authorId"] in (user,direct["bot"]),"INVALID_IMPORT_AUTHOR",403)
            stamp = string(entry["createdAt"],40)
            try:
                parsed = datetime.fromisoformat(stamp)
                check(parsed.utcoffset() is not None)
            except (ValueError,OverflowError):
                raise ApiError(400,"INVALID_IMPORT_DATE") from None
            fingerprint = digest(encode(entry))
            known = self.db.execute("SELECT fingerprint FROM companion_imports WHERE room=? AND source=?",(room,source)).fetchone()
            if known:
                check(known[0] == fingerprint,"IMPORT_SOURCE_CONFLICT",409)
                continue
            message = self.post(room,entry["authorId"],{"content":entry["content"]},historical_at=stamp)
            self.db.execute("INSERT INTO companion_imports VALUES(?,?,?,?)",(room,source,message["id"],fingerprint))
            count += 1
        return {"imported":count}

    def search(self, room, query, viewer):
        term = string(query.get("q"),200,True).casefold()
        limit = natural(query.get("limit",50),100)
        check(limit > 0)
        before = natural(query.get("before",2**63-1))
        rows = self.db.execute("""SELECT body FROM messages WHERE room=? AND seq<?
            AND coalesce(json_extract(body,'$.deleted'),0)=0 AND EXISTS (
              SELECT 1 FROM json_each(body,'$.content') b
              WHERE json_extract(b.value,'$.type')='text'
                AND instr(unicode_fold(json_extract(b.value,'$.text')),?)>0)
            ORDER BY seq DESC LIMIT ?""",(room,before,term,limit))
        result = [json.loads(r[0]) for r in rows]
        self.add_reactions(result,viewer)
        return result

    def page(self, room, query, viewer=None):
        size = natural(query.get("limit", 100), 100)
        check(size > 0)
        before = natural(query.get("before", 2**63-1))
        filters, params = ["room=?", "seq<?"], [room,before]
        if query.get("all") != "true":
            filters.append("root IS ?")
            params.append(query.get("threadRootId") or None)
        sql = "SELECT body FROM messages WHERE "+" AND ".join(filters)+" ORDER BY seq DESC LIMIT ?"
        messages = [json.loads(r[0]) for r in self.db.execute(sql, (*params,size))]
        if viewer is not None:
            self.add_reactions(messages, viewer)
        return messages

    def default_notification_scope(self, room):
        count = self.db.execute("""SELECT count(*) FROM members m JOIN actors a ON a.id=m.actor
            WHERE m.room=? AND a.kind='human'""", (room,)).fetchone()[0]
        return "mentions" if count >= 10 else "all"

    def snapshot(self, room, actor):
        row = self.db.execute("SELECT * FROM rooms WHERE id=?", (room,)).fetchone()
        reads = self.db.execute("""SELECT r.thread,r.seq,f.following,r.notification_mode FROM reads r
            LEFT JOIN thread_follows f ON f.room=r.room AND f.actor=r.actor AND f.thread=r.thread
            WHERE r.room=? AND r.actor=?""", (room,actor))
        view = self.room_view(row)
        result = {"room": view, "members": self.members(room,include_banned=True),
                  "messages": self.page(room, {"all":"true"}, actor), "cursor": str(self.cursor("conversation:"+room)),
                  "reads": [{"thread_key": r[0], "read_seq": str(r[1]),
                             **({"following": bool(r[2])} if r[2] is not None else {}),
                             **({"muted": r[3] == "none", "notification_scope": r[3] if r[3] in ("all", "mentions") else None} if r[0] == "main" and r[3] is not None else {})} for r in reads]}
        if self.group_assistant_device and view["kind"] == "group":
            # §9: each member sees their own computers and the one this group is bound to.
            result["assistantComputers"] = self.assistant_computers(actor)
            view["assistant_device_id"] = self.assistant_device_for(room, actor)
        return result

    def read(self, room, actor, body):
        check(not set(body)-{"operationId","readSeq","threadRootId","following","notificationMode"}, "UNSUPPORTED_CAPABILITY", 400)
        thread = body.get("threadRootId")
        if thread is not None:
            check(self.message(room, string(thread,100))["threadRootId"] is None, "INVALID_THREAD")
        seq = natural(body.get("readSeq"))
        head = self.db.execute("SELECT seq FROM rooms WHERE id=?", (room,)).fetchone()[0]
        check(seq <= head)
        if "notificationMode" in body:
            mode = body["notificationMode"]
            check(thread is None and "following" not in body and mode in ("all", "mentions", "none"), "INVALID_PARAMS", 400)
            check(self.actor(actor)["kind"] == "human", "FORBIDDEN", 403)
            check(not self.direct_room(room), "GROUP_REQUIRED", 400)
            self.db.execute("""INSERT INTO reads(room,actor,thread,seq,notification_mode) VALUES(?,?,'main',0,?)
                ON CONFLICT(room,actor,thread) DO UPDATE SET notification_mode=excluded.notification_mode""", (room,actor,mode))
        elif "following" in body:
            check(thread is not None and type(body["following"]) is bool, "INVALID_PARAMS",400)
            # Following changes only the subscription; a stale client must not move the read cursor.
            self.db.execute("INSERT OR IGNORE INTO reads(room,actor,thread,seq) VALUES(?,?,?,0)", (room,actor,thread))
            self.db.execute("""INSERT INTO thread_follows VALUES(?,?,?,?)
                ON CONFLICT(room,actor,thread) DO UPDATE SET following=excluded.following""",
                (room,actor,thread,int(body["following"])))
        else:
            self.db.execute("""INSERT INTO reads(room,actor,thread,seq) VALUES(?,?,?,?) ON CONFLICT(room,actor,thread)
                DO UPDATE SET seq=max(seq,excluded.seq)""", (room,actor,thread or "main",seq))
        read = self.db.execute("SELECT seq FROM reads WHERE room=? AND actor=? AND thread=?",
                               (room,actor,thread or "main")).fetchone()[0]
        result = {"readSeq": str(read), "threadRootId": thread}
        if thread is not None:
            follow = self.db.execute("SELECT following FROM thread_follows WHERE room=? AND actor=? AND thread=?",
                                     (room,actor,thread)).fetchone()
            if follow is not None:
                result["following"] = bool(follow[0])
        # Complete preference event for the original client cache; ordinary reads must not erase it.
        preference = self.db.execute("SELECT notification_mode FROM reads WHERE room=? AND actor=? AND thread=?",
                                     (room,actor,thread or "main")).fetchone()[0]
        result.update(following=result.get("following", False), muted=preference == "none",
                      notificationScope=preference if preference in ("all", "mentions") else None)
        self.emit("actor:"+actor,"read.changed",room,result)
        return result
