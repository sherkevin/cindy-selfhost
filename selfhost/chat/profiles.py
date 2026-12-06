"""Validate the display images a self-hosted deployment is prepared to serve."""
import os
import re
from urllib.parse import urlsplit

from store import check


def accepts_avatar(value, *, allow_data=False):
    if value is None:
        return True
    if not isinstance(value, str):
        return False
    # The original Web roster uploads a cropped PNG through the local Host. Keep the
    # stored value self-describing and bounded; never accept SVG or markup.
    if allow_data and re.fullmatch(r'data:image/(?:png|jpeg|webp);base64,[A-Za-z0-9+/=]+', value):
        return len(value) <= 300_000
    if len(value) > 2048:
        return False
    if re.fullmatch(r'cindy://avatar/(?:preset/)?[a-zA-Z0-9_-]{1,64}', value):
        return True
    # Only accept remote image URLs when an administrator serves assets at an explicit owned origin.
    base = os.environ.get("OPEN_CINDY_AVATAR_ORIGIN")
    if not base or not value.startswith(base + "/"):
        return False
    try:
        parsed, site = urlsplit(value), urlsplit(base)
        if (site.scheme != "https" or not site.hostname or site.path or site.query or site.fragment
                or site.username is not None or site.password is not None):
            return False
        return (parsed.scheme == site.scheme and parsed.netloc == site.netloc
                and not parsed.query and not parsed.fragment
                and re.fullmatch(r"/[a-zA-Z0-9_./-]+", parsed.path) is not None
                and not any(part in ("", ".", "..") for part in parsed.path.split("/")[1:]))
    except ValueError:
        return False


def update(store, user, ident, body):
    from store import now, string

    current = store.owned_bot(user, ident)
    check(set(body) == {"name","avatar","avatarSource"})
    name = string(body["name"], 100, True)
    avatar, source = body["avatar"], body["avatarSource"]
    check(accepts_avatar(avatar, allow_data=True), "UNSUPPORTED_AVATAR")
    check(source is None or (avatar and isinstance(source,str) and re.fullmatch("[0-9a-f]{64}",source)),
          "INVALID_AVATAR_SOURCE")
    previous = store.actor_view(current)
    if (previous["name"],previous["avatar"],previous["avatarSource"]) == (name,avatar,source):
        return previous
    store.db.execute("UPDATE actors SET name=? WHERE id=?", (name, ident))
    store.db.execute("""INSERT INTO actor_profiles VALUES(?,?,?) ON CONFLICT(actor) DO UPDATE
                        SET avatar=excluded.avatar,source=excluded.source""", (ident,avatar,source))
    stamp = now()
    # A direct conversation uses its partner's display name; group titles are chosen separately.
    store.db.execute("UPDATE rooms SET name=? WHERE id IN (SELECT room FROM companion_rooms WHERE bot=?)",
                     (name,ident))
    for row in store.db.execute("SELECT room FROM members WHERE actor=?", (ident,)):
        room = row[0]
        store.db.execute("UPDATE rooms SET updated=? WHERE id=?", (stamp,room))
        store.emit("conversation:"+room, "conversation.updated", room, {"actorId":ident})
    store.emit("actor:"+user, "actor.updated", ident)
    return store.actor_view(store.actor(ident))
