"""Upstream group invitation and share-link endpoints on operator-owned origins."""
import base64
import json
import os
from pathlib import Path
import re
import secrets
from urllib.parse import urlsplit

from aiohttp import web

from store import ApiError, check, digest, encode, now, string

SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_invites (
    token_hash TEXT PRIMARY KEY, room TEXT NOT NULL REFERENCES rooms(id), inviter TEXT NOT NULL REFERENCES actors(id),
    op TEXT NOT NULL, sealed BLOB NOT NULL, revoked INTEGER NOT NULL DEFAULT 0, UNIQUE (room,inviter,op)
);
CREATE TABLE IF NOT EXISTS chat_invite_shares (
    id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE REFERENCES chat_invites(token_hash),
    account TEXT NOT NULL REFERENCES actors(id), summary TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chat_invite_accepts (
    account TEXT NOT NULL REFERENCES actors(id), op TEXT NOT NULL, token_hash TEXT NOT NULL REFERENCES chat_invites(token_hash),
    PRIMARY KEY(account,op)
);
CREATE TABLE IF NOT EXISTS room_invite_policy (
    room TEXT PRIMARY KEY REFERENCES rooms(id), member_invites INTEGER NOT NULL
);
"""
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
SHARE = re.compile(r"[A-Za-z0-9_-]{32}")
NO_STORE = {"Cache-Control":"no-store", "Referrer-Policy":"no-referrer","X-Content-Type-Options":"nosniff"}


class Invitations:
    def __init__(self, store, key, origins, realm):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        self.store, self.db, self.cipher = store, store.db, AESGCM(key)
        self.realm, self.origins = realm, {}
        if len(key) != 32 or realm not in ("cn","global"):
            raise ValueError("Expected a 256-bit invitation key and a known login realm")
        for location, base in origins.items():
            parsed = urlsplit(base)
            if location not in ("cn","global") or parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
                raise ValueError("Configure canonical HTTPS origins for invitation sharing")
            if parsed.netloc.lower() in self.origins:
                raise ValueError("Assign one landing-page region per share origin")
            self.origins[parsed.netloc.lower()] = (base,location)
        if not self.origins:
            raise ValueError("An owned share origin is required")
        self.db.executescript(SCHEMA)

    def members_may_invite(self, room):
        row = self.db.execute("SELECT member_invites FROM room_invite_policy WHERE room=?",(room,)).fetchone()
        return bool(row and row[0])

    def permit(self, room, actor):
        check(not self.store.direct_room(room),"FIXED_DIRECT_ROOM",403)
        role = self.store.role(room,actor)
        check(role in ("owner","admin") or self.members_may_invite(room),"FORBIDDEN",403)

    def by_token(self, token, *, active=True):
        check(isinstance(token,str) and TOKEN.fullmatch(token),"INVITATION_NOT_FOUND",404)
        row = self.db.execute("SELECT * FROM chat_invites WHERE token_hash=?",(digest(token),)).fetchone()
        check(row and (not active or not row["revoked"]),"INVITATION_NOT_FOUND",404)
        if active:
            role = self.db.execute("SELECT role FROM members WHERE room=? AND actor=?",(row["room"],row["inviter"])).fetchone()
            check(role and (role[0] in ("owner","admin") or self.members_may_invite(row["room"])),"INVITATION_NOT_FOUND",404)
        return row

    def unseal(self, row):
        sealed = row["sealed"]
        return self.cipher.decrypt(sealed[:12],sealed[12:],row["token_hash"].encode()).decode()

    def create(self, room, actor, op):
        self.permit(room,actor)
        row = self.db.execute("SELECT * FROM chat_invites WHERE room=? AND inviter=? AND op=?",(room,actor,op)).fetchone()
        if row:
            check(not row["revoked"],"INVITATION_NOT_FOUND",404)
            token = self.unseal(row)
        else:
            token = secrets.token_urlsafe(32)
            hashed, nonce = digest(token),secrets.token_bytes(12)
            sealed = nonce + self.cipher.encrypt(nonce,token.encode(),hashed.encode())
            self.db.execute("INSERT INTO chat_invites(token_hash,room,inviter,op,sealed) VALUES(?,?,?,?,?)",
                            (hashed,room,actor,op,sealed))
        return {"token":token,"expiresAt":None,"reusable":True}

    def preview(self, row, viewer):
        room = row["room"]
        members = self.store.members(room)
        return {"groupId":room,"name":self.db.execute("SELECT name FROM rooms WHERE id=?",(room,)).fetchone()[0],
                "inviterName":self.store.actor(row["inviter"])["name"],"joined":any(m["id"] == viewer for m in members),
                "expiresAt":None,"reusable":True,"avatar":None,"memberCount":len(members),
                "memberAvatars":[{"avatar":m["avatar"],"initial":m["name"][:1]} for m in members[:5]]}

    def accept(self, row, user, op):
        receipt = self.db.execute("SELECT token_hash FROM chat_invite_accepts WHERE account=? AND op=?",(user,op)).fetchone()
        if receipt:
            check(receipt[0] == row["token_hash"],"OPERATION_CONFLICT",409)
            self.store.role(row["room"],user)
        else:
            room = row["room"]
            changed = self.db.execute("INSERT OR IGNORE INTO members VALUES(?,?,'member')",(room,user)).rowcount
            if changed:
                self.db.execute("UPDATE rooms SET revision=revision+1,updated=? WHERE id=?",(now(),room))
                self.store.emit("conversation:"+room,"membership.changed",user)
                self.store.emit("actor:"+user,"membership.changed",room)
            self.db.execute("INSERT INTO chat_invite_accepts VALUES(?,?,?)",(user,op,row["token_hash"]))
        return {"groupId":row["room"]}

    def share(self, row, actor, user, reference, base):
        check(row["room"] == reference and row["inviter"] == actor,"FORBIDDEN",403)
        self.permit(reference,actor)
        preview = self.preview(row,actor)
        summary = {k:preview[k] for k in ("name","memberCount","memberAvatars")}
        summary["creatorName"] = self.store.actor(user)["name"]
        share = self.db.execute("SELECT id,account FROM chat_invite_shares WHERE token_hash=?",(row["token_hash"],)).fetchone()
        if share:
            check(share["account"] == user,"FORBIDDEN",403)
            key = share["id"]
        else:
            key = secrets.token_urlsafe(24)
            self.db.execute("INSERT INTO chat_invite_shares VALUES(?,?,?,?)",(key,row["token_hash"],user,encode(summary)))
        return {"schemaVersion":1,"kind":"chat-invite","includeAttribution":True,"shareId":key,"url":base+"/chat-invite/"+key}

    def by_share(self, key):
        check(SHARE.fullmatch(key),"INVITATION_NOT_FOUND",404)
        row = self.db.execute("""SELECT i.*,s.account,s.summary FROM chat_invites i JOIN chat_invite_shares s
             ON s.token_hash=i.token_hash WHERE s.id=?""",(key,)).fetchone()
        check(row,"INVITATION_NOT_FOUND",404)
        return row


def install_invitations(app, store, *, config=None, realm=None):
    if config is None:
        if "OPEN_CINDY_SHARE_KEY_FILE" not in os.environ:
            return
        raw = Path(os.environ["OPEN_CINDY_SHARE_KEY_FILE"]).read_text(encoding="ascii").strip()
        origins = {name:os.environ["OPEN_CINDY_SHARE_"+name.upper()] for name in ("cn","global")
                   if "OPEN_CINDY_SHARE_"+name.upper() in os.environ}
        config = base64.b64decode(raw,validate=True),origins
    service = Invitations(store,*config,realm or os.environ.get("OPEN_CINDY_AUTH_REGION","global"))
    store.share_invites = service

    def identity(request):
        scheme, _, token = request.headers.get("Authorization","").partition(" ")
        check(scheme.lower() == "bearer","INVALID_TOKEN",401)
        user = store.authenticate(token)
        actor = request.headers.get("X-Chat-Actor",user)
        check(store.actor(actor)["owner"] == user,"ACTOR_NOT_OWNED",403)
        return user, actor

    async def payload(request):
        check(request.content_type == "application/json","INVALID_CONTENT_TYPE",415)
        try:
            body = await request.json()
        except (ValueError,UnicodeError,RecursionError):
            raise ApiError(400,"INVALID_JSON") from None
        check(isinstance(body,dict))
        return body

    async def command(request):
        user,actor = identity(request)
        body = await payload(request)
        action = request.match_info.route.name
        with store.transaction(True):
            identity(request)
            room = request.match_info.get("room")
            if action == "invite-create":
                check(set(body) == {"operationId"})
                result = service.create(room,actor,string(body["operationId"],200))
            else:
                expected = {"token"} if action == "invite-preview" else {"token","operationId"}
                check(set(body) == expected)
                row = service.by_token(body["token"],active=action != "invite-revoke")
                if action == "invite-preview":
                    result = service.preview(row,actor)
                elif action == "invite-accept":
                    check(actor == user,"FORBIDDEN",403)
                    result = service.accept(row,user,string(body["operationId"],200))
                else:
                    role = store.role(room,actor)
                    check(role in ("owner","admin") or actor == row["inviter"],"FORBIDDEN",403)
                    check(row["room"] == room,"INVITATION_NOT_FOUND",404)
                    key = (actor,request.path,string(body["operationId"],200))
                    fingerprint = digest(encode(body))
                    old = store.db.execute("SELECT hash FROM receipts WHERE actor=? AND path=? AND op=?",key).fetchone()
                    check(not old or old[0] == fingerprint,"OPERATION_CONFLICT",409)
                    store.db.execute("UPDATE chat_invites SET revoked=1 WHERE token_hash=?",(row["token_hash"],))
                    result = {"revoked":True}
                    store.db.execute("INSERT OR IGNORE INTO receipts VALUES(?,?,?,?,?)",(*key,fingerprint,encode(result)))
        return web.json_response(result,headers=NO_STORE)

    def share_origin(request):
        origin = service.origins.get(request.host.lower())
        check(origin,"SHARE_ORIGIN_NOT_CONFIGURED",404)
        return origin

    async def publish(request):
        base,_ = share_origin(request)
        body = await payload(request)
        with store.transaction(True):
            user,_ = identity(request)
            actor = body.get("actorId")
            check(isinstance(actor,str) and store.actor(actor)["owner"] == user,"ACTOR_NOT_OWNED",403)
            check(body.get("kind") == "chat-invite" and body.get("includeAttribution") is True and
                  body.get("authRealm") == service.realm and body.get("region") in ("cn","global"))
            result = service.share(service.by_token(body.get("token")),actor,user,body.get("reference"),base)
        return web.json_response(result,headers=NO_STORE)

    async def resolve_share(request):
        share_origin(request)
        row = service.by_share(request.match_info["share"])
        check(not row["revoked"],"INVITATION_NOT_FOUND",404)
        return web.json_response({"token":service.unseal(row)},headers=NO_STORE)

    async def policy(request):
        body = await payload(request)
        check(set(body) == {"operationId","expectedRevision","allowMemberInvites"},"UNSUPPORTED_CAPABILITY")
        check(type(body["expectedRevision"]) is int and type(body["allowMemberInvites"]) is bool)
        room = request.match_info["room"]
        operation = string(body["operationId"],200)
        with store.transaction(True):
            _,actor = identity(request)
            check(not store.direct_room(room),"FIXED_DIRECT_ROOM",403)
            check(store.role(room,actor) in ("owner","admin"),"FORBIDDEN",403)
            key = (actor,request.path,operation)
            fingerprint = digest(encode(body))
            old = store.db.execute("SELECT hash,result FROM receipts WHERE actor=? AND path=? AND op=?",key).fetchone()
            if old:
                check(old["hash"] == fingerprint,"OPERATION_CONFLICT",409)
                return web.json_response(json.loads(old["result"]),headers=NO_STORE)
            rev = store.db.execute("SELECT revision FROM rooms WHERE id=?",(room,)).fetchone()[0]
            check(rev == body["expectedRevision"],"REVISION_CONFLICT",409)
            store.db.execute("INSERT INTO room_invite_policy VALUES(?,?) ON CONFLICT(room) DO UPDATE SET member_invites=excluded.member_invites",
                             (room,body["allowMemberInvites"]))
            store.db.execute("UPDATE rooms SET revision=revision+1,updated=? WHERE id=?",(now(),room))
            store.emit("conversation:"+room,"conversation.updated",room)
            result = {"revision":rev+1}
            store.db.execute("INSERT INTO receipts VALUES(?,?,?,?,?)",(*key,fingerprint,encode(result)))
        return web.json_response(result,headers=NO_STORE)

    async def notify(request):
        share_origin(request)
        user,_ = identity(request)
        row = service.by_share(request.match_info["share"])
        check(row["account"] == user,"FORBIDDEN",403)
        check(row["revoked"],"INVITATION_STILL_ACTIVE",409)
        return web.json_response({"revoked":True},headers=NO_STORE)

    from invite_page import install_page
    install_page(app,service,share_origin)
    path = "/v1/conversations/{room}/invite-links"
    app.router.add_post(path,command,name="invite-create")
    app.router.add_post(path+"/revoke",command,name="invite-revoke")
    app.router.add_post("/v1/invite-links/preview",command,name="invite-preview")
    app.router.add_post("/v1/invite-links/accept",command,name="invite-accept")
    app.router.add_patch("/v1/conversations/{room}",policy)
    app.router.add_post("/api/shares",publish)
    app.router.add_post("/api/chat-invites/{share}/token",resolve_share)
    app.router.add_post("/api/chat-invites/{share}/revoked",notify)
