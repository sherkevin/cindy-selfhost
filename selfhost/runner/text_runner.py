"""Native worker for one project-scoped runner credential. Group text cannot supply commands."""
import argparse
from contextlib import nullcontext, suppress
import hashlib
import http.client
import json
import os
import re
import secrets
from pathlib import Path
import sqlite3
import sys
import time
import traceback
from urllib.parse import quote, urlencode, urlsplit
import uuid

from model_adapters import (
    QuotaError,
    approved_route,
    custom_url,
    native_turn,
    trusted_config_file,
    turn_prompt,
)
from platform_runtime import private_dir, state_lock, verify_access
from text_only_proxy import codex_text_only


class ApiError(Exception):
    def __init__(self, status, code=""):
        self.status = status
        self.code = code
        super().__init__(f"runner API HTTP {status}")


class _Stopped(Exception):
    """The lease was stopped or taken over; no further model work is allowed."""


class Api:
    def __init__(self, base, token, *, namespace="runner"):
        self.target = urlsplit(custom_url(base))
        self.token = token
        if namespace not in ("runner","hosts"):
            raise ValueError("Unsupported capability namespace")
        self.namespace=namespace

    def request(self, method, route, payload=None):
        cls = http.client.HTTPSConnection if self.target.scheme == "https" else http.client.HTTPConnection
        path = self.target.path.rstrip("/") + "/selfhost/v1/" + self.namespace + "/" + route
        data = None if payload is None else json.dumps(payload).encode()
        for attempt in range(3):
            conn = cls(self.target.hostname, port=self.target.port, timeout=8)
            try:
                conn.request(method, path, data, {"Authorization": "Bearer " + self.token, "Content-Type":"application/json"})
                response = conn.getresponse()
                body = response.read(2_000_001)
                if response.status >= 500 and attempt < 2:
                    time.sleep(0.3 * (attempt + 1))
                    continue
                if response.status != 200:
                    try:
                        label=json.loads(body)["error"]["code"]
                    except (ValueError, KeyError, TypeError):
                        label=""
                    code=label if isinstance(label,str) and re.fullmatch(r"[A-Z_]{1,64}",label) else ""
                    raise ApiError(response.status,code)
                if len(body) > 2_000_000:
                    raise ValueError("Excessive runner API response")
                return json.loads(body)
            except (OSError, http.client.HTTPException):
                if attempt == 2:
                    raise
                time.sleep(0.3 * (attempt + 1))
            finally:
                conn.close()


def message_view(message):
    return {"authorId": message["authorId"], "text": "\n".join(
        x["text"] for x in message["content"] if x.get("type") == "text" and isinstance(x.get("text"), str))}


