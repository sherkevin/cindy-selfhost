"""Loopback development server for the implemented Cindy group chat subset."""
import argparse
import asyncio
import json
import os
import re
import sqlite3
from pathlib import Path

from aiohttp import WSMsgType, web
from auth_http import install_auth
from media import install_media
from invitations import install_invitations
from profiles import update as update_actor_profile
from preferences import install_preferences
from supervisor import install_supervisor
from runner_api import install_runner
from auth import RateLimited

from store import ApiError, Store, check, digest, encode, natural, string


def route(store, user, actor, method, parts, query, body, device=None, desktop=False):
    if parts == ["executions","claim"] and method == "POST":
        return store.work.claim(actor, body, user, device)
    if parts == ["executions","availability"] and method == "POST":
        check(user == actor, "FORBIDDEN", 403)
        return store.work.availability(user, body, device)
    if parts == ["me"] and method == "GET":
        return {"actor": store.actor_view(store.actor(user)),
                # The device this person signed in with, so a desktop can name itself when it
                # claims a companion. An account key created by `init-user` has no device.
                "deviceId": device,
                # Both clients only offer 「群里的 Cindy」 when this names a valid actor;
                # it is the same Cindy in every group.
                **({"groupAssistantActorId": store.assistant_actor_id}
                   if store.group_assistant else {}),
                "capabilities": {"groupTeammateMentions": 1, "workAvailabilityVersion": 1,
                                 "groupLifecycleVersion":1,"conversationListStateVersion":1,
                                 # The personal proxy settings and the mention inbox a person reads.
                                 "personalMask": 1, "personalMentionHistory": 1,
                                 # A member may set their own name and picture for this group only.
                                 "groupMemberAvatar": 1,
                                 "groupNotificationSettings": 1,
                                 # Companions record the computer that runs them; the client
                                 # also needs this as a boolean, not a version number.
                                 "companionHome": True,
                                 # The desktop sends mentionsAll/planningMode, continues with
                                 # automatic, and cancels a planning hold on stop or failure.
                                 "groupDiscussionParity": 1,
                                 # §4.0: the server advances a turn-taking queue itself,
                                 # the first five turns without asking.
                                 **({"groupSingleSpeaker":1} if store.single_speaker else {}),
                                 # §9: every group carries one public Cindy. Without the
                                 # device capability the client offers no computer choice.
                                 **({"groupAssistant":1} if store.group_assistant else {}),
                                 # §9 device binding: without it a desktop offers no computer
                                 # choice and claims nothing for the group's Cindy.
                                 **({"groupAssistantDevice":1} if store.group_assistant_device else {}),
                                 **({"groupMemberInvites":1} if store.share_invites else {})}}
    if parts == ["conversation-list-state"] and method == "GET":
        return store.list_states(user,actor,query)
    if parts == ["changes"] and method == "GET":
        limit = natural(query.get("limit", 100), 100)
        check(limit > 0)
        return store.changes(user, query.get("scope"), query.get("after", 0), limit)
    if parts == ["profile","refresh"] and method == "POST":
        check(user == actor and not body, "INVALID_PROFILE_REFRESH", 403)
        # The authoritative personal identity and the chat actor share the same local row.
        return {"actor":store.actor_view(store.actor(user))}
    if len(parts) == 3 and parts[0] == "actors" and parts[2] == "profile" and method == "POST":
        check(user == actor, "FORBIDDEN", 403)
        return update_actor_profile(store,user,parts[1],body)
    if parts == ["actors"]:
        check(user == actor, "FORBIDDEN", 403)
        if method == "GET":
            return [store.actor_view(r) for r in store.db.execute("SELECT * FROM actors WHERE owner=?", (user,))]
        return store.register_bot(user, body)
    if method == "PATCH" and len(parts) == 2 and parts[0] == "actors":
        return store.set_home(user, parts[1], body, device)
    if parts == ["conversations"]:
        if method == "POST":
            check(actor == user, "FORBIDDEN", 403)
            return store.create_room(user, body, device=device, desktop=desktop)
        size = natural(query.get("limit", 100), 100)
        check(size > 0)
        rows = store.db.execute("""SELECT r.* FROM rooms r JOIN members m ON m.room=r.id
            WHERE m.actor=? AND r.id>? ORDER BY r.id LIMIT ?""", (actor,query.get("after",""),size))
        return [store.room_view(row) for row in rows]
    if method == "PATCH" and len(parts) == 2 and parts[0] == "conversations":
        room = parts[1]
        return store.update_room(room, actor, store.role(room, actor), body)
    if len(parts) < 3 or parts[0] != "conversations":
        raise ApiError(404, "NOT_FOUND")
    _, room, resource, *tail = parts
    if resource == "list-state" and not tail and method == "POST":
        return store.set_list_state(room,user,actor,body)
    role = store.participant(room, actor, parts)
    if resource == "assistant-device" and not tail and method == "POST":
        # §9: the member chooses which of their own computers runs the group's Cindy here.
        check(actor == user, "FORBIDDEN", 403)
        check(not set(body)-{"operationId","deviceId"}, "UNSUPPORTED_CAPABILITY")
        check("deviceId" in body, "INVALID_PARAMS")
        return store.bind_assistant_device(room, user, body["deviceId"])
    if resource == "executions" and len(tail) == 1 and method == "POST":
        return store.work.update(room, actor, tail[0], body, user)
    if resource == "executions" and len(tail) == 2 and tail[1] == "control" and method == "POST":
        epoch = query.get("runEpoch")
        return store.work.stop(room, user, actor, tail[0], body,
                               None if epoch is None else natural(epoch))
    if resource == "mentions" and tail == ["read"] and method == "POST":
        return store.mask.read(room,user,actor,body)
    if resource == "messages":
        if len(tail) == 2 and tail[1] == "continue" and method == "POST":
            return store.continue_message(room, user, actor, tail[0], body)
        if len(tail) == 2 and tail[1] == "cancel-planning" and method == "POST":
            return store.cancel_planning(room, user, actor, tail[0], body)
        if len(tail) == 2 and tail[1] == "reactions":
            return store.reactions(room, tail[0], actor, method, query if method == "GET" else body)
        if method == "GET" and len(tail) == 1:
            return store.message(room,tail[0],actor)
        if method == "PATCH" and len(tail) == 1:
            return store.edit_message(room, user, actor, tail[0], body, device)
        if not tail:
            if method == "GET":
                return store.page(room, query, actor)
            if actor != user and store.is_assistant_actor(actor):
                # §9: the group's Cindy writes job cards as it runs a member's turn.
                return store.post_as_assistant(room, actor, user, device, body)
            return store.post(room, actor, body)
    if not tail:
        if resource == "import" and method == "POST":
            check(actor == user,"FORBIDDEN",403)
            return store.import_direct(room,user,body)
        if resource == "search" and method == "GET":
            return store.search(room,query,actor)
        if resource == "members":
            return store.members(room,include_banned=True) if method == "GET" else store.change_member(room,user,actor,role,body)
        if resource == "nickname" and method == "POST":
            return store.member_cards.act(room,user,actor,body)
        if resource == "bot-access" and method == "POST":
            return store.set_bot_access(room,user,actor,body)
        if resource == "mask":
            return store.mask.state(room,user,actor) if method == "GET" else store.mask.act(room,user,actor,body)
        if resource == "mentions" and method == "GET":
            return store.mask.mentions(room,user,actor,query)
        if resource == "transfer" and method == "POST":
            return store.transfer_room(room,user,actor,body)
        if resource == "dissolve" and method == "POST":
            return store.dissolve_room(room,user,actor,body)
        if resource == "read" and method == "POST":
            return store.read(room,actor,body)
        if resource == "snapshot" and method == "GET":
            return store.snapshot(room,actor)
        if resource == "executions" and method == "GET":
            return store.work.list_room(room)
        if resource == "plans":
            if method == "GET":
                return store.plans.list(room, actor, query)
            if method == "POST":
                return store.plans.create(room, user, actor, body)
    if resource == "plans" and len(tail) == 2 and tail[1] == "messages" and method == "POST":
        return store.plans.comment(room, user, actor, tail[0], body)
    if resource == "plans" and len(tail) == 1 and method == "POST":
        return store.plans.act(room, user, actor, tail[0], body)
    raise ApiError(404, "NOT_FOUND")


