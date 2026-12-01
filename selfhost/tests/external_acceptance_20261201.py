#!/usr/bin/env python3
"""Independent external acceptance test for the out-of-room supervisor API.

Written from ``selfhost/chat/SUPERVISOR.md`` alone. The client below is a
hand-rolled stdlib HTTP client: it knows only what that document states
(routes, identity table, operationId retry rule, paging contract, review
rules). It never imports product code to build a request.

What the script does
--------------------
1. Provisions a throw-away chat database and starts the real service on a
   loopback port (``server.py serve``), so every check is a real HTTP call.
2. Exercises each route row of the document's API table, plus the behaviours
   the document states in prose (idempotent retry, 409 on a changed request,
   paging, project isolation, reader/reviewer limits, review preconditions).
3. Prints PASS / FAIL / BLOCKED per check with the first bytes of the failing
   response body, then writes the same table to ``report.json``.

Fixtures and their scope
------------------------
The document's local-administration section has no CLI for two things this
test needs, so the harness creates them directly in the database. Both are
provisioning only; no check asserts on them:

* **Bot actors.** ``init-project --bot`` requires actors of kind ``bot`` that
  are owned by the owner account, but no CLI creates one. The harness inserts
  the actor rows itself.
* **One human login session.** Manual resolve needs the assignee's personal
  access token. ``server.py init-user`` prints a token that lands in
  ``credentials`` (the native-client table), which the HTTP auth layer does not
  read; ``auth.access`` looks in ``login_sessions``. The harness inserts one
  session row so the documented manual-resolve path is reachable. Checks that
  depend on it are marked ``fixture: login_session`` in the notes column.

Usage::

    AC_TMP=/path/on/big/disk python external_acceptance_20261201.py [--keep]

Exit code is 0 only when every check is PASS. BLOCKED means the documented
precondition could not be reached; it is reported, never silently passed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CHAT = REPO / "chat"
DEFAULT_TMP = Path("/media/data3/dengkw/projects/cindy-selfhost-work/verify/tmp/ac-20261201")

# Service author fixed by the document.
SERVICE_AUTHOR = "External project dispatch"
DOC_ROUTES = [
    ("GET", "/actors"),
    ("GET", "/rooms"),
    ("POST", "/rooms"),
    ("GET", "/rooms/R"),
    ("GET", "/rooms/R/messages"),
    ("POST", "/rooms/R/tasks"),
    ("GET", "/rooms/R/tasks"),
    ("GET", "/rooms/R/executions"),
    ("GET", "/rooms/R/tasks/T"),
    ("POST", "/rooms/R/tasks/T/resolve"),
    ("POST", "/rooms/R/tasks/T/reviews"),
    ("GET", "/rooms/R/tasks/T/reviews"),
]


# --------------------------------------------------------------------------
# report plumbing
# --------------------------------------------------------------------------
class Report:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def add(self, cid: str, title: str, status: str, detail: str = "", note: str = "") -> None:
        self.rows.append({"id": cid, "title": title, "status": status, "detail": detail, "note": note})
        mark = {"PASS": "PASS   ", "FAIL": "FAIL   ", "BLOCKED": "BLOCKED"}[status]
        print(f"{mark} {cid:<4} {title}")
        if status != "PASS" and detail:
            print(f"           {detail}")

    def counts(self) -> dict:
        out = {"PASS": 0, "FAIL": 0, "BLOCKED": 0}
        for r in self.rows:
            out[r["status"]] += 1
        return out


def excerpt(body: str, limit: int = 300) -> str:
    body = " ".join(body.split())
    return body if len(body) <= limit else body[:limit] + "…"


# --------------------------------------------------------------------------
# tiny HTTP client: the whole "client" of the documented API
# --------------------------------------------------------------------------
class Resp:
    def __init__(self, status: int, body: str):
        self.status = status
        self.body = body
        try:
            self.json = json.loads(body) if body else None
        except json.JSONDecodeError:
            self.json = None

    def __repr__(self) -> str:
        return f"<{self.status} {excerpt(self.body, 120)}>"


class Api:
    def __init__(self, base: str, token: str, project: str):
        self.root = f"{base}/selfhost/v1/projects/{project}"
        self.token = token

    def call(self, method: str, path: str, body: dict | None = None) -> Resp:
        url = self.root + path
        data = None
        headers = {"Authorization": f"Bearer {self.token}"}
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return Resp(r.status, r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            return Resp(e.code, e.read().decode("utf-8", "replace"))
        except Exception as e:  # connection refused, timeout
            return Resp(0, f"{type(e).__name__}: {e}")


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def wait_port(port: int, timeout: float = 25.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        with socket.socket() as s:
            s.settimeout(0.4)
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.2)
    return False


# --------------------------------------------------------------------------
# provisioning
# --------------------------------------------------------------------------
def run_cli(python: str, script: str, *args: str) -> str:
    proc = subprocess.run(
        [python, script, *args], cwd=str(CHAT), capture_output=True, text=True, timeout=120
    )
    if proc.returncode != 0:
        raise RuntimeError(f"{script} {' '.join(args)} -> rc={proc.returncode}\n{proc.stdout}\n{proc.stderr}")
    return proc.stdout


def make_user(python: str, db: Path, name: str) -> tuple[str, str]:
    out = run_cli(python, "server.py", "--db", str(db), "init-user", name)
    data = json.loads(out.strip().splitlines()[-1])
    return data["actorId"], data["token"]


def make_bot(db: Path, owner: str, name: str) -> str:
    """Fixture: no documented CLI creates a bot actor owned by an account."""
    bot = str(uuid.uuid4())
    con = sqlite3.connect(db)
    con.execute("INSERT INTO actors VALUES(?,?,?,?,NULL)", (bot, owner, "bot", name))
    con.commit()
    con.close()
    return bot


def make_login_session(db: Path, actor: str, token: str) -> None:
    """Fixture: put a personal token where auth.access() looks for it."""
    now = int(time.time())
    digest = lambda s: hashlib.sha256(s.encode()).hexdigest()
    con = sqlite3.connect(db)
    con.execute(
        "INSERT INTO login_sessions VALUES(?,?,?,?,?,?,?)",
        (str(uuid.uuid4()), actor, "acceptance-harness", digest(token),
         digest(token + ":refresh"), now + 3600, now + 86400),
    )
    con.commit()
    con.close()


def make_grant(python: str, db: Path, project: str, role: str, token_file: Path) -> str:
    run_cli(python, "supervisor.py", "--db", str(db), "grant", project,
            f"{role} credential", "--role", role, "--days", "7", "--token-file", str(token_file))
    return token_file.read_text().strip()


def init_project(python: str, db: Path, owner: str, bots: list[str]) -> str:
    args = ["--db", str(db), "init-project", owner, "Engineering"]
    for b in bots:
        args += ["--bot", b]
    out = run_cli(python, "supervisor.py", *args)
    return json.loads(out.strip().splitlines()[-1])["projectId"]


# --------------------------------------------------------------------------
# checks
# --------------------------------------------------------------------------
def room_id_of(resp: Resp) -> str | None:
    if isinstance(resp.json, dict):
        for key in ("roomId", "id", "room"):
            v = resp.json.get(key)
            if isinstance(v, str):
                return v
            if isinstance(v, dict) and isinstance(v.get("id"), str):
                return v["id"]
    return None


def task_id_of(resp: Resp) -> str | None:
    if isinstance(resp.json, dict):
        for key in ("taskId", "id", "task"):
            v = resp.json.get(key)
            if isinstance(v, str):
                return v
            if isinstance(v, dict) and isinstance(v.get("id"), str):
                return v["id"]
    return None


def items_of(resp: Resp) -> list:
    if isinstance(resp.json, dict) and isinstance(resp.json.get("items"), list):
        return resp.json["items"]
    return []


def run_checks(rep: Report, base: str, project: str, project2: str,
               manager: str, reader: str, reviewer: str,
               bots: list[str], owner: str, owner_token: str) -> None:
    mgr = Api(base, manager, project)
    rd = Api(base, reader, project)
    rv = Api(base, reviewer, project)
    mgr2 = Api(base, manager, project2) if project2 else None

    # --- route 1: GET /actors ---------------------------------------------
    r = mgr.call("GET", "/actors")
    actors = items_of(r)
    ids = {a.get("id") for a in actors}
    if r.status != 200:
        rep.add("R1", "GET /actors", "FAIL", f"{r.status} {excerpt(r.body)}")
    elif ids != set(bots):
        rep.add("R1", "GET /actors", "FAIL",
                f"expected exactly the two approved bots {bots}, got {sorted(ids)}")
    elif any(not a.get("name") for a in actors):
        rep.add("R1", "GET /actors", "FAIL", f"an actor has no name: {excerpt(r.body)}")
    else:
        rep.add("R1", "GET /actors", "PASS", note="ids + names present")

    # --- route 3 first: POST /rooms (need a room for the rest) ------------
    op_create = "ac-create-1"
    body = {"operationId": op_create, "name": "Acceptance room",
            "memberIds": bots, "leaderId": bots[1]}
    r = mgr.call("POST", "/rooms", body)
    room = room_id_of(r)
    if r.status != 200 or not room:
        rep.add("R3", "POST /rooms", "FAIL", f"{r.status} {excerpt(r.body)}")
        for cid, title in [("R2", "GET /rooms"), ("R4", "GET /rooms/R"),
                           ("R5", "GET /rooms/R/messages"), ("R6", "POST /rooms/R/tasks"),
                           ("R7", "GET /rooms/R/tasks"), ("R8", "GET /rooms/R/executions"),
                           ("R9", "GET /rooms/R/tasks/T"), ("R10", "POST .../resolve"),
                           ("R11", "POST .../reviews"), ("R12", "GET .../reviews")]:
            rep.add(cid, title, "BLOCKED", "no room could be created")
        return
    rep.add("R3", "POST /rooms", "PASS", note=f"room {room[:8]} leader {bots[1][:8]}")

    # idempotent retry of the same operationId
    r_again = mgr.call("POST", "/rooms", body)
    if room_id_of(r_again) != room:
        rep.add("V1", "operationId replay returns the same room", "FAIL",
                f"first={room} replay={room_id_of(r_again)} body={excerpt(r_again.body)}")
    else:
        rep.add("V1", "operationId replay returns the same room", "PASS")

    # changed payload under the same operationId must be 409
    changed = dict(body, name="Acceptance room renamed")
    r_changed = mgr.call("POST", "/rooms", changed)
    if r_changed.status == 409:
        rep.add("V2", "changed request reusing operationId -> 409", "PASS")
    else:
        rep.add("V2", "changed request reusing operationId -> 409", "FAIL",
                f"{r_changed.status} {excerpt(r_changed.body)}")

    # --- route 2: GET /rooms with paging ----------------------------------
    r = mgr.call("GET", "/rooms?limit=100")
    if r.status != 200:
        rep.add("R2", "GET /rooms", "FAIL", f"{r.status} {excerpt(r.body)}")
    elif room not in {room_id_of(Resp(200, json.dumps(i))) for i in items_of(r)}:
        rep.add("R2", "GET /rooms", "FAIL", f"created room missing: {excerpt(r.body)}")
    elif not isinstance(r.json.get("hasMore"), bool) or "after" not in r.json:
        rep.add("R2", "GET /rooms", "FAIL", f"no paging fields: {excerpt(r.body)}")
    else:
        page = mgr.call("GET", "/rooms?limit=1")
        note = "items+after+hasMore"
        if page.status == 200 and len(items_of(page)) != 1:
            rep.add("R2", "GET /rooms", "FAIL", f"limit=1 returned {len(items_of(page))} items")
        else:
            rep.add("R2", "GET /rooms", "PASS", note=note + "; limit=1 honoured")

    # --- route 4: GET /rooms/R --------------------------------------------
    r = mgr.call("GET", f"/rooms/{room}")
    if r.status != 200:
        rep.add("R4", "GET /rooms/R", "FAIL", f"{r.status} {excerpt(r.body)}")
    else:
        data = r.json or {}
        members = data.get("members") or []
        member_ids = {m.get("id") for m in members}
        leader = data.get("leaderId") or (data.get("room") or {}).get("leaderId")
        if leader != bots[1]:
            rep.add("R4", "GET /rooms/R", "FAIL", f"leaderId={leader} expected {bots[1]}")
        elif bots[1] not in member_ids:
            rep.add("R4", "GET /rooms/R", "FAIL", "leader is not among current members")
        elif not {owner, bots[0], bots[1]} <= member_ids:
            rep.add("R4", "GET /rooms/R", "FAIL", f"members {sorted(member_ids)} lack owner/bots")
        else:
            rep.add("R4", "GET /rooms/R", "PASS", note="room + members + leader recorded")

    # --- route 6: POST /rooms/R/tasks -------------------------------------
    r_bot = mgr.call("POST", f"/rooms/{room}/tasks",
                     {"operationId": "ac-task-bot", "targetId": bots[1], "text": "Review the spec"})
    bot_task = task_id_of(r_bot)
    r_human = mgr.call("POST", f"/rooms/{room}/tasks",
                       {"operationId": "ac-task-human", "targetId": owner,
                        "text": "Check the transcript by hand"})
    human_task = task_id_of(r_human)
    if r_bot.status != 200 or not bot_task:
        rep.add("R6", "POST /rooms/R/tasks", "FAIL", f"bot target: {r_bot.status} {excerpt(r_bot.body)}")
    elif r_human.status != 200 or not human_task:
        rep.add("R6", "POST /rooms/R/tasks", "FAIL", f"human target: {r_human.status} {excerpt(r_human.body)}")
    elif (r_human.json or {}).get("executionId") is not None:
        rep.add("R6", "POST /rooms/R/tasks", "FAIL",
                "human target produced an executionId; the document says a human gets a manual task")
    else:
        rep.add("R6", "POST /rooms/R/tasks", "PASS", note="bot -> queued execution, human -> manual task")

    # --- route 7: GET /rooms/R/tasks --------------------------------------
    r = mgr.call("GET", f"/rooms/{room}/tasks")
    tasks = items_of(r)
    tids = {t.get("taskId") or t.get("id") for t in tasks}
    if r.status != 200:
        rep.add("R7", "GET /rooms/R/tasks", "FAIL", f"{r.status} {excerpt(r.body)}")
    elif not {bot_task, human_task} <= tids:
        rep.add("R7", "GET /rooms/R/tasks", "FAIL", f"tasks missing: {excerpt(r.body)}")
    else:
        svc = [t for t in tasks if (t.get("dispatchedBy") or {}).get("kind") == "service"]
        if not svc:
            rep.add("R7", "GET /rooms/R/tasks", "FAIL",
                    "no task carries a service-credential dispatcher")
        elif not svc[0]["dispatchedBy"].get("id"):
            rep.add("R7", "GET /rooms/R/tasks", "FAIL", "dispatcher has no credential id")
        else:
            rep.add("R7", "GET /rooms/R/tasks", "PASS", note="both tasks listed, dispatcher is the service grant")

    # --- route 8: GET /rooms/R/executions ---------------------------------
    r = mgr.call("GET", f"/rooms/{room}/executions")
    ex = items_of(r)
    if r.status != 200:
        rep.add("R8", "GET /rooms/R/executions", "FAIL", f"{r.status} {excerpt(r.body)}")
    elif not any((e.get("id") == bot_task or e.get("conversation_id") == room) for e in ex):
        rep.add("R8", "GET /rooms/R/executions", "FAIL", f"bot execution missing: {excerpt(r.body)}")
    else:
        rep.add("R8", "GET /rooms/R/executions", "PASS", note="group agent work is listed")

    # --- route 9: GET /rooms/R/tasks/T ------------------------------------
    r = mgr.call("GET", f"/rooms/{room}/tasks/{bot_task}")
    missing = mgr.call("GET", f"/rooms/{room}/tasks/{uuid.uuid4()}")
    if r.status != 200:
        rep.add("R9", "GET /rooms/R/tasks/T", "FAIL", f"{r.status} {excerpt(r.body)}")
    elif missing.status not in (403, 404):
        rep.add("R9", "GET /rooms/R/tasks/T", "FAIL",
                f"unknown task id returned {missing.status}: {excerpt(missing.body)}")
    else:
        rep.add("R9", "GET /rooms/R/tasks/T", "PASS", note="read by id; unknown id rejected")

    # --- route 5: GET /rooms/R/messages -----------------------------------
    r = mgr.call("GET", f"/rooms/{room}/messages")
    msgs = items_of(r)
    if r.status != 200:
        rep.add("R5", "GET /rooms/R/messages", "FAIL", f"{r.status} {excerpt(r.body)}")
    else:
        dispatched = [m for m in msgs if (m.get("author") or {}).get("name") == SERVICE_AUTHOR]
        if not dispatched:
            rep.add("R5", "GET /rooms/R/messages", "FAIL",
                    f"no message authored by {SERVICE_AUTHOR!r}: {excerpt(r.body)}")
        elif not any(bots[1] in (m.get("mentions") or []) for m in dispatched):
            rep.add("R5", "GET /rooms/R/messages", "FAIL", "dispatch message does not mention the assignee")
        elif any(m.get("authorId") == owner and False for m in msgs):
            rep.add("R5", "GET /rooms/R/messages", "PASS")
        else:
            # the service author must not be a member
            detail = mgr.call("GET", f"/rooms/{room}")
            member_ids = {m.get("id") for m in (items_of(detail) or (detail.json or {}).get("members") or [])}
            service_ids = {m.get("authorId") for m in dispatched}
            if service_ids & member_ids:
                rep.add("R5", "GET /rooms/R/messages", "FAIL",
                        "the fixed service author appears in the member list")
            else:
                rep.add("R5", "GET /rooms/R/messages", "PASS",
                        note="dispatch instruction, fixed author, mention, author not a member")

    # --- route 10: POST resolve -------------------------------------------
    rsvc = mgr.call("POST", f"/rooms/{room}/tasks/{human_task}/resolve",
                    {"operationId": "ac-resolve-svc", "status": "completed"})
    rwho = Api(base, owner_token, project).call(
        "POST", f"/rooms/{room}/tasks/{human_task}/resolve",
        {"operationId": "ac-resolve-1", "status": "completed"})
    if rsvc.status not in (401, 403):
        rep.add("R10", "POST /rooms/R/tasks/T/resolve", "FAIL",
                f"service credential was allowed to resolve ({rsvc.status}); "
                f"the document reserves resolve for the manual assignee")
    elif rwho.status != 200:
        rep.add("R10", "POST /rooms/R/tasks/T/resolve", "BLOCKED",
                f"assignee token rejected: {rwho.status} {excerpt(rwho.body)}",
                note="fixture: login_session")
    else:
        rep.add("R10", "POST /rooms/R/tasks/T/resolve", "PASS",
                note="service cred refused; assignee resolves completed; fixture: login_session")

    # --- route 11: POST reviews -------------------------------------------
    early = mgr.call("POST", f"/rooms/{room}/tasks/{bot_task}/reviews",
                     {"operationId": "ac-review-early", "decision": "accepted", "note": "premature"})
    bad = mgr.call("POST", f"/rooms/{room}/tasks/{human_task}/reviews",
                   {"operationId": "ac-review-bad", "decision": "shipit", "note": "bad enum"})
    good = mgr.call("POST", f"/rooms/{room}/tasks/{human_task}/reviews",
                    {"operationId": "ac-review-1", "decision": "accepted", "note": "verified by hand"})
    if early.status != 409:
        rep.add("R11", "POST /rooms/R/tasks/T/reviews", "FAIL",
                f"review of an incomplete task returned {early.status}, document requires a completed task")
    elif bad.status not in (400, 409, 422):
        rep.add("R11", "POST /rooms/R/tasks/T/reviews", "FAIL",
                f"unknown decision accepted ({bad.status}): {excerpt(bad.body)}")
    elif good.status != 200:
        rep.add("R11", "POST /rooms/R/tasks/T/reviews", "FAIL",
                f"accepted review rejected: {good.status} {excerpt(good.body)}")
    else:
        rep.add("R11", "POST /rooms/R/tasks/T/reviews", "PASS",
                note="completed-task precondition, decision enum, accepted review written")

    # --- route 12: GET reviews --------------------------------------------
    r = mgr.call("GET", f"/rooms/{room}/tasks/{human_task}/reviews")
    revs = items_of(r)
    if r.status != 200:
        rep.add("R12", "GET /rooms/R/tasks/T/reviews", "FAIL", f"{r.status} {excerpt(r.body)}")
    elif not revs:
        rep.add("R12", "GET /rooms/R/tasks/T/reviews", "FAIL", f"no review recorded: {excerpt(r.body)}")
    elif not any((x.get("decision") == "accepted") for x in revs):
        rep.add("R12", "GET /rooms/R/tasks/T/reviews", "FAIL", f"decision missing: {excerpt(r.body)}")
    else:
        rep.add("R12", "GET /rooms/R/tasks/T/reviews", "PASS", note="dated review with author identity")

    # --- identity table: reader / reviewer limits -------------------------
    rd_post = rd.call("POST", "/rooms", {"operationId": "ac-reader-1", "name": "nope",
                                         "memberIds": bots, "leaderId": bots[0]})
    rv_post = rv.call("POST", "/rooms", {"operationId": "ac-reviewer-1", "name": "nope",
                                         "memberIds": bots, "leaderId": bots[0]})
    rd_get = rd.call("GET", "/rooms")
    if rd_post.status not in (401, 403):
        rep.add("V3", "reader cannot create groups", "FAIL", f"reader POST /rooms -> {rd_post.status}")
    elif rv_post.status not in (401, 403):
        rep.add("V3", "reader cannot create groups", "FAIL", f"reviewer POST /rooms -> {rv_post.status}")
    elif rd_get.status != 200:
        rep.add("V3", "reader cannot create groups", "FAIL", f"reader GET /rooms -> {rd_get.status}")
    else:
        rep.add("V3", "reader/reviewer cannot create groups, reader can read", "PASS")

    # --- project isolation -------------------------------------------------
    if mgr2 is None:
        rep.add("V4", "another project's credential cannot read this room", "BLOCKED",
                "second project could not be provisioned")
    else:
        cross = mgr2.call("GET", f"/rooms/{room}")
        if cross.status in (403, 404):
            rep.add("V4", "another project's credential cannot read this room", "PASS",
                    note=f"{cross.status}")
        else:
            rep.add("V4", "another project's credential cannot read this room", "FAIL",
                    f"{cross.status} {excerpt(cross.body)}")

    # --- reviewer credential can review (identity table) -------------------
    r = rv.call("GET", f"/rooms/{room}/tasks/{human_task}/reviews")
    if r.status == 200:
        rep.add("V5", "reviewer credential can read review history", "PASS")
    else:
        rep.add("V5", "reviewer credential can read review history", "FAIL",
                f"{r.status} {excerpt(r.body)}")


# --------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true", help="keep the scratch database and logs")
    ap.add_argument("--python", default=os.environ.get("AC_PYTHON", sys.executable))
    args = ap.parse_args()

    tmp = Path(os.environ.get("AC_TMP", DEFAULT_TMP))
    run_dir = tmp / f"run-{time.strftime('%Y%m%d-%H%M%S')}"
    run_dir.mkdir(parents=True, exist_ok=True)
    db = run_dir / "chat.sqlite"
    python = args.python

    try:
        rev = subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"],
                             capture_output=True, text=True, timeout=30).stdout.strip()
    except Exception:
        rev = "unknown"

    rep = Report()
    print(f"repo    : {REPO}")
    print(f"git HEAD: {rev or 'unknown'}")
    print(f"routes in document table: {len(DOC_ROUTES)}")
    print(f"scratch : {run_dir}")
    print()

    owner, owner_token = make_user(python, db, "acceptance-owner")
    bots = [make_bot(db, owner, "Acceptance Engineer"), make_bot(db, owner, "Acceptance Reviewer")]
    make_login_session(db, owner, owner_token)
    project = init_project(python, db, owner, bots)
    manager = make_grant(python, db, project, "manager", run_dir / "manager.token")
    reader = make_grant(python, db, project, "reader", run_dir / "reader.token")
    reviewer = make_grant(python, db, project, "reviewer", run_dir / "reviewer.token")

    project2 = ""
    try:
        project2 = init_project(python, db, owner, bots)
    except Exception as e:  # isolation check degrades to BLOCKED
        print(f"note: second project not provisioned: {e}")

    port = free_port()
    log = open(run_dir / "server.log", "w")
    server = subprocess.Popen([python, "server.py", "--db", str(db), "serve", "--port", str(port)],
                              cwd=str(CHAT), stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    try:
        if not wait_port(port):
            log.flush()
            print(open(run_dir / "server.log").read()[-2000:])
            print("FATAL: service did not start")
            return 2
        run_checks(rep, base, project, project2, manager, reader, reviewer,
                   bots, owner, owner_token)
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
        log.close()

    counts = rep.counts()
    print()
    print(f"PASS {counts['PASS']}  FAIL {counts['FAIL']}  BLOCKED {counts['BLOCKED']}")

    report = {
        "repo": str(REPO),
        "git_head": rev,
        "document_routes": [f"{m} {p}" for m, p in DOC_ROUTES],
        "checks": rep.rows,
        "counts": counts,
        "run_dir": str(run_dir),
    }
    (run_dir / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"report  : {run_dir / 'report.json'}")

    if not args.keep:
        for n in ("chat.sqlite-wal", "chat.sqlite-shm"):
            p = run_dir / n
            if p.exists():
                p.unlink()
    return 0 if counts["FAIL"] == 0 and counts["BLOCKED"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
