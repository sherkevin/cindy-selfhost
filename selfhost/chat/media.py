"""Group attachment records and a version-pinned, operator-owned S3 byte store."""
import asyncio
import hashlib
import hmac
import os
import re
import time
from urllib.parse import urlencode, urlsplit

from aiohttp import web

from store import ApiError, check, digest, encode, natural, string, uid


MAX_BYTES = 100 * 1024**2
UPLOAD_SECONDS = 15 * 60
READ_SECONDS = 60
LINK_SECONDS = 86400
IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")
SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_media (
    id TEXT PRIMARY KEY, room TEXT NOT NULL REFERENCES rooms(id), actor TEXT NOT NULL REFERENCES actors(id),
    op TEXT NOT NULL, fingerprint TEXT NOT NULL, name TEXT NOT NULL, mime TEXT NOT NULL,
    bytes INTEGER NOT NULL, created INTEGER NOT NULL, version TEXT, linked INTEGER NOT NULL DEFAULT 0,
    UNIQUE(room,actor,op)
);
CREATE INDEX IF NOT EXISTS chat_media_pending ON chat_media(actor,linked,created);
"""


class MediaRecords:
    def __init__(self, store):
        self.store, self.db = store, store.db
        self.db.executescript(SCHEMA)

    def get(self, room, media_id):
        row = self.db.execute("SELECT * FROM chat_media WHERE id=? AND room=?", (media_id,room)).fetchone()
        check(row, "MEDIA_NOT_FOUND", 404)
        return row

    def reserve(self, room, actor, body, quota, now):
        self.store.require_active_room(room)
        check(set(body) == {"operationId","name","type","size"})
        op = string(body["operationId"],200)
        name, mime, size = string(body["name"],255), string(body["type"],255), body["size"]
        check(not any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in name))
        check(re.fullmatch(r"[A-Za-z0-9!#$&^_.+%-]+/[A-Za-z0-9!#$&^_.+%-]+(?:;[ -~]+)?",mime))
        check(type(size) is int and 0 < size <= MAX_BYTES, "INVALID_MEDIA_SIZE")
        fingerprint = digest(encode([name,mime,size]))
        row = self.db.execute("SELECT * FROM chat_media WHERE room=? AND actor=? AND op=?", (room,actor,op)).fetchone()
        if row:
            check(row["fingerprint"] == fingerprint, "OPERATION_CONFLICT", 409)
            check(row["created"]+UPLOAD_SECONDS > now, "UPLOAD_EXPIRED", 410)
            return row
        pending = self.db.execute("SELECT count(*) FROM chat_media WHERE actor=? AND linked=0 AND created>?",
                                  (actor,now-LINK_SECONDS)).fetchone()[0]
        used = self.db.execute("SELECT coalesce(sum(bytes),0) FROM chat_media WHERE linked=1 OR created>?",
                               (now-LINK_SECONDS,)).fetchone()[0]
        check(pending < 64 and used+size <= quota, "MEDIA_QUOTA_EXCEEDED", 429)
        media_id = uid()
        self.db.execute("""INSERT INTO chat_media(id,room,actor,op,fingerprint,name,mime,bytes,created)
                        VALUES(?,?,?,?,?,?,?,?,?)""", (media_id,room,actor,op,fingerprint,name,mime,size,now))
        return self.get(room,media_id)

    def attach(self, room, actor, block):
        check(set(block) in ({"type","mediaId"},{"type","mediaId","caption"}))
        media_id = string(block["mediaId"],36)
        check(re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",media_id))
        row = self.get(room,media_id)
        check(row["version"] and (row["linked"] or row["actor"] == actor), "MEDIA_NOT_AVAILABLE", 403)
        check(row["linked"] or row["created"]+LINK_SECONDS > int(time.time()),"UPLOAD_EXPIRED",410)
        if "caption" in block:
            string(block["caption"],1024)
        self.db.execute("UPDATE chat_media SET linked=1 WHERE id=?", (row["id"],))


def service_url(value):
    parsed = urlsplit(value)
    if (not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in ("127.0.0.1","::1","localhost"))):
        raise ValueError("Expected an explicit HTTPS service or loopback HTTP address")
    return value.rstrip("/")


class ObjectStore:
    def __init__(self, env):
        import boto3
        from botocore.config import Config
        self.endpoint = service_url(env["OPEN_CINDY_S3_ENDPOINT"])
        self.public = service_url(env["OPEN_CINDY_MEDIA_BASE"])
        self.bucket = env["OPEN_CINDY_S3_BUCKET"]
        self.quota = int(env.get("OPEN_CINDY_MEDIA_QUOTA_BYTES", 2*1024**3))
        if not self.bucket or not env["OPEN_CINDY_S3_ACCESS_KEY"] or not env["OPEN_CINDY_S3_SECRET_KEY"] or self.quota <= 0:
            raise ValueError("Bucket, operator credentials and a positive logical quota are required")
        self.s3 = boto3.client("s3",endpoint_url=self.endpoint, region_name=env.get("OPEN_CINDY_S3_REGION","us-east-1"),
                               aws_access_key_id=env["OPEN_CINDY_S3_ACCESS_KEY"],
                               aws_secret_access_key=env["OPEN_CINDY_S3_SECRET_KEY"],
                               verify=env.get("OPEN_CINDY_S3_CA_FILE") or True,
                               config=Config(signature_version="s3v4",connect_timeout=5,read_timeout=25,
                                             retries={"total_max_attempts":2},s3={"addressing_style":"path"}))

    def key(self, row):
        return {"Bucket":self.bucket,"Key":"cindy-chat/v1/"+row["id"]}

    def upload(self, row, now):
        params = {**self.key(row),"ContentLength":row["bytes"],"ContentType":row["mime"]}
        return self.s3.generate_presigned_url("put_object",Params=params,ExpiresIn=row["created"]+UPLOAD_SECONDS-now)

    def seal(self, row):
        head = self.s3.head_object(**self.key(row))
        check(head["ContentLength"] == row["bytes"] and head["ContentType"] == row["mime"],
              "MEDIA_METADATA_MISMATCH",409)
        version = head.get("VersionId")
        check(version and version != "null", "S3_VERSIONING_REQUIRED", 503)
        return version

    def open(self, row, byte_range):
        params = dict(self.key(row), VersionId=row["version"])
        if byte_range:
            params["Range"] = byte_range
        return self.s3.get_object(**params)

    def obsolete_versions(self, row):
        key = self.key(row)
        versions = self.s3.get_paginator("list_object_versions")
        for page in versions.paginate(Bucket=self.bucket,Prefix=key["Key"]):
            for item in page.get("Versions",[]) + page.get("DeleteMarkers",[]):
                if item["Key"] == key["Key"] and (not row["linked"] or item["VersionId"] != row["version"]):
                    yield {**key,"VersionId":item["VersionId"]}


def install_media(app, store, objects=None):
    if objects is None and "OPEN_CINDY_S3_ENDPOINT" in os.environ:
        objects = ObjectStore(os.environ)
    sign_key = hmac.digest(store.auth.key,b"cindy-selfhost:group-media-read:v1",hashlib.sha256)

    def auth(request, room):
        scheme, _, secret = request.headers.get("Authorization","").partition(" ")
        check(scheme.lower() == "bearer", "INVALID_TOKEN",401)
        user = store.authenticate(secret)
        actor = request.headers.get("X-Chat-Actor",user)
        check(store.actor(actor)["owner"] == user, "ACTOR_NOT_OWNED",403)
        store.role(room,actor)
        return actor

    def sign(room, media_id, actor, expires):
        return hmac.new(sign_key,encode([room,media_id,actor,expires]).encode(),hashlib.sha256).hexdigest()

    def runner_media(room, actor, messages, now=None):
        """Short-lived grants for the images attached to one runner's trigger.

        The runner is a service, so it cannot use a person's bearer token.  This
        helper is installed by the media module and called by the runner context
        after the lease and membership checks.  Every item is re-authorized for
        this room, this companion and the linked message; a missing or unlinked
        attachment is returned as a stable error instead of being silently
        dropped.  Signed URLs are not persisted anywhere.
        """
        now = int(time.time()) if now is None else int(now)
        result = []
        for message in messages if isinstance(messages, list) else []:
            content = message.get("content") if isinstance(message, dict) else None
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict) or block.get("type") != "media":
                    continue
                media_id = block.get("mediaId")
                if (not isinstance(media_id, str) or
                        not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", media_id)):
                    continue
                item = {"mediaId": media_id}
                caption = block.get("caption")
                if isinstance(caption, str) and caption:
                    item["caption"] = caption[:1024]
                try:
                    check(objects is not None, "MEDIA_STORAGE_UNAVAILABLE", 503)
                    row = store.media.get(room, media_id)
                    check(row["version"] and (row["linked"] or row["actor"] == actor),
                          "MEDIA_NOT_AVAILABLE", 403)
                    check(row["linked"] or row["created"]+LINK_SECONDS > now,
                          "UPLOAD_EXPIRED", 410)
                    store.role(room, actor)
                    absolute_type = row["mime"].split(";",1)[0].lower()
                    if absolute_type not in IMAGE_TYPES:
                        # Non-image attachments remain usable by other product
                        # paths; only an unsupported image blocks the image turn.
                        item.update({"name":row["name"],"type":absolute_type,"size":row["bytes"]})
                        if absolute_type.startswith("image/"):
                            item["error"] = "MEDIA_UNSUPPORTED"
                        result.append(item)
                        continue
                    expires = now+READ_SECONDS
                    params = urlencode({"actor":actor,"expires":expires,
                                        "signature":sign(room,media_id,actor,expires)})
                    item.update({"name":row["name"],"type":absolute_type,"size":row["bytes"],
                                 "url":f"{objects.public}/selfhost/media/{room}/{media_id}?{params}"})
                except ApiError as error:
                    # A companion that is no longer a member gets the same stable
                    # unavailable result as any other denied attachment.
                    item["error"] = "MEDIA_NOT_AVAILABLE" if error.status == 403 else error.code
                    item["status"] = error.status
                result.append(item)
        return result

    # The runner context is installed after media; keep this additive and opt-in so
    # unit tests that construct Store directly still work as a text-only service.
    store.media.runner_media = runner_media

    async def storage(method, *args):
        try:
            from botocore.exceptions import BotoCoreError, ClientError
        except ImportError:
            # An injected object-store fixture does not need boto3.  Production
            # ObjectStore still fails at construction without the media extras.
            class BotoCoreError(Exception):
                pass
            class ClientError(Exception):
                pass
        try:
            return await asyncio.to_thread(method,*args)
        except ClientError as exc:
            status = exc.response.get("ResponseMetadata",{}).get("HTTPStatusCode")
            if status == 404:
                raise ApiError(404,"MEDIA_BYTES_NOT_FOUND") from None
            if status == 416:
                raise ApiError(416,"INVALID_RANGE") from None
            raise ApiError(503,"OBJECT_STORE_UNAVAILABLE") from None
        except BotoCoreError:
            raise ApiError(503,"OBJECT_STORE_UNAVAILABLE") from None

    async def metadata(request):
        room = request.match_info["room"]
        media_id = request.match_info.get("media")
        actor = auth(request,room)
        check(objects is not None, "MEDIA_STORAGE_UNAVAILABLE",503)
        now = int(time.time())
        if request.method == "GET":
            row = store.media.get(room,media_id)
            check(row["version"] and (row["linked"] or row["actor"] == actor), "MEDIA_NOT_AVAILABLE",403)
            check(row["linked"] or row["created"]+LINK_SECONDS > now,"UPLOAD_EXPIRED",410)
            expires = now+READ_SECONDS
            params = urlencode({"actor":actor,"expires":expires,"signature":sign(room,media_id,actor,expires)})
            result = {"name":row["name"],"type":row["mime"],"size":row["bytes"],
                      "url":f"{objects.public}/selfhost/media/{room}/{media_id}?{params}"}
        else:
            check(request.content_type == "application/json","INVALID_CONTENT_TYPE",415)
            try:
                body = await request.json()
            except (ValueError,UnicodeError,RecursionError):
                raise ApiError(400,"INVALID_JSON") from None
            check(isinstance(body,dict))
            with store.transaction(True):
                actor = auth(request,room)
                store.require_active_room(room)
                if not media_id:
                    row = store.media.reserve(room,actor,body,objects.quota,now)
                    return web.json_response({"id":row["id"],"uploadUrl":objects.upload(row,now)},
                                             headers={"Cache-Control":"no-store"})
                check(set(body) == {"operationId"})
                string(body["operationId"],200)
                row = store.media.get(room,media_id)
                check(row["actor"] == actor,"FORBIDDEN",403)
            if not row["version"]:
                check(row["created"]+UPLOAD_SECONDS > now,"UPLOAD_EXPIRED",410)
                version = await storage(objects.seal,row)
                with store.transaction(True):
                    auth(request,room)
                    store.require_active_room(room)
                    store.db.execute("UPDATE chat_media SET version=coalesce(version,?) WHERE id=?", (version,media_id))
            result = {"id":media_id}
        return web.json_response(result,headers={"Cache-Control":"no-store"})

    async def download(request):
        check(objects is not None, "MEDIA_STORAGE_UNAVAILABLE",503)
        room, media_id = request.match_info["room"],request.match_info["media"]
        actor = string(request.query.get("actor"),100)
        expires = natural(request.query.get("expires"))
        signature = request.query.get("signature","")
        check(signature.isascii() and int(time.time()) < expires and hmac.compare_digest(signature,sign(room,media_id,actor,expires)),
              "MEDIA_GRANT_INVALID",403)
        store.role(room,actor)
        row = store.media.get(room,media_id)
        check(row["version"] and (row["linked"] or row["actor"] == actor),"MEDIA_NOT_AVAILABLE",403)
        check(row["linked"] or row["created"]+LINK_SECONDS > int(time.time()),"UPLOAD_EXPIRED",410)
        byte_range = request.headers.get("Range")
        check(not byte_range or re.fullmatch(r"bytes=(?:[0-9]{1,19}-[0-9]{0,19}|-[0-9]{1,19})",byte_range),
              "INVALID_RANGE",416)
        obj = await storage(objects.open,row,byte_range)
        body = obj["Body"]
        try:
            store.role(room,actor)
            absolute_type = row["mime"].split(";",1)[0].lower()
            safe_image = absolute_type in ("image/png","image/jpeg","image/gif","image/webp","image/avif")
            headers = {"Accept-Ranges":"bytes","Content-Length":str(obj["ContentLength"]),
                       "Content-Type":absolute_type if safe_image else "application/octet-stream",
                       "Content-Disposition":"inline" if safe_image else "attachment",
                       "X-Content-Type-Options":"nosniff","Content-Security-Policy":"sandbox; default-src 'none'",
                       "Cache-Control":"private, no-store","Referrer-Policy":"no-referrer"}
            if "ContentRange" in obj:
                headers["Content-Range"] = obj["ContentRange"]
            response = web.StreamResponse(status=206 if "ContentRange" in obj else 200,headers=headers)
            await response.prepare(request)
            if request.method != "HEAD":
                while chunk := await asyncio.to_thread(body.read,128*1024):
                    await response.write(chunk)
            await response.write_eof()
            return response
        finally:
            body.close()

    async def link(request):
        room, media_id = request.match_info["room"],request.match_info["media"]
        check(request.content_type == "application/json","INVALID_CONTENT_TYPE",415)
        try:
            body = await request.json()
        except (ValueError,UnicodeError,RecursionError):
            raise ApiError(400,"INVALID_JSON") from None
        check(isinstance(body,dict) and set(body) == {"operationId"})
        string(body["operationId"],200)
        with store.transaction(True):
            actor = auth(request,room)
            store.require_active_room(room)
            row = store.media.get(room,media_id)
            check(row["actor"] == actor,"FORBIDDEN",403)
            check(row["op"] == body["operationId"],"OPERATION_CONFLICT",409)
            store.media.attach(room,actor,{"type":"media","mediaId":media_id})
        return web.json_response({"id":media_id},headers={"Cache-Control":"no-store"})

    path = "/v1/conversations/{room}/media"
    app.router.add_post(path,metadata)
    app.router.add_get(path+"/{media}",metadata,allow_head=False)
    app.router.add_post(path+"/{media}/complete",metadata)
    app.router.add_post(path+"/{media}/link",link)
    app.router.add_get("/selfhost/media/{room}/{media}",download)


def collect(store, objects, apply=False):
    # Synchronize with link transactions before choosing an expired record. Past the
    # link deadline, attachment validation prevents revival. Keep rows for late PUTs.
    now = int(time.time())
    cursor = 0
    scanned = obsolete = 0
    while True:
        with store.transaction(True):
            rows = list(store.db.execute("""SELECT rowid AS pos,* FROM chat_media WHERE rowid>? AND
                ((linked=1 AND created<=?) OR (linked=0 AND created<=?)) ORDER BY rowid LIMIT 100""",
                (cursor,now-UPLOAD_SECONDS,now-LINK_SECONDS)))
        if not rows:
            return {"scanned":scanned,"obsoleteVersions":obsolete,"applied":apply}
        cursor = rows[-1]["pos"]
        for row in rows:
            scanned += 1
            if row["linked"] and not row["version"]:
                raise RuntimeError("Linked attachment has no sealed version")
            for ref in objects.obsolete_versions(row):
                if apply:
                    objects.s3.delete_object(**ref)
                obsolete += 1


if __name__ == "__main__":
    import argparse
    import json
    from pathlib import Path
    from store import Store
    parser = argparse.ArgumentParser(description="Inspect obsolete versions in this chat service's configured bucket.")
    parser.add_argument("--db",required=True,type=Path)
    parser.add_argument("--apply",action="store_true",help="Delete only the reported scope of unused versions.")
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("The existing service database is required")
    store = Store(args.db)
    try:
        print(json.dumps(collect(store,ObjectStore(os.environ),args.apply)))
    finally:
        store.db.close()