@web.middleware
async def body_limits(request, handler):
    # Partner profile uploads need room for a bounded data image; the existing task import
    # keeps its 256 KiB route budget; every other route keeps the original 128 KiB ceiling.
    if re.fullmatch(r"/v1/actors/[^/]+/profile", request.path):
        limit = 512 * 1024
    elif re.fullmatch(r"/v1/conversations/[^/]+/import", request.path):
        limit = 256 * 1024
        # Give the existing direct-import route its original 256 KiB budget before any
        # middleware read; the clone retains a readable cached body for the handler.
        request = request.clone(client_max_size=limit)
    else:
        limit = 128 * 1024
    if request.content_length is not None:
        if request.content_length > limit:
            return web.json_response({"error": {"code": "PAYLOAD_TOO_LARGE"}}, status=413)
    elif request.method in ("POST", "PATCH"):
        body = await request.read()
        if len(body) > limit:
            return web.json_response({"error": {"code": "PAYLOAD_TOO_LARGE"}}, status=413)
    return await handler(request)


@web.middleware
async def errors(request, handler):
    try:
        return await handler(request)
    except RateLimited as error:
        return web.json_response({"error":{"code":error.code}},status=429,
                                 headers={"Retry-After":str(error.seconds),"Cache-Control":"no-store"})
    except ApiError as error:
        payload = {"error": {"code": error.code}}
        if error.details:
            payload["error"]["details"] = error.details
        return web.json_response(payload, status=error.status)
    except web.HTTPRequestEntityTooLarge:
        return web.json_response({"error": {"code": "PAYLOAD_TOO_LARGE"}}, status=413)
    except sqlite3.OperationalError as error:
        if "locked" not in str(error).lower():
            raise
        return web.json_response({"error": {"code": "RETRY_LATER"}}, status=503)


