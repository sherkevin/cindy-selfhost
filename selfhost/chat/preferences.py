"""Account-private preferences for the fixed v0.1.150 device directory.

The pinned desktop and mobile clients discover a self-hosted relay through the
Chat Server account preference keys `relay.offers.v1` and `relay.join.v1`.  The
wire contract is small and lives in the client, not in this service:

  GET  /v1/preferences[?key=<key>]  -> [{"key","value","revision"}, ...]
  POST /v1/preferences              -> {"key","value","revision"}

A write carries `{operationId, key, expectedRevision, value}`.  A stale
revision answers 409 `REVISION_CONFLICT` with the current revision, which the
client's update helper retries; repeating an operation id with the same body
returns the original result and with a different body answers
`OPERATION_CONFLICT`.  Every successful write appends an actor-scoped
`preference.changed` change so other devices of the same account re-read it.

This table is intentionally private to one account: the credential on the
request selects the actor.  `X-Chat-Actor` cannot redirect it to a bot or to
another account.
"""
import json

from aiohttp import web

from store import ApiError, check, digest, encode, now, string

SCHEMA = """
CREATE TABLE IF NOT EXISTS account_preferences (
    actor TEXT NOT NULL REFERENCES actors(id) ON DELETE CASCADE,
    key TEXT NOT NULL, value TEXT NOT NULL, revision INTEGER NOT NULL,
    updated TEXT NOT NULL, PRIMARY KEY(actor,key)
);
CREATE TABLE IF NOT EXISTS preference_receipts (
    actor TEXT NOT NULL, operation TEXT NOT NULL, fingerprint TEXT NOT NULL,
    result TEXT NOT NULL, PRIMARY KEY(actor,operation)
);
"""
MAX_KEY_LENGTH = 128
MAX_VALUE_BYTES = 64 * 1024
NO_STORE = {"Cache-Control": "no-store"}


def install_preferences(app, store):
    store.db.executescript(SCHEMA)

    def actor_of(request):
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        check(scheme.lower() == "bearer", "INVALID_TOKEN", 401)
        actor = store.authenticate(token)
        check(store.actor(actor)["kind"] == "human", "FORBIDDEN", 403)
        # The account preference is the person's own record.  A companion's actor
        # header must not borrow it, even though the companion belongs to the person.
        claimed = request.headers.get("X-Chat-Actor")
        check(not claimed or claimed == actor, "ACCOUNT_SCOPE_REQUIRED", 403)
        return actor

    def row_view(row):
        return {"key": row["key"], "value": json.loads(row["value"]), "revision": row["revision"]}

    async def preferences(request):
        actor = actor_of(request)
        if request.method == "GET":
            key = request.query.get("key")
            if key is None:
                rows = store.db.execute(
                    "SELECT key,value,revision FROM account_preferences WHERE actor=? ORDER BY key", (actor,)
                ).fetchall()
            else:
                check(isinstance(key, str) and 0 < len(key) <= MAX_KEY_LENGTH, "INVALID_KEY", 400)
                rows = store.db.execute(
                    "SELECT key,value,revision FROM account_preferences WHERE actor=? AND key=?", (actor, key)
                ).fetchall()
            return web.json_response([row_view(row) for row in rows], headers=NO_STORE)

        if request.method != "POST":
            raise ApiError(405, "METHOD_NOT_ALLOWED")
        check(request.content_type == "application/json", "INVALID_CONTENT_TYPE", 415)
        try:
            body = await request.json()
        except (ValueError, UnicodeError, RecursionError):
            raise ApiError(400, "INVALID_JSON") from None
        check(isinstance(body, dict))
        operation = string(body.get("operationId"), 200)
        key = body.get("key")
        check(isinstance(key, str) and 0 < len(key) <= MAX_KEY_LENGTH, "INVALID_KEY", 400)
        expected = body.get("expectedRevision")
        check(type(expected) is int and expected >= 0, "INVALID_REVISION", 400)
        value = body.get("value")
        try:
            encoded = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError, RecursionError):
            raise ApiError(400, "INVALID_VALUE") from None
        check(len(encoded.encode("utf-8")) <= MAX_VALUE_BYTES, "VALUE_TOO_LARGE", 413)
        fingerprint = digest(encode({"key": key, "expectedRevision": expected, "value": value}))
        with store.transaction(True):
            prior = store.db.execute(
                "SELECT fingerprint,result FROM preference_receipts WHERE actor=? AND operation=?", (actor, operation)
            ).fetchone()
            if prior:
                check(prior["fingerprint"] == fingerprint, "OPERATION_CONFLICT", 409)
                return web.json_response(json.loads(prior["result"]), headers=NO_STORE)
            row = store.db.execute(
                "SELECT revision FROM account_preferences WHERE actor=? AND key=?", (actor, key)
            ).fetchone()
            revision = row["revision"] if row else 0
            if revision != expected:
                raise ApiError(409, "REVISION_CONFLICT", {"revision": revision})
            result = {"key": key, "value": value, "revision": revision + 1}
            store.db.execute(
                """INSERT INTO account_preferences(actor,key,value,revision,updated) VALUES(?,?,?,?,?)
                   ON CONFLICT(actor,key) DO UPDATE SET value=excluded.value,
                       revision=excluded.revision, updated=excluded.updated""",
                (actor, key, encoded, revision + 1, now()),
            )
            store.db.execute(
                "INSERT INTO preference_receipts VALUES(?,?,?,?)", (actor, operation, fingerprint, encode(result))
            )
            store.emit("actor:" + actor, "preference.changed", key, {"key": key, "revision": revision + 1})
        return web.json_response(result, headers=NO_STORE)

    app.router.add_route("*", "/v1/preferences", preferences)
