"""Project-scoped out-of-room management extension for this self-hosted server."""
import argparse
import json
import os
import secrets
import time
from pathlib import Path

from aiohttp import web
from store import ApiError, Store, check, digest, encode, natural, now, string, uid


SCHEMA = """
CREATE TABLE IF NOT EXISTS control_projects (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, owner TEXT NOT NULL REFERENCES actors(id),
    publisher TEXT UNIQUE NOT NULL REFERENCES actors(id)
);
CREATE TABLE IF NOT EXISTS control_bots (
    project TEXT REFERENCES control_projects(id), bot TEXT REFERENCES actors(id),
    PRIMARY KEY(project,bot)
);
CREATE TABLE IF NOT EXISTS control_rooms (
    room TEXT PRIMARY KEY REFERENCES rooms(id), project TEXT NOT NULL REFERENCES control_projects(id),
    leader TEXT NOT NULL REFERENCES actors(id)
);
CREATE INDEX IF NOT EXISTS control_rooms_project ON control_rooms(project);
CREATE TABLE IF NOT EXISTS control_grants (
    id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES control_projects(id), name TEXT NOT NULL,
    role TEXT NOT NULL, token_hash TEXT UNIQUE, expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS control_reviewers (
    project TEXT REFERENCES control_projects(id), actor TEXT REFERENCES actors(id), PRIMARY KEY(project,actor)
);
CREATE TABLE IF NOT EXISTS control_tasks (
    id TEXT PRIMARY KEY, room TEXT NOT NULL REFERENCES control_rooms(room), target TEXT NOT NULL REFERENCES actors(id),
    source TEXT NOT NULL REFERENCES messages(id), grant_id TEXT NOT NULL REFERENCES control_grants(id),
    execution TEXT REFERENCES group_work(id), manual_state TEXT,
    created TEXT NOT NULL, resolved TEXT
);
CREATE INDEX IF NOT EXISTS control_tasks_room ON control_tasks(room);
CREATE TABLE IF NOT EXISTS control_reviews (
    id TEXT PRIMARY KEY, room TEXT NOT NULL REFERENCES control_rooms(room),
    subject TEXT NOT NULL, kind TEXT NOT NULL, reviewer TEXT NOT NULL, name TEXT NOT NULL,
    decision TEXT NOT NULL, note TEXT NOT NULL, evidence TEXT REFERENCES messages(id), created TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS control_reviews_room ON control_reviews(room,subject);
CREATE TABLE IF NOT EXISTS control_receipts (
    project TEXT NOT NULL, principal TEXT NOT NULL, path TEXT NOT NULL,
    op TEXT NOT NULL, hash TEXT NOT NULL, reply TEXT NOT NULL, PRIMARY KEY(project,principal,path,op)
);
"""


