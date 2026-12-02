"""Finite, operator-authored project stages. All transitions share the queue's SQLite transaction."""

import argparse
from datetime import datetime
import json
from pathlib import Path
import re

from aiohttp import web

from store import ApiError, Store, check, digest, encode, string
from supervisor import Supervisor

SCHEMA = """
CREATE TABLE IF NOT EXISTS milestone_plans(room TEXT PRIMARY KEY REFERENCES control_rooms(room), project TEXT NOT NULL, recipe TEXT NOT NULL,
 state TEXT NOT NULL, step INTEGER NOT NULL DEFAULT 0, budget INTEGER NOT NULL, charged INTEGER NOT NULL DEFAULT 0,
 stop_at REAL, manager TEXT, resumes INTEGER NOT NULL DEFAULT 0, reason TEXT, resume_at REAL, failure TEXT,
 auto_resumes INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS milestone_attempts(origin TEXT PRIMARY KEY REFERENCES messages(id),room TEXT NOT NULL REFERENCES milestone_plans(room),
 step INTEGER NOT NULL, started REAL NOT NULL, baseline TEXT NOT NULL, ended REAL, result TEXT, evidence TEXT);
CREATE INDEX IF NOT EXISTS milestone_by_room ON milestone_attempts(room,step);
CREATE INDEX IF NOT EXISTS milestone_active ON milestone_plans(state,stop_at);
CREATE TABLE IF NOT EXISTS milestone_charges(work TEXT NOT NULL, epoch INTEGER NOT NULL, room TEXT NOT NULL, at REAL NOT NULL,
 waited REAL NOT NULL, ended REAL, PRIMARY KEY(work,epoch));
CREATE TABLE IF NOT EXISTS milestone_commands(room TEXT NOT NULL, op TEXT NOT NULL, signature TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(room,op));
"""
KEY = re.compile(r"[a-z][a-z0-9_-]{0,39}")
QUOTA_RETRY_SECONDS = 5


