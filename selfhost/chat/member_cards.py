"""A person's own name and picture in one group (本群昵称与本群头像).

These are group-scoped display values, kept apart from the account profile: changing a nickname
here never renames the account, never touches another group, and never rewrites the attribution
of an answer somebody's stand-in already gave. Only the person themselves, or the owner of one of
their own companions, may write it.

The server stores the projection and hands it out with the member list, which is where the
clients read names, avatars and mention candidates from. Message bodies keep the account name
they were written with; clients show the current roster name while the author is still a member.
"""
from profiles import accepts_avatar
from store import check, string

SCHEMA = """
CREATE TABLE IF NOT EXISTS member_cards (
    room TEXT NOT NULL REFERENCES rooms(id), actor TEXT NOT NULL REFERENCES actors(id),
    nickname TEXT, avatar TEXT, PRIMARY KEY(room,actor)
);
"""
NICKNAME_LIMIT = 40


def nickname(value):
    """Trimmed, or None for "use my account name again"."""
    if value is None:
        return None
    check(isinstance(value, str))
    value = value.strip()
    check(len(value) <= NICKNAME_LIMIT)
    check(not any(0xD800 <= ord(c) <= 0xDFFF for c in value))
    return value or None


class MemberCards:
    def __init__(self, store):
        self.store, self.db = store, store.db
        self.db.executescript(SCHEMA)

    def cards(self, room):
        return {row["actor"]: {"nickname": row["nickname"], "avatar": row["avatar"]}
                for row in self.db.execute("SELECT actor,nickname,avatar FROM member_cards WHERE room=?", (room,))}

    def act(self, room, user, actor, body):
        store = self.store
        check(not store.direct_room(room), "FIXED_DIRECT_ROOM", 403)
        store.require_active_room(room)
        check("nickname" in body or "avatar" in body)
        check(not set(body) - {"operationId", "actorId", "nickname", "avatar"})
        target = string(body.get("actorId"), 100)
        subject = store.actor(target)
        # Your own card, or the card of a companion you own. Never somebody else's.
        check(subject["owner"] == user, "ACTOR_NOT_OWNED", 403)
        store.role(room, target)
        values = {}
        if "nickname" in body:
            values["nickname"] = nickname(body["nickname"])
        if "avatar" in body:
            check(accepts_avatar(body["avatar"]), "UNSUPPORTED_AVATAR", 400)
            values["avatar"] = body["avatar"]
        current = self.db.execute("SELECT nickname,avatar FROM member_cards WHERE room=? AND actor=?",
                                  (room, target)).fetchone()
        merged = {key: (current[key] if current else None) for key in ("nickname", "avatar")}
        merged.update(values)
        if merged["nickname"] is None and merged["avatar"] is None:
            self.db.execute("DELETE FROM member_cards WHERE room=? AND actor=?", (room, target))
        else:
            self.db.execute("""INSERT INTO member_cards VALUES(?,?,?,?)
                ON CONFLICT(room,actor) DO UPDATE SET nickname=excluded.nickname,avatar=excluded.avatar""",
                            (room, target, merged["nickname"], merged["avatar"]))
        store.notify_members_changed(room, [target], [user])
        return {}