class Supervisor:
    def __init__(self, store):
        self.store, self.db = store, store.db
        self.db.executescript(SCHEMA)

    def project(self, pid):
        row = self.db.execute("SELECT * FROM control_projects WHERE id=?", (pid,)).fetchone()
        check(row, "PROJECT_NOT_FOUND", 404)
        return row

    def create_project(self, owner, name, bots):
        project, publisher = uid(), uid()
        check(self.store.actor(owner)["kind"] == "human", "HUMAN_OWNER_REQUIRED")
        bot_ids = {self.store.owned_bot(owner, bot)["id"] for bot in bots}
        # A service author has no credentials and cannot be selected by X-Chat-Actor on any account.
        self.db.execute("INSERT INTO actors(id,owner,kind,name,external) VALUES(?,?,'bot','External project dispatch',NULL)", (publisher,publisher))
        self.db.execute("INSERT INTO control_projects VALUES(?,?,?,?)", (project,string(name,100,True),owner,publisher))
        self.db.executemany("INSERT INTO control_bots VALUES(?,?)", [(project,bot) for bot in bot_ids])
        return {"projectId":project}

    def grant(self, project, name, role, days):
        self.project(project)
        check(role in ("reader","manager","reviewer") and 1 <= days <= 90)
        grant, secret, expires = uid(), "scp_"+secrets.token_urlsafe(48), int(time.time())+days*86400
        self.db.execute("INSERT INTO control_grants VALUES(?,?,?,?,?,?)",
                        (grant,project,string(name,100,True),role,digest(secret),expires))
        return {"grantId":grant,"projectId":project,"expiresAt":expires}, secret

    def add_reviewer(self, project, actor):
        self.project(project)
        check(self.db.execute("SELECT 1 FROM login_emails WHERE actor=?", (actor,)).fetchone(),
              "ENROLLED_EMAIL_IDENTITY_REQUIRED")
        self.db.execute("INSERT OR IGNORE INTO control_reviewers VALUES(?,?)", (project,actor))
        return {"projectId":project,"reviewerId":actor}

    def identity(self, project, token):
        check(token and len(token) <= 4096, "INVALID_CREDENTIAL", 401)
        if token.startswith("scp_"):
            grant = self.db.execute("""SELECT * FROM control_grants
                WHERE token_hash=? AND expires>?""", (digest(token),int(time.time()))).fetchone()
            check(grant, "INVALID_CREDENTIAL", 401)
            check(grant["project"] == project, "PROJECT_NOT_FOUND", 404)
            return {"id":grant["id"], "name":grant["name"], "role":grant["role"], "kind":"service"}
        account = self.store.auth.access(token)
        check(account, "INVALID_CREDENTIAL", 401)
        actor = account["actor"]
        reviewer = self.db.execute("SELECT 1 FROM control_reviewers WHERE project=? AND actor=?",
                                   (project,actor)).fetchone()
        if not reviewer:
            assigned = self.db.execute("""SELECT 1 FROM control_tasks t JOIN control_rooms r ON r.room=t.room
                WHERE r.project=? AND t.target=? AND t.execution IS NULL LIMIT 1""", (project,actor)).fetchone()
            check(assigned, "PROJECT_NOT_FOUND", 404)
        return {"id":actor,"name":self.store.actor(actor)["name"],"kind":"human",
                "role":"reviewer" if reviewer else "member"}

    def room(self, pid, rid):
        mapping = self.db.execute("SELECT * FROM control_rooms WHERE project=? AND room=?", (pid,rid)).fetchone()
        check(mapping, "ROOM_NOT_FOUND", 404)
        return mapping

    def teams(self, project):
        rows = self.db.execute("""SELECT a.* FROM actors a JOIN control_bots b ON a.id=b.bot
            WHERE b.project=? ORDER BY a.name,a.id""", (project,))
        return [self.store.actor_view(row) for row in rows]

    def create_room(self, project, body):
        bots = body.get("memberIds")
        check(isinstance(bots,list) and 0 < len(bots) <= 6 and all(isinstance(v,str) for v in bots))
        leader = string(body.get("leaderId"),100)
        check(leader in bots and len(bots) == len(set(bots)), "INVALID_TEAM")
        approved = {entry["id"] for entry in self.teams(project["id"])}
        check(set(bots) <= approved, "UNAPPROVED_TEAM", 403)
        room = self.store.create_room(project["owner"],{"kind":"group","name":body.get("name"),"participants":bots})["id"]
        # A control room exists for explicit dispatch to one member. An unaddressed message
        # there is context, not a question for every companion, so it answers no one.
        self.db.execute("""INSERT INTO room_settings(room,response_mode) VALUES(?,'mentioned')
            ON CONFLICT(room) DO UPDATE SET response_mode='mentioned'""", (room,))
        self.db.execute("INSERT INTO control_rooms VALUES(?,?,?)", (room,project["id"],leader))
        return {"roomId":room,"leaderId":leader}

    def dispatch(self, project, room, who, body):
        target = string(body.get("targetId"),100)
        self.store.role(room,target)
        check(not self.store.actor(target)["disabled"], "BOT_DISABLED", 409)
        text = string(body.get("text"),8000,True)
        internal = {"content":[{"type":"text","text":text}], "mentions":[target]}
        if body.get("threadRootId") is not None:
            internal["threadRootId"] = body["threadRootId"]
        message = self.store.post(room,project["publisher"],internal)
        execution = self.db.execute("SELECT id FROM group_work WHERE bot=? AND source=?",
                                    (target,message["id"])).fetchone()
        eid = execution[0] if execution else None
        task = eid or uid()
        self.db.execute("INSERT INTO control_tasks VALUES(?,?,?,?,?,?,?,?,NULL)",
                        (task,room,target,message["id"],who["id"],eid,None if eid else "awaiting_member",now()))
        return {"taskId":task,"executionId":eid,"sourceMessageId":message["id"],"targetId":target}

    def task(self, room, tid):
        row = self.db.execute("""SELECT t.*,g.name AS dispatcher,w.status AS status
            FROM control_tasks t JOIN control_grants g ON g.id=t.grant_id LEFT JOIN group_work w ON w.id=t.execution
            WHERE t.room=? AND t.id=?""", (room,tid)).fetchone()
        if row:
            return {"taskId":row["id"],"targetId":row["target"],"sourceMessageId":row["source"],
                    "executionId":row["execution"],"status":row["status"] or row["manual_state"],
                    "dispatchedBy":{"id":row["grant_id"],"name":row["dispatcher"],"kind":"service"},
                    "createdAt":row["created"],"resolvedAt":row["resolved"]}
        native = self.db.execute("SELECT * FROM group_work WHERE room=? AND id=?", (room,tid)).fetchone()
        check(native, "TASK_NOT_FOUND", 404)
        return {"taskId":tid,"targetId":native["bot"],"sourceMessageId":native["source"],"executionId":tid,
                "status":native["status"],"dispatchedBy":{"id":native["requested_by"],"kind":"chat_actor"},
                "createdAt":native["created"],"resolvedAt":None}

    def review(self, project, room, who, task, body):
        if who["kind"] == "human":
            check(self.db.execute("SELECT 1 FROM control_reviewers WHERE project=? AND actor=?",
                                  (project,who["id"])).fetchone(), "NOT_AUTHORIZED", 403)
            check(not self.db.execute("SELECT 1 FROM members WHERE room=? AND actor=?",
                                      (room,who["id"])).fetchone(), "INDEPENDENT_REVIEWER_REQUIRED", 403)
        decision = body.get("decision")
        check(decision in ("accepted","needs_changes","rejected"))
        check(decision != "accepted" or task["status"] == "completed", "TASK_NOT_COMPLETE", 409)
        note = string(body.get("note"),8000,True)
        evidence = body.get("evidenceMessageId")
        if evidence is not None:
            self.store.message(room,string(evidence,100))
        rid = uid()
        self.db.execute("INSERT INTO control_reviews VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (rid,room,task["taskId"],who["kind"],who["id"],who["name"],decision,note,evidence,now()))
        return {"reviewId":rid,"reviewerId":who["id"],"reviewerKind":who["kind"],"decision":decision}

    def page(self, resource, project, room, task, query):
        # Every entry and its cursor are read from the same room/project snapshot.
        size = natural(query.get("limit",50),100)
        check(size > 0)
        after = natural(query.get("after",0))
        if resource == "rooms":
            sql = """SELECT c.rowid AS cursor,c.room AS roomId,c.leader AS leaderId,r.name FROM control_rooms c
                JOIN rooms r ON r.id=c.room WHERE c.project=? AND c.rowid>? ORDER BY c.rowid LIMIT ?"""
            args = (project,)
        elif resource == "messages":
            sql = "SELECT seq AS cursor,body FROM messages WHERE room=? AND seq>? ORDER BY seq LIMIT ?"
            args = (room,)
        elif resource == "tasks":
            sql = "SELECT rowid AS cursor,id FROM control_tasks WHERE room=? AND rowid>? ORDER BY rowid LIMIT ?"
            args = (room,)
        elif resource == "executions":
            sql = "SELECT rowid AS cursor,* FROM group_work WHERE room=? AND rowid>? ORDER BY rowid LIMIT ?"
            args = (room,)
        else:
            sql = """SELECT rowid AS cursor,id AS reviewId,kind AS reviewerKind,reviewer AS reviewerId,
                name AS reviewerName,decision,note,evidence AS evidenceMessageId,created AS createdAt
                FROM control_reviews WHERE room=? AND subject=? AND rowid>? ORDER BY rowid LIMIT ?"""
            args = (room,task)
        rows = list(self.db.execute(sql,(*args,after,size+1)))
        items = []
        for row in rows[:size]:
            if resource == "messages":
                item = json.loads(row["body"])
            elif resource == "tasks":
                item = self.task(room,row["id"])
            elif resource == "executions":
                item = self.store.work.view(row)
            else:
                item = {k:row[k] for k in row.keys() if k != "cursor"}
            items.append(item)
        if resource == "messages":
            self.store.add_reactions(items, None)
        return {"items":items,"after":str(rows[len(items)-1]["cursor"] if items else after),"hasMore":len(rows)>size}


def install_supervisor(app, store):
    service = Supervisor(store)
    routes = {
        "catalog":("GET","/actors",None),
        "rooms":("GET","/rooms",None),
        "create":("POST","/rooms",{"name","memberIds","leaderId"}),
        "room":("GET","/rooms/{room}",None),
        "messages":("GET","/rooms/{room}/messages",None),
        "tasks":("GET","/rooms/{room}/tasks",None),
        "assign":("POST","/rooms/{room}/tasks",{"text","targetId","threadRootId"}),
        "executions":("GET","/rooms/{room}/executions",None),
        "task":("GET","/rooms/{room}/tasks/{task}",None),
        "resolve":("POST","/rooms/{room}/tasks/{task}/resolve",{"status"}),
        "reviews":("GET","/rooms/{room}/tasks/{task}/reviews",None),
        "review":("POST","/rooms/{room}/tasks/{task}/reviews",{"decision","note","evidenceMessageId"}),
    }

    def process(action, pid, rid, tid, who, project, mapping, task, query, body):
        if action == "catalog":
            return {"items":service.teams(pid)}
        if action == "create":
            return service.create_room(project,body)
        if action == "room":
            row = store.db.execute("SELECT * FROM rooms WHERE id=?", (rid,)).fetchone()
            return {"room":store.room_view(row),"leaderId":mapping["leader"],"members":store.members(rid)}
        if action == "assign":
            return service.dispatch(project,rid,who,body)
        if action == "task":
            return task
        if action == "review":
            return service.review(pid,rid,who,task,body)
        if action == "resolve":
            state = body.get("status")
            check(state in ("completed","failed"))
            updated = store.db.execute("""UPDATE control_tasks SET manual_state=?,resolved=?
                WHERE room=? AND id=? AND manual_state='awaiting_member'""", (state,now(),rid,tid)).rowcount
            check(updated, "TASK_ALREADY_RESOLVED", 409)
            return service.task(rid,tid)
        return service.page(action,pid,rid,tid,query)

    async def handle(request):
        action = request.match_info.route.name.removeprefix("supervisor-")
        pid, rid, tid = (request.match_info.get(k) for k in ("project","room","task"))
        auth = request.headers.get("Authorization","")
        token = auth[7:] if auth[:7].lower() == "bearer " else ""
        check("X-Chat-Actor" not in request.headers, "ACTOR_OVERRIDE_FORBIDDEN", 403)
        service.identity(pid,token)
        write = request.method == "POST"
        body = {}
        if write:
            check(request.content_type == "application/json", "INVALID_CONTENT_TYPE", 415)
            try:
                body = await request.json()
            except (ValueError,UnicodeError,RecursionError):
                raise ApiError(400,"INVALID_JSON") from None
            check(isinstance(body,dict) and not (set(body)-routes[action][2]-{"operationId"}))
            operation = string(body.get("operationId"),200)
        with store.transaction(write):
            who = service.identity(pid,token)
            if who["role"] == "member":
                check(action == "resolve","NOT_AUTHORIZED",403)
                eligible = store.db.execute("""SELECT 1 FROM control_tasks t JOIN control_rooms r ON r.room=t.room
                    JOIN members m ON m.room=t.room AND m.actor=t.target
                    WHERE r.project=? AND t.room=? AND t.id=? AND t.target=? AND t.execution IS NULL""",
                    (pid,rid,tid,who["id"])).fetchone()
                check(eligible,"TASK_NOT_FOUND",404)
            if action in ("create","assign"):
                check(who["role"] == "manager","NOT_AUTHORIZED",403)
            if action == "review":
                check(who["role"] in ("reviewer","manager"),"NOT_AUTHORIZED",403)
            if action == "resolve":
                check(who["kind"] == "human","PERSONAL_LOGIN_REQUIRED",403)
            project = service.project(pid)
            mapping = service.room(pid,rid) if rid else None
            task = service.task(rid,tid) if tid else None
            if action == "resolve":
                check(task["targetId"] == who["id"] and task["executionId"] is None, "NOT_ASSIGNEE", 403)
                store.role(rid,who["id"])
            if write:
                key = (pid,who["id"],request.path,operation)
                fingerprint = digest(encode(body))
                receipt = store.db.execute("""SELECT hash,reply FROM control_receipts
                    WHERE project=? AND principal=? AND path=? AND op=?""",key).fetchone()
                if receipt:
                    check(receipt["hash"] == fingerprint,"OPERATION_CONFLICT",409)
                    return web.json_response(json.loads(receipt["reply"]),headers={"Cache-Control":"no-store"})
            result = process(action,pid,rid,tid,who,project,mapping,task,request.query,body)
            if write:
                store.db.execute("INSERT INTO control_receipts VALUES(?,?,?,?,?,?)", (*key,fingerprint,encode(result)))
        return web.json_response(result,headers={"Cache-Control":"no-store"})

    for action,(method,path,fields) in routes.items():
        app.router.add_route(method,"/selfhost/v1/projects/{project}"+path,handle,name="supervisor-"+action)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",required=True,type=Path)
    sub = parser.add_subparsers(dest="action",required=True)
    project = sub.add_parser("init-project")
    project.add_argument("owner")
    project.add_argument("name")
    project.add_argument("--bot",action="append",default=[])
    grant = sub.add_parser("grant")
    grant.add_argument("project")
    grant.add_argument("name")
    grant.add_argument("--role",choices=["reader","reviewer","manager"],required=True)
    grant.add_argument("--days",type=int,default=30)
    grant.add_argument("--token-file",type=Path,required=True)
    revoke = sub.add_parser("revoke")
    revoke.add_argument("project")
    revoke.add_argument("grant")
    for cmd in ("allow-reviewer","remove-reviewer","allow-bot"):
        manage = sub.add_parser(cmd)
        manage.add_argument("project")
        manage.add_argument("actor")
    args = parser.parse_args()
    os.umask(0o077)
    args.db.parent.mkdir(parents=True,exist_ok=True)
    store = Store(args.db)
    try:
        service = Supervisor(store)
        with store.transaction(True):
            if args.action == "init-project":
                result = service.create_project(args.owner,args.name,args.bot)
            elif args.action == "grant":
                result,secret = service.grant(args.project,args.name,args.role,args.days)
                # Exclusive create. An existing path is never overwritten or followed.
                with args.token_file.open("x", encoding="utf-8") as output:
                    output.write(secret+"\n")
            elif args.action == "revoke":
                changed = store.db.execute("""UPDATE control_grants SET token_hash=NULL
                    WHERE project=? AND id=? AND token_hash IS NOT NULL""",(args.project,args.grant)).rowcount
                check(changed, "GRANT_NOT_FOUND", 404)
                result = {"revokedGrantId":args.grant}
            elif args.action == "allow-reviewer":
                result = service.add_reviewer(args.project,args.actor)
            elif args.action == "allow-bot":
                parent = service.project(args.project)
                store.owned_bot(parent["owner"],args.actor)
                store.db.execute("INSERT OR IGNORE INTO control_bots VALUES(?,?)",(args.project,args.actor))
                result = {"projectId":args.project,"botId":args.actor}
            else:
                changed = store.db.execute("DELETE FROM control_reviewers WHERE project=? AND actor=?",
                                           (args.project,args.actor)).rowcount
                check(changed,"REVIEWER_NOT_FOUND",404)
                result = {"removedReviewerId":args.actor}
        print(json.dumps(result))
    except (ApiError,OSError) as error:
        parser.exit(1, "Administration failed: "+(error.code if isinstance(error,ApiError) else type(error).__name__)+"\n")
    finally:
        store.db.close()


if __name__ == "__main__":
    main()