class Milestones:
    def __init__(self, store):
        self.store, self.db = store, store.db
        self.control = Supervisor(store)
        self.db.executescript(SCHEMA)
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(milestone_plans)")}
        if "resume_at" not in columns:
            self.db.execute("ALTER TABLE milestone_plans ADD COLUMN resume_at REAL")
        if "failure" not in columns:
            self.db.execute("ALTER TABLE milestone_plans ADD COLUMN failure TEXT")
        if "auto_resumes" not in columns:
            self.db.execute(
                "ALTER TABLE milestone_plans ADD COLUMN auto_resumes INTEGER NOT NULL DEFAULT 0"
            )
        store.work.milestones = self

    def configure(self, project, room, recipe):
        self.control.room(project, room)
        source = self.db.execute(
            "SELECT manifest FROM delivery_rooms WHERE room=?", (room,)
        ).fetchone()
        check(source, "DELIVERY_NOT_CONFIGURED", 404)
        policy = json.loads(source["manifest"])
        check(
            isinstance(recipe, dict)
            and set(recipe)
            in (
                {"maxStarts", "maxSeconds", "maxResumes", "stages"},
                {"maxStarts", "maxSeconds", "maxResumes", "stages", "autoResume"},
            )
        )
        for field, lo, hi in (
            ("maxStarts", 1, 256),
            ("maxSeconds", 30, 86400),
            ("maxResumes", 0, 3),
        ):
            check(type(recipe[field]) is int and lo <= recipe[field] <= hi)
        auto = recipe.get("autoResume")
        if auto is not None:
            check(
                isinstance(auto, dict)
                and set(auto) == {"enabled", "delaySeconds", "backoffSeconds", "maxAttempts"}
                and type(auto["enabled"]) is bool
                and type(auto["delaySeconds"]) is int
                and 0 <= auto["delaySeconds"] <= 300
                and type(auto["backoffSeconds"]) is int
                and 0 <= auto["backoffSeconds"] <= 300
                and type(auto["maxAttempts"]) is int
                and 1 <= auto["maxAttempts"] <= 10
            )
        steps = recipe["stages"]
        check(
            isinstance(steps, list)
            and 1 <= len(steps) <= 12
            and len(steps) <= recipe["maxStarts"]
        )
        names = set()
        rules = {c["name"]: c["file"] for c in policy["checks"]}
        check(len(rules) == len(policy["checks"]), "UNIQUE_CHECK_NAMES_REQUIRED")
        for step in steps:
            check(
                isinstance(step, dict)
                and set(step) == {"key", "objective", "reviewer", "writers", "checks"}
            )
            key = step["key"]
            key_ok = isinstance(key, str) and KEY.fullmatch(key) and key not in names
            check(
                key_ok
                and isinstance(step["objective"], str)
                and 1 <= len(step["objective"].strip()) <= 3000
            )
            names.add(key)
            review = policy["roles"].get(step["reviewer"], {})
            targets = step["writers"]
            chosen = step["checks"]
            check(
                review.get("check")
                and isinstance(targets, dict)
                and 1 <= len(targets) <= 16
            )
            check(
                isinstance(chosen, list)
                and 1 <= len(chosen) <= 32
                and all(isinstance(n, str) and n in rules for n in chosen)
                and len(set(chosen)) == len(chosen)
            )
            for filename, author in targets.items():
                check(
                    isinstance(author, str)
                    and author != step["reviewer"]
                    and filename in policy["roles"].get(author, {}).get("write", [])
                    and filename not in review["write"]
                    and filename in {rules[n] for n in chosen}
                )
        check(
            not self.db.execute(
                "SELECT 1 FROM milestone_plans WHERE room=?", (room,)
            ).fetchone(),
            "MILESTONES_ALREADY_CONFIGURED",
            409,
        )
        self.db.execute(
            "INSERT INTO milestone_plans(room,project,recipe,state,budget) VALUES(?,?,?,'configured',?)",
            (room, project, encode(recipe), recipe["maxStarts"]),
        )

    def get(self, room):
        row = self.db.execute(
            "SELECT * FROM milestone_plans WHERE room=?", (room,)
        ).fetchone()
        check(row, "MILESTONES_NOT_CONFIGURED", 404)
        return row

    def trace(self, origin):
        return self.db.execute(
            "SELECT p.*,a.origin,a.step AS attempt_step,a.result,a.baseline FROM milestone_attempts a JOIN milestone_plans p ON p.room=a.room WHERE a.origin=?",
            (origin,),
        ).fetchone()

    def may_enqueue(self, origin):
        plan = self.trace(origin)
        return not plan or (
            plan["state"] == "active"
            and plan["result"] is None
            and plan["charged"] < plan["budget"]
            and self.store.work.clock() < plan["stop_at"]
        )

    def claim_filter(self):
        return """ AND NOT EXISTS(SELECT 1 FROM work_chain mc JOIN milestone_attempts ma ON ma.origin=mc.origin
          JOIN milestone_plans mp ON mp.room=ma.room WHERE mc.work=w.id AND
          (mp.state!='active' OR ma.result IS NOT NULL OR mp.charged>=mp.budget OR mp.stop_at<=?))"""

    def charge(self, work):
        row = self.db.execute(
            """SELECT p.room,w.epoch,w.created,w.expires FROM group_work w JOIN work_chain c ON c.work=w.id
              JOIN milestone_attempts a ON a.origin=c.origin JOIN milestone_plans p ON p.room=a.room WHERE w.id=?""",
            (work,),
        ).fetchone()
        if not row:
            return
        now = self.store.work.clock()
        self.db.execute(
            "UPDATE milestone_plans SET charged=charged+1 WHERE room=?", (row["room"],)
        )
        created = datetime.fromisoformat(
            row["created"].replace("Z", "+00:00")
        ).timestamp()
        if row["epoch"] and row["expires"] is not None:
            # A replacement counts as a new start. Do not count the previous
            # lease itself again as queue waiting time.
            created = min(now, row["expires"])
            self.db.execute(
                "UPDATE milestone_charges SET ended=MAX(at,?) WHERE work=? AND epoch=? AND ended IS NULL",
                (created, work, row["epoch"]),
            )
        self.db.execute(
            "INSERT INTO milestone_charges VALUES(?,?,?,?,?,NULL)",
            (work, row["epoch"] + 1, row["room"], now, max(0, now - created)),
        )

    def open_step(self, plan):
        steps = json.loads(plan["recipe"])["stages"]
        step = steps[plan["step"]]
        public = self.control.room(plan["project"], plan["room"])
        mgr = self.db.execute(
            "SELECT 1 FROM control_grants WHERE project=? AND id=? AND role='manager' AND token_hash IS NOT NULL AND expires>?",
            (plan["project"], plan["manager"], self.store.work.clock()),
        ).fetchone()
        if not mgr:
            self.stop(plan, "needs_attention", "manager grant expired or revoked")
            return
        text = (
            f"PROJECT_STAGE {step['key']} ({plan['step'] + 1}/{len(steps)})\n{step['objective']}\n"
            f"Required independent reviewer template: {step['reviewer']}. "
            f"Required current-stage file updates: {encode(step['writers'])}. Required named checks: {encode(step['checks'])}. "
            f"After that independent review reaches you, close this stage with exactly STAGE_ACCEPTED {step['key']} and no mentions."
        )
        task = self.control.dispatch(
            self.control.project(plan["project"]),
            plan["room"],
            {"id": plan["manager"]},
            {"text": text, "targetId": public["leader"]},
        )
        check(task["executionId"], "MILESTONE_LEADER_UNAVAILABLE", 409)
        self.db.execute(
            "INSERT INTO milestone_attempts(origin,room,step,started,baseline) VALUES(?,?,?,?,?)",
            (
                task["sourceMessageId"],
                plan["room"],
                plan["step"],
                self.store.work.clock(),
                encode(
                    {
                        r["name"]: r["rev"]
                        for r in self.db.execute(
                            "SELECT name,rev FROM delivery_files WHERE room=?",
                            (plan["room"],),
                        )
                    }
                ),
            ),
        )

    def stop(self, plan, state, why):
        self.db.execute(
            "UPDATE milestone_plans SET state=?,reason=? WHERE room=?",
            (state, why, plan["room"]),
        )
        open_attempts = self.db.execute(
            "SELECT origin FROM milestone_attempts WHERE room=? AND result IS NULL",
            (plan["room"],),
        ).fetchall()
        now = self.store.work.clock()
        for attempt in open_attempts:
            jobs = self.db.execute(
                "SELECT w.* FROM group_work w JOIN work_chain c ON c.work=w.id WHERE c.origin=? AND w.status IN ('queued','running','stopping')",
                (attempt["origin"],),
            ).fetchall()
            for j in jobs:
                self.store.work.finish(j["room"], j["bot"], j["id"], "cancelled")
                self.db.execute(
                    "UPDATE milestone_charges SET ended=? WHERE work=? AND epoch=? AND ended IS NULL",
                    (now, j["id"], j["epoch"]),
                )
            self.db.execute(
                "UPDATE milestone_attempts SET ended=?,result=? WHERE origin=?",
                (now, state, attempt["origin"]),
            )

    def sweep(self):
        now = self.store.work.clock()
        for p in self.db.execute(
            "SELECT * FROM milestone_plans WHERE state='active' AND (stop_at<=? OR charged>=budget)",
            (now,),
        ).fetchall():
            if now >= p["stop_at"]:
                self.stop(p, "needs_attention", "wall-clock budget reached")
                continue
            active = self.db.execute(
                """SELECT 1 FROM milestone_attempts a JOIN work_chain c ON c.origin=a.origin JOIN group_work w ON w.id=c.work
                WHERE a.room=? AND a.result IS NULL AND w.status='running' AND w.expires>?""",
                (p["room"], now),
            ).fetchone()
            if not active:
                self.stop(p, "needs_attention", "native-start budget reached")
        for p in self.db.execute(
            "SELECT * FROM milestone_plans WHERE state='usage_limited' AND resume_at<=?",
            (now,),
        ).fetchall():
            self._auto_resume(p, now)

    def _auto_resume(self, plan, now):
        """Continue one due quota wait on the same task when policy allows it.

        Only an enabled autoResume recipe is considered; a still-authorized
        manager, an open room, and all of the existing budgets must hold. The
        conditional UPDATE makes concurrent sweeps single-winner, so a repeated
        wakeup cannot requeue or execute the task twice.
        """
        recipe = json.loads(plan["recipe"])
        auto = recipe.get("autoResume") or {}
        if not auto.get("enabled"):
            return
        if not self.db.execute(
            "SELECT 1 FROM control_grants WHERE project=? AND id=? AND role='manager' "
            "AND token_hash IS NOT NULL AND expires>?",
            (plan["project"], plan["manager"], now),
        ).fetchone():
            self.stop(plan, "needs_attention", "manager grant expired or revoked")
            return
        if self.db.execute(
            "SELECT 1 FROM room_settings WHERE room=? AND archived=1", (plan["room"],)
        ).fetchone() or self.db.execute(
            "SELECT 1 FROM room_dissolutions WHERE room=?", (plan["room"],)
        ).fetchone():
            self.stop(plan, "needs_attention", "room closed")
            return
        if (
            plan["auto_resumes"] >= auto["maxAttempts"]
            or plan["resumes"] >= recipe["maxResumes"]
            or plan["charged"] >= plan["budget"]
            or now >= plan["stop_at"]
        ):
            self.stop(plan, "needs_attention", "auto-resume budget reached")
            return
        attempt = self.db.execute(
            "SELECT * FROM milestone_attempts WHERE room=? AND result IS NULL "
            "ORDER BY rowid DESC LIMIT 1",
            (plan["room"],),
        ).fetchone()
        if not attempt:
            self.stop(plan, "needs_attention", "no open attempt")
            return
        work = self.db.execute(
            """SELECT w.id,w.bot FROM group_work w JOIN work_chain c ON c.work=w.id
               WHERE c.origin=? AND w.status='failed' ORDER BY w.rowid DESC LIMIT 1""",
            (attempt["origin"],),
        ).fetchone()
        if not work:
            self.stop(plan, "needs_attention", "no failed task to resume")
            return
        changed = self.db.execute(
            """UPDATE milestone_plans SET state='active',resumes=resumes+1,
               auto_resumes=auto_resumes+1,reason=NULL,failure=NULL,resume_at=NULL
               WHERE room=? AND state='usage_limited' AND auto_resumes=?""",
            (plan["room"], plan["auto_resumes"]),
        ).rowcount
        if changed:
            # Same group_work id, origin and native session lane; no new dispatch.
            self.store.work.requeue(work["id"], plan["room"], work["bot"])

    def evidence(self, plan, step):
        logs = self.db.execute(
            """SELECT d.* FROM delivery_ops d JOIN work_chain c ON c.work=d.work
             WHERE d.room=? AND c.origin=? ORDER BY d.seq""",
            (plan["room"], plan["origin"]),
        ).fetchall()
        receipt = next(
            (
                r
                for r in reversed(logs)
                if r["role"] == step["reviewer"] and r["action"] == "check_delivery"
            ),
            None,
        )
        if not receipt:
            return None
        checks = {c["check"]: c for c in json.loads(receipt["result"])["checks"]}
        verified = {}
        for name in step["checks"]:
            c = checks.get(name)
            if not c or not c["pass"]:
                return None
            cur = self.db.execute(
                "SELECT sha FROM delivery_files WHERE room=? AND name=?",
                (plan["room"], c["file"]),
            ).fetchone()
            if not cur or cur["sha"] != c["sha256"]:
                return None
            verified[c["file"]] = cur["sha"]
        for name, writer in step["writers"].items():
            baseline = json.loads(plan["baseline"])
            if not any(
                r["role"] == writer
                and r["name"] == name
                and r["sha"] == verified.get(name)
                and r["action"] == "write_file"
                and json.loads(r["result"])["revision"] > baseline.get(name, 0)
                and r["seq"] < receipt["seq"]
                for r in logs
            ):
                return None
        return {
            "reviewer": receipt["bot"],
            "reviewSeq": receipt["seq"],
            "versions": verified,
            "checks": step["checks"],
        }

    def after_turn(self, job, body):
        chain = self.db.execute(
            "SELECT origin FROM work_chain WHERE work=?", (job["id"],)
        ).fetchone()
        plan = self.trace(chain["origin"]) if chain else None
        if not plan or plan["state"] != "active" or plan["result"] is not None:
            return
        now = self.store.work.clock()
        self.db.execute(
            "UPDATE milestone_charges SET ended=? WHERE work=? AND epoch=?",
            (now, job["id"], job["epoch"]),
        )
        if now >= plan["stop_at"]:
            self.stop(plan, "needs_attention", "wall-clock budget reached")
            return
        if body["action"] != "complete":
            failure = body.get("failure")
            if failure in ("usage_limit", "disconnected"):
                # A recognizable quota/disconnect interruption: keep the same goal,
                # task and worktree, and wait for the reset. A configured, bounded
                # auto-resume sweep continues it without a new dispatch.
                auto = json.loads(plan["recipe"]).get("autoResume") or {}
                delay = QUOTA_RETRY_SECONDS
                if auto.get("enabled"):
                    delay = auto["delaySeconds"]
                    if plan["auto_resumes"]:
                        delay = min(
                            auto["backoffSeconds"] * (2 ** (plan["auto_resumes"] - 1)),
                            300,
                        )
                self.db.execute(
                    "UPDATE milestone_plans SET state='usage_limited',reason=?,failure=?,resume_at=? WHERE room=?",
                    (failure, failure, now + delay, plan["room"]),
                )
                return
            self.stop(plan, "needs_attention", "stage task " + body["action"])
            return
        pending = self.db.execute(
            "SELECT 1 FROM group_work w JOIN work_chain c ON c.work=w.id WHERE c.origin=? AND w.status IN ('queued','running','stopping')",
            (plan["origin"],),
        ).fetchone()
        if pending:
            return
        steps = json.loads(plan["recipe"])["stages"]
        step = steps[plan["step"]]
        accepted = body.get("content") == [
            {"type": "text", "text": "STAGE_ACCEPTED " + step["key"]}
        ] and not body.get("mentions")
        leader = self.control.room(plan["project"], plan["room"])["leader"]
        ev = self.evidence(plan, step) if accepted and leader == job["bot"] else None
        if not ev or job["requested_by"] != ev["reviewer"]:
            self.stop(
                plan,
                "needs_attention",
                "stage ended without leader acceptance of current independent evidence",
            )
            return
        self.db.execute(
            "UPDATE milestone_attempts SET ended=?,result='accepted',evidence=? WHERE origin=?",
            (now, encode(ev), plan["origin"]),
        )
        if plan["step"] + 1 == len(steps):
            self.db.execute(
                "UPDATE milestone_plans SET state='completed',reason=NULL WHERE room=?",
                (plan["room"],),
            )
            return
        if plan["charged"] >= plan["budget"]:
            self.stop(plan, "needs_attention", "native-start budget reached")
            return
        self.db.execute(
            "UPDATE milestone_plans SET step=step+1 WHERE room=?", (plan["room"],)
        )
        self.open_step(self.get(plan["room"]))

    def status(self, room, *, project=None):
        if project is not None:
            self.control.room(project, room)
        p = self.get(room)
        steps = json.loads(p["recipe"])["stages"]
        attempts = self.db.execute(
            "SELECT step,origin,started,ended,result,evidence FROM milestone_attempts WHERE room=? ORDER BY rowid",
            (room,),
        ).fetchall()
        rows = [
            {
                **dict(a),
                "key": steps[a["step"]]["key"],
                "evidence": json.loads(a["evidence"]) if a["evidence"] else None,
            }
            for a in attempts
        ]
        return {
            "state": p["state"],
            "step": steps[p["step"]]["key"],
            "totalSteps": len(steps),
            "chargedStarts": p["charged"],
            "maxStarts": p["budget"],
            "resumes": p["resumes"],
            "autoResumes": p["auto_resumes"],
            "autoResume": json.loads(p["recipe"]).get("autoResume"),
            "stopAt": p["stop_at"],
            "reason": p["reason"],
            "resumeAt": p["resume_at"],
            "failure": p["failure"],
            "attempts": rows,
        }

    def command(self, room, who, action, operation, *, project=None):
        if project is not None:
            self.control.room(project, room)
        check(who["role"] == "manager", "NOT_AUTHORIZED", 403)
        signature = digest(encode([who["id"], action]))
        row = self.db.execute(
            "SELECT * FROM milestone_commands WHERE room=? AND op=?", (room, operation)
        ).fetchone()
        if row:
            check(row["signature"] == signature, "OPERATION_CONFLICT", 409)
            return json.loads(row["result"])
        p = self.get(room)
        recipe = json.loads(p["recipe"])
        now = self.store.work.clock()
        if action in ("start", "resume"):
            self.store.require_active_room(room)
        if action == "start":
            check(p["state"] == "configured", "INVALID_STAGE_STATE", 409)
            self.db.execute(
                "UPDATE milestone_plans SET state='active',manager=?,stop_at=? WHERE room=?",
                (who["id"], now + recipe["maxSeconds"], room),
            )
            self.open_step(self.get(room))
        elif action == "resume":
            check(
                p["state"] in ("paused", "needs_attention", "usage_limited")
                and p["resumes"] < recipe["maxResumes"]
                and p["charged"] < p["budget"]
                and now < p["stop_at"],
                "STAGE_BUDGET_OR_STATE",
                409,
            )
            if p["state"] == "usage_limited":
                check(now >= (p["resume_at"] or 0), "QUOTA_WAIT", 409)
                attempt = self.db.execute(
                    "SELECT * FROM milestone_attempts WHERE room=? AND result IS NULL ORDER BY rowid DESC LIMIT 1",
                    (room,),
                ).fetchone()
                check(attempt, "NO_OPEN_ATTEMPT", 409)
                work = self.db.execute(
                    """SELECT w.id,w.bot FROM group_work w JOIN work_chain c ON c.work=w.id
                        WHERE c.origin=? AND w.status='failed' ORDER BY w.rowid DESC LIMIT 1""",
                    (attempt["origin"],),
                ).fetchone()
                check(work, "NO_FAILED_TASK", 409)
                # Re-queue the same task identity and worktree; do not open a new dispatch.
                self.store.work.requeue(work["id"], room, work["bot"])
                self.db.execute(
                    "UPDATE milestone_plans SET state='active',manager=?,resumes=resumes+1,reason=NULL,failure=NULL,resume_at=NULL WHERE room=?",
                    (who["id"], room),
                )
            else:
                self.db.execute(
                    "UPDATE milestone_plans SET state='active',manager=?,resumes=resumes+1,reason=NULL WHERE room=?",
                    (who["id"], room),
                )
                self.open_step(self.get(room))
        elif action == "pause":
            check(p["state"] in ("active", "usage_limited"), "INVALID_STAGE_STATE", 409)
            self.stop(p, "paused", "paused by manager")
        elif action == "cancel":
            check(
                p["state"] in ("configured", "paused", "active", "needs_attention", "usage_limited"),
                "INVALID_STAGE_STATE",
                409,
            )
            self.stop(p, "cancelled", "cancelled by manager")
        else:
            check(False, "INVALID_STAGE_ACTION")
        result = self.status(room, project=project)
        self.db.execute(
            "INSERT INTO milestone_commands VALUES(?,?,?,?)",
            (room, operation, signature, encode(result)),
        )
        return result