class Worker:
    def __init__(self, config, state, token):
        if any(key.startswith("_") for key in config):
            raise ValueError("Reserved worker settings are derived from the active task")
        if type(config.get("project_files", False)) is not bool:
            raise ValueError("project_files must be a boolean")
        self.config, self.state = config, state
        urls = config["members"]
        if (not isinstance(urls, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                  for k, v in urls.items()) or len(set(urls.values())) != len(urls)):
            raise ValueError("Expected distinct operator-approved roles and actor IDs")
        self.api = Api(config["base_url"], token)
        self.executor = "text-" + uuid.uuid4().hex
        self.db = sqlite3.connect(state / "worker.sqlite")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS sessions(lane TEXT PRIMARY KEY, native TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS lane_storage(id INTEGER PRIMARY KEY, lane TEXT NOT NULL UNIQUE);
            CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, lane TEXT NOT NULL, status TEXT NOT NULL,
                native TEXT, result TEXT, mentions TEXT, failure TEXT);
        """)
        if "recruit" not in {r["name"] for r in self.db.execute("PRAGMA table_info(jobs)")}:
            self.db.execute("ALTER TABLE jobs ADD COLUMN recruit TEXT")
        if "native_seconds" not in {r["name"] for r in self.db.execute("PRAGMA table_info(jobs)")}:
            self.db.execute("ALTER TABLE jobs ADD COLUMN native_seconds REAL")
        if "failure" not in {r["name"] for r in self.db.execute("PRAGMA table_info(jobs)")}:
            self.db.execute("ALTER TABLE jobs ADD COLUMN failure TEXT")

    def report(self, **event):
        print(json.dumps({**event, "role":self.config["role"]}, ensure_ascii=False), flush=True)

    def once(self):
        job = self.api.request("POST", "claim", {"operationId":uuid.uuid4().hex,"executorId":self.executor})["execution"]
        if not job:
            return False
        job_id = job["id"]
        route = "executions/" + quote(job_id, safe="")
        base = {"executorId":self.executor,"epoch":job["epoch"]}
        def update(action, **fields):
            return self.api.request("POST", route, {**fields, **base, "action":action, "operationId":uuid.uuid4().hex})
        context = self.api.request("GET", route + "/context?" + urlencode(base))
        room = job["conversation_id"]
        actor = self.config["actor_id"]
        if (context["execution"]["id"] != job_id or context["room"]["id"] != room or job["bot_id"] != actor
                or context["message"]["id"] != job["source_message_id"]):
            raise ValueError("Worker identity or context mismatch")
        source = context["message"]
        lane = hashlib.sha256(json.dumps([actor, room, source.get("threadRootId") or ""],
                                         separators=(",",":")).encode()).hexdigest()
        prior = self.db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if prior and prior["lane"] != lane:
            raise ValueError("Job previously bound to a different lane")
        beats = 0
        def heartbeat():
            nonlocal beats
            try:
                update("heartbeat")
            except ApiError as error:
                if error.status != 409:
                    raise
                # A group stop or a takeover removed this lease. End the run
                # locally without starting a paid model turn.
                with suppress(ApiError, OSError):
                    update("cancel")
                with self.db:
                    self.db.execute("DELETE FROM sessions WHERE lane=?", (lane,))
                    self.db.execute("UPDATE jobs SET status='cancelled',failure=NULL WHERE id=?", (job_id,))
                self.report(status="cancelled", jobId=job_id, roomId=room,
                            reason=error.code or "lease_lost")
                raise _Stopped()
            beats += 1
        retryable = bool(
            prior
            and prior["status"] == "failed"
            and prior["failure"] in ("usage_limit", "disconnected")
        )
        if prior and prior["status"] != "ready" and not retryable:
            # A former worker may have submitted a paid model turn before it died.
            # Drop the possibly advanced conversation and require a new group task.
            with self.db:
                self.db.execute("DELETE FROM sessions WHERE lane=?", (lane,))
            update("fail")
            self.report(status="failed",jobId=job_id, reason="ambiguous previous model turn")
            return True
        if not prior or retryable:
            history, used = [], 0
            for record in reversed(context["history"]):
                if record["id"] == source["id"]:
                    continue
                entry = message_view(record)
                used += len(entry["text"])
                if used > 24000:
                    break
                history.append(entry)
            joined = {m["id"] for m in context["members"] if m.get("kind") == "bot"}
            allowed = {role: aid for role, aid in self.config["members"].items() if aid in joined and aid != actor}
            for role in self.config.get("allowed_roles", []):
                matches = [m["id"] for m in context["members"] if m["id"] in joined and m["id"] != actor and m["name"] == role]
                if len(matches) == 1:
                    allowed[role] = matches[0]
            choices = {t["key"]:t["role"] for t in context.get("recruitTemplates", [])
                       if t["key"] in self.config.get("recruit_keys", [])}
            removable = [t["key"] for t in context.get("recruitTemplates", []) if t.get("joined") and t["key"] in choices]
            scoped = {**self.config, "members":allowed, "_recruit_choices":choices,"_release_choices":removable}
            prompt = turn_prompt(scoped, history[::-1], message_view(source))
            previous = self.db.execute("SELECT native FROM sessions WHERE lane=?", (lane,)).fetchone()
            with self.db:
                self.db.execute(
                    "INSERT INTO jobs(id,lane,status) VALUES(?,?,'starting') "
                    "ON CONFLICT(id) DO UPDATE SET lane=excluded.lane,status='starting',failure=NULL",
                    (job_id, lane),
                )
            try:
                heartbeat()
                if os.name == "nt":
                    # Windows native transcript names alone use ~80 characters.
                    # An immutable integer directory keeps them inside MAX_PATH.
                    with self.db:
                        self.db.execute("INSERT OR IGNORE INTO lane_storage(lane) VALUES(?)", (lane,))
                    local_id = self.db.execute("SELECT id FROM lane_storage WHERE lane=?", (lane,)).fetchone()["id"]
                    lane_dir = self.state / "s" / str(local_id)
                else:
                    lane_dir = self.state / "sessions" / lane
                lane_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                guard = nullcontext()
                if scoped.get("project_files") is True:
                    if scoped["harness"] != "claude":
                        raise ValueError("Project tools require a Claude Code template")
                    from project_tools import project_tools
                    guard = project_tools(lane_dir, lambda tool,args,op: self.api.request(
                        "POST", route+"/files", {**base,"operationId":op,"tool":tool,"arguments":args}))
                elif scoped.get("workspace_tools") is True:
                    if scoped["harness"] != "claude":
                        raise ValueError("Workspace tools require a Claude Code template")
                    from workspace_tools import workspace_tools
                    guard = workspace_tools(lane_dir)
                elif scoped["harness"] == "codex":
                    access_key = secrets.token_urlsafe(32)
                    scoped["_guard_key"] = access_key
                    if "settings_file" in scoped or "model_env" in scoped:
                        if "codex_base_url" in scoped:
                            raise ValueError("Select exactly one Codex model route")
                        url, keys = approved_route(scoped)
                        provider_token = keys.get("ANTHROPIC_AUTH_TOKEN") or keys["ANTHROPIC_API_KEY"]
                        guard = codex_text_only(url, access_key=access_key, provider_token=provider_token, model=scoped["model"])
                    else:
                        guard = codex_text_only(scoped["codex_base_url"], access_key=access_key)
                with guard as endpoint:
                    if endpoint:
                        field="_project_mcp" if (scoped.get("project_files") is True or scoped.get("workspace_tools") is True) else "codex_base_url"
                        scoped = {**scoped, field:endpoint}
                    native_started = time.monotonic()
                    native, obj = native_turn(scoped, lane_dir, previous["native"] if previous else None, prompt, heartbeat)
                    native_seconds = round(time.monotonic()-native_started,3)
                mentions = list(dict.fromkeys(allowed[name] for name in obj["mentions"]))
                recruits=obj.get("recruitTemplates")
                if recruits is not None and not all(name in choices for name in recruits):
                    raise ValueError("Template not offered for this group and local policy")
                releases=obj.get("releaseTemplates")
                if releases is not None and not all(name in removable for name in releases):
                    raise ValueError("Role cannot be removed by the local policy")
                decision = {"action":"recruit","keys":recruits} if recruits else (
                    {"action":"release-roles","keys":releases} if releases else None)
                with self.db:
                    self.db.execute("INSERT OR REPLACE INTO sessions VALUES(?,?)", (lane,native))
                    self.db.execute("UPDATE jobs SET status='ready',failure=NULL,native=?,result=?,mentions=?,recruit=?,native_seconds=? WHERE id=?",
                                    (native,obj["text"].strip(),json.dumps(mentions),json.dumps(decision) if decision else None,native_seconds,job_id))
            except _Stopped:
                return True
            except ApiError:
                raise
            except Exception as error:
                # A recognizable quota or disconnect interruption keeps the native
                # session so the same goal/task can resume on this worktree.
                failure = ("usage_limit" if isinstance(error, QuotaError)
                           else "disconnected" if isinstance(error, TimeoutError) else None)
                if failure is None:
                    with self.db:
                        self.db.execute("DELETE FROM sessions WHERE lane=?", (lane,))
                        self.db.execute(
                            "UPDATE jobs SET status='failed',failure=NULL WHERE id=?", (job_id,)
                        )
                    update("fail")
                else:
                    with self.db:
                        # Keep the native session id the interrupted turn created so
                        # the resumed task continues the same native conversation.
                        if getattr(error, "session", None):
                            self.db.execute(
                                "INSERT OR REPLACE INTO sessions VALUES(?,?)",
                                (lane, error.session),
                            )
                        self.db.execute(
                            "UPDATE jobs SET status='failed',failure=? WHERE id=?",
                            (failure, job_id),
                        )
                    update("fail", failure=failure)
                origin = traceback.extract_tb(error.__traceback__)[-1]
                event = {"status": "failed", "jobId": job_id, "roomId": room,
                         "errorCategory": type(error).__name__,
                         "errorAt": f"{Path(origin.filename).name}:{origin.lineno}"}
                if failure:
                    event["failure"] = failure
                self.report(**event)
                return True
        row = self.db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        mentions = json.loads(row["mentions"])
        if row["recruit"]:
            decision=json.loads(row["recruit"])
            request = {**base,"operationId":uuid.uuid4().hex,"templateKeys":decision["keys"],"text":row["result"]}
            try:
                recruited = self.api.request("POST",route+"/"+decision["action"],request)
            except ApiError as error:
                if error.code not in ("TEMPLATE_UNAVAILABLE","ROLE_NAME_IN_USE","HANDOFF_BUDGET_EXHAUSTED",
                                      "RECRUITED_ROLE_NOT_IN_ROOM","ROOM_LEADER_REQUIRED"):
                    raise
                update("fail")
                self.report(status="failed",jobId=job_id,roomId=room,reason=error.code)
                return True
            mentions = [r["actorId"] for r in recruited.get("roles",[])]
        else:
            update("complete", content=[{"type":"text","text":row["result"]}], mentions=mentions)
        self.report(status="completed", jobId=job_id, roomId=room, nativeSessionId=row["native"],
                    mentions=mentions, harness=self.config["harness"],model=self.config["model"],heartbeatCount=beats,
                    nativeElapsedSeconds=row["native_seconds"])
        return True


def main():
    args = argparse.ArgumentParser(description=__doc__)
    for name in ("config","state","token-file"):
        args.add_argument("--" + name, type=Path, required=True)
    args.add_argument("--once", action="store_true")
    options = args.parse_args()
    os.umask(0o077)
    file = trusted_config_file(options.config.absolute())
    token_file = trusted_config_file(options.token_file.absolute())
    verify_access(token_file, True)
    token = token_file.read_text().strip()
    if not token.startswith("rnr_"):
        raise ValueError("Expected a runner credential")
    state = options.state.resolve()
    private_dir(state)
    with state_lock(state / "worker.lock"):
        worker = Worker(json.loads(file.read_text()), state, token)
        try:
            while True:
                try:
                    active = worker.once()
                except ApiError as error:
                    if options.once or error.status in (401, 403):
                        raise
                    print(str(error), file=sys.stderr, flush=True)
                    active = False
                except (OSError, http.client.HTTPException):
                    if options.once:
                        raise
                    active = False
                if options.once:
                    if not active:
                        worker.report(status="idle")
                    break
                if not active:
                    time.sleep(2)
        finally:
            worker.db.close()


if __name__ == "__main__":
    main()