def build_app(path, *, delivery=None, region=None, objects=None, share_config=None):
    store = Store(path)
    app = web.Application(middlewares=[errors, body_limits], client_max_size=512*1024)
    sockets = set()

    async def handle(request):
        check(request.method in ("GET","POST","PATCH"), "METHOD_NOT_ALLOWED", 405)
        scheme, _, token = request.headers.get("Authorization","").partition(" ")
        check(scheme.lower() == "bearer", "INVALID_TOKEN", 401)
        user = store.authenticate(token)
        device = store.auth.device(token)
        # The desktop names itself on every call; a phone does not, and picks a computer later.
        desktop = request.headers.get("X-Chat-Desktop") == "1"
        actor = request.headers.get("X-Chat-Actor", user)
        actor_row = store.actor(actor)
        parts = request.match_info["resource"].split("/")
        # §9: a group's public Cindy belongs to no account. The member who asked runs its
        # turn on their own computer, so they may move executions as it - and nothing else.
        # Ordinary companions keep the strict owner check.
        assistant_act = actor_row["owner"] != user and store.is_assistant_actor(actor)
        # §9: the public Cindy may act only for the write operations that run or report one of
        # this member's turns. A read as Cindy is not a member's own read, so every read route
        # falls through to the ordinary human group membership check below.
        assistant_write = assistant_act and (
            (request.method == "POST" and parts == ["executions","claim"])
            or (request.method == "POST" and len(parts) == 4 and parts[0] == "conversations"
                and parts[2] == "executions")
            or (request.method == "POST" and len(parts) == 3 and parts[0] == "conversations"
                and parts[2] == "messages")
            or (request.method == "PATCH" and len(parts) == 4 and parts[0] == "conversations"
                and parts[2] == "messages")
        )
        check(actor_row["owner"] == user or assistant_write, "ACTOR_NOT_OWNED", 403)
        # A retired companion stops writing, even from a client that still holds its actor id.
        if request.method in ("POST", "PATCH"):
            check(not actor_row["disabled"], "ACTOR_DISABLED", 403)
        if request.method == "PATCH":
            check((len(parts)==2 and parts[0] in ("conversations","actors"))
                  or (len(parts)==4 and parts[0]=="conversations" and parts[2]=="messages"),
                  "METHOD_NOT_ALLOWED", 405)
        write = request.method in ("POST", "PATCH")
        private_state = parts == ["conversation-list-state"] or (len(parts)==3 and parts[0]=="conversations" and parts[2] in ("list-state","dissolve","mask","mentions"))
        response_headers = {"Cache-Control":"no-store"} if request.method == "PATCH" or private_state else None
        body = None
        refresh = parts == ["profile","refresh"]
        profile_write = len(parts) == 3 and parts[0] == "actors" and parts[2] == "profile"
        # A companion's home is its own compare-and-set; replaying it must re-run the comparison.
        home_write = request.method == "PATCH" and len(parts) == 2 and parts[0] == "actors"
        if write and refresh and not request.can_read_body:
            body = {}
        elif write:
            check(request.content_type == "application/json", "INVALID_CONTENT_TYPE", 415)
            try:
                body = await request.json()
            except (ValueError, UnicodeError, RecursionError):
                raise ApiError(400, "INVALID_JSON") from None
            check(isinstance(body,dict))
        # A request held for an arrangement falls back to an ordinary turn after two minutes,
        # the delay the pinned server applied; the next request performs that release.
        store.release_due_deferrals()
        receipt = write and not (refresh or profile_write or home_write) and parts not in (["executions","availability"], ["executions","claim"]) and not (
            len(parts) == 4 and parts[2] == "executions" and body.get("action") == "heartbeat")
        if receipt:
            operation = string(body.get("operationId"),200)
            fingerprint = digest(encode(body))
        with store.transaction(write):
            store.authenticate(token)
            # Check current room membership even for an old idempotency receipt.
            if len(parts) >= 2 and parts[0] == "conversations":
                if request.method == "POST" and len(parts)==3 and parts[2]=="list-state":
                    store.authorize_list_state(parts[1],user,actor)
                else:
                    role = store.participant(parts[1], actor, parts)
                    if request.method == "PATCH":
                        check(not store.dissolution(parts[1]),"CONVERSATION_DISSOLVED",409)
                        if len(parts) == 2:
                            # Room settings are a manager's compare-and-set; a message edit
                            # belongs to its author and is checked where it is applied.
                            check(not store.direct_room(parts[1]), "FIXED_DIRECT_ROOM", 403)
                            check(role in ("owner", "admin"), "FORBIDDEN", 403)
                    if request.method == "POST" and len(parts)==3 and parts[2]=="dissolve":
                        check(role=="owner","OWNER_REQUIRED",403)
            if assistant_write and write and len(parts) == 4 and parts[2] == "executions":
                # §9: a replay of an already-claimed turn must come from the same requester and
                # the same bound computer, even when it returns the stored receipt.
                store.work.authorize_assistant_execution(parts[1], actor, parts[3], user, device)
            if receipt:
                key = (actor,request.path,operation)
                previous = store.db.execute("SELECT hash,result FROM receipts WHERE actor=? AND path=? AND op=?",key).fetchone()
                if previous:
                    stored = json.loads(previous[1])
                    # A stored card receipt names a card and the revision it reached. Authorize
                    # the caller exactly as a fresh card write before disclosing it, so a
                    # receipt is never a way around the group/actor/device/card checks.
                    if assistant_write and len(parts) >= 3 and parts[0] == "conversations" and parts[2] == "messages":
                        store.authorize_card_receipt(parts[1], user, actor, parts, device, stored)
                    check(previous[0] == fingerprint, "OPERATION_CONFLICT", 409)
                    return web.json_response(stored,headers=response_headers)
            result = route(store,user,actor,request.method,parts,request.query,body,device,desktop)
            if receipt:
                store.db.execute("INSERT INTO receipts VALUES(?,?,?,?,?)",(*key,fingerprint,encode(result)))
        return web.json_response(result,headers=response_headers)

    async def live(request):
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=8192)
        await ws.prepare(request)
        sockets.add(ws)
        try:
            auth = await ws.receive_json(timeout=5)
            check(isinstance(auth,dict) and auth.get("type") == "auth", "INVALID_TOKEN", 401)
            token = auth.get("token")
            user = store.authenticate(token)
            await ws.send_json({"type":"ready", "actorId":user})
            subscriptions = {}
            while not ws.closed:
                try:
                    frame = await ws.receive(timeout=0.25)
                except asyncio.TimeoutError:
                    frame = None
                # Refresh and logout take effect on previously established sockets as well.
                store.authenticate(token)
                if frame:
                    if frame.type != WSMsgType.TEXT:
                        break
                    message = json.loads(frame.data)
                    check(isinstance(message,dict))
                    kind = message.get("type")
                    scope = string(message.get("scope"),128)
                    if kind == "subscribe":
                        check(scope in subscriptions or len(subscriptions) < 100, "TOO_MANY_SUBSCRIPTIONS")
                        after = natural(message.get("after",0))
                        store.changes(user,scope,after,1)
                        subscriptions[scope] = after
                    elif kind == "unsubscribe":
                        subscriptions.pop(scope,None)
                    elif kind != "ack":
                        raise ApiError(400,"UNSUPPORTED_FRAME")
                for scope, after in list(subscriptions.items()):
                    store.authenticate(token)
                    batch = store.changes(user, scope, after)
                    if batch["changes"]:
                        await ws.send_json({"type":"changes","scope":scope,**batch})
                        subscriptions[scope] = int(batch["cursor"])
        except (ApiError,ValueError,TypeError,asyncio.TimeoutError):
            await ws.close(code=1008, message=b"Invalid request or scope")
        finally:
            sockets.discard(ws)
        return ws

    async def shutdown(_app):
        await asyncio.gather(*(ws.close(code=1001) for ws in list(sockets)))

    async def cleanup(_app):
        store.db.close()
    app.router.add_get("/v1/ws", live)
    install_auth(app,store,delivery=delivery,region=region)
    install_media(app,store,objects)
    install_invitations(app,store,config=share_config,realm=region)
    install_supervisor(app,store)
    install_runner(app,store)
    install_preferences(app,store)
    app.router.add_route("*", "/v1/{resource:.*}", handle)
    app.on_shutdown.append(shutdown)
    app.on_cleanup.append(cleanup)
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    commands = parser.add_subparsers(dest="command",required=True)
    user = commands.add_parser("init-user")
    user.add_argument("name")
    email = commands.add_parser("init-email")
    email.add_argument("email")
    email.add_argument("name")
    bind = commands.add_parser("bind-email")
    bind.add_argument("actor")
    bind.add_argument("email")
    revoke = commands.add_parser("revoke-sessions")
    revoke.add_argument("actor")
    serve = commands.add_parser("serve")
    serve.add_argument("--port",type=int,default=3018)
    args = parser.parse_args()
    os.umask(0o077)
    args.db.parent.mkdir(parents=True,exist_ok=True)
    if args.command in ("init-user", "init-email", "bind-email", "revoke-sessions"):
        store = Store(args.db)
        try:
            if args.command == "init-user":
                result = store.create_user(args.name)
            elif args.command == "init-email":
                result = store.auth.enroll(args.email,args.name)
            elif args.command == "bind-email":
                result = store.auth.enroll(args.email,actor=args.actor)
            else:
                result = store.auth.revoke_all(args.actor)
            print(json.dumps(result))
        finally:
            store.db.close()
    else:
        web.run_app(build_app(args.db),host="127.0.0.1",port=args.port,access_log=None)


if __name__ == "__main__":
    main()