def install(app, service):
    async def handle(request):
        hdr = request.headers.getall("Authorization", [])
        check(
            len(hdr) == 1
            and hdr[0].startswith("Bearer ")
            and "X-Chat-Actor" not in request.headers,
            "INVALID_CREDENTIAL",
            401,
        )
        pid, room = request.match_info["project"], request.match_info["room"]
        tok = hdr[0][7:]
        check(not request.query)
        write = request.method == "POST"
        body = {}
        if write:
            check(request.content_type == "application/json")
            try:
                body = await request.json()
            except (ValueError, UnicodeError, RecursionError):
                raise ApiError(400, "INVALID_JSON") from None
            check(isinstance(body, dict) and set(body) == {"operationId"})
            operation = string(body["operationId"], 200)
        with service.store.transaction(True):
            who = service.control.identity(pid, tok)
            check(
                who["role"] in ("manager", "reviewer", "reader"), "NOT_AUTHORIZED", 403
            )
            service.control.room(pid, room)
            service.sweep()
            result = (
                service.command(room, who, request.match_info["action"], operation, project=pid)
                if write
                else service.status(room, project=pid)
            )
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    route = "/selfhost/v1/projects/{project}/rooms/{room}/milestones"
    app.router.add_get(route, handle, allow_head=False)
    app.router.add_post(route + "/{action}", handle)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("db", "project", "room", "recipe"):
        p.add_argument("--" + name, required=True)
    cfg = p.parse_args()
    store = Store(Path(cfg.db))
    try:
        planner = Milestones(store)
        with store.transaction(True):
            planner.configure(
                cfg.project,
                cfg.room,
                json.loads(Path(cfg.recipe).read_text(encoding="utf-8")),
            )
        print("Registered finite milestone plan")
    finally:
        store.db.close()
