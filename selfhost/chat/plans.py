"""A group request divided into steps, each served by one companion turn.

The plan is the group's own record: it names the request message, the organizer and the
ordered steps. Starting or continuing a step queues an ordinary execution tagged with the
plan and its position, so the same runner, lease and stop rules apply. A step that finishes
leaves the plan waiting for the creator's next action; the last one closes it.
"""
from store import ApiError, check, encode, now, string, uid

SCHEMA = """
CREATE TABLE IF NOT EXISTS group_plans (
    id TEXT PRIMARY KEY, room TEXT NOT NULL REFERENCES rooms(id),
    source TEXT NOT NULL REFERENCES messages(id),
    organizer TEXT NOT NULL REFERENCES actors(id),
    creator TEXT NOT NULL REFERENCES actors(id),
    request TEXT NOT NULL, kind TEXT NOT NULL,
    status TEXT NOT NULL, current INTEGER,
    revision INTEGER NOT NULL CHECK(revision>0),
    created TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS plan_source ON group_plans(room,source);
CREATE INDEX IF NOT EXISTS plan_room ON group_plans(room,status,updated);
CREATE TABLE IF NOT EXISTS group_plan_steps (
    plan TEXT NOT NULL REFERENCES group_plans(id) ON DELETE CASCADE,
    position INTEGER NOT NULL, bot TEXT NOT NULL REFERENCES actors(id),
    bot_name TEXT NOT NULL, task TEXT NOT NULL, status TEXT NOT NULL,
    result TEXT REFERENCES messages(id),
    PRIMARY KEY(plan,position)
);
CREATE TABLE IF NOT EXISTS group_plan_notes (
    plan TEXT NOT NULL REFERENCES group_plans(id) ON DELETE CASCADE,
    message TEXT NOT NULL REFERENCES messages(id),
    position INTEGER NOT NULL, created TEXT NOT NULL,
    during_turn INTEGER NOT NULL DEFAULT 0, handled INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(plan,message)
);
CREATE INDEX IF NOT EXISTS plan_notes_order ON group_plan_notes(plan,created);
"""

OPEN = ("proposed", "running", "waiting")
ACTIONS = ("start", "dismiss", "stop", "continue", "retry", "remove", "reassign", "skip")
MAX_STEPS = 6
# The first five turns of a talk queue go on by themselves; the sixth and later wait for the
# person to press 继续 (bot-group-chat.md §4.0).
TALK_AUTO = 5
MAX_REQUEST = 8000
MAX_TASK = 2000
_KEEP = object()


def step_view(row):
    result = {"position": row["position"], "botId": row["bot"],
              "botName": row["bot_name"], "task": row["task"], "status": row["status"]}
    # A talk turn that answered NO_REPLY has no message; the pinned client shows it as skipped
    # only when the field is explicitly null, so always report it.
    result["resultMessageId"] = row["result"]
    return result


class Plans:
    def __init__(self, store):
        self.store = store
        self.db = store.db
        self.db.executescript(SCHEMA)

    def _row(self, room, plan):
        row = self.db.execute("SELECT * FROM group_plans WHERE room=? AND id=?",
                              (room, plan)).fetchone()
        check(row, "PLAN_NOT_FOUND", 404)
        return row

    def _steps(self, plan):
        return self.db.execute("SELECT * FROM group_plan_steps WHERE plan=? ORDER BY position",
                               (plan,)).fetchall()

    def _active(self, plan, position):
        if position is None:
            return None
        return self.db.execute("""SELECT id,status,paused FROM group_work
            WHERE plan=? AND plan_step=? AND status IN ('queued','running','stopping')
            ORDER BY rowid DESC LIMIT 1""", (plan, position)).fetchone()

    def _last(self, plan, position):
        if position is None:
            return None
        return self.db.execute("""SELECT id,status,paused FROM group_work
            WHERE plan=? AND plan_step=? ORDER BY rowid DESC LIMIT 1""",
            (plan, position)).fetchone()

    def view(self, row):
        steps = self._steps(row["id"])
        active = self._active(row["id"], row["current"])
        last = self._last(row["id"], row["current"])
        result = {"id": row["id"], "revision": row["revision"],
                  "source_message_id": row["source"], "request_text": row["request"],
                  "organizer_id": row["organizer"], "creator_id": row["creator"],
                  "status": row["status"], "current_step": row["current"],
                  "steps": [step_view(step) for step in steps], "kind": row["kind"],
                  "created_at": row["created"], "updated_at": row["updated"]}
        if row["kind"] == "talk":
            result["supportsPendingSkip"] = True
        if active is not None:
            result["activeExecution"] = {"id": active["id"], "status": active["status"],
                                         "paused": bool(active["paused"])}
        if last is not None:
            result["lastExecution"] = {"id": last["id"], "status": last["status"],
                                       "paused": bool(last["paused"])}
        result["note_message_ids"] = [note[0] for note in self.db.execute(
            "SELECT message FROM group_plan_notes WHERE plan=? ORDER BY created,rowid",
            (row["id"],))]
        return result

    def list(self, room, actor, query):
        if self.store.direct_room(room):
            return []
        ids = query.get("ids")
        if ids is not None:
            check(isinstance(ids, str) and len(ids) <= 5000)
            wanted = [value for value in ids.split(",") if value]
            check(len(wanted) <= 50 and all(0 < len(value) <= 100 for value in wanted))
            if not wanted:
                return []
            placeholders = ",".join("?" for _ in wanted)
            rows = self.db.execute(f"""SELECT * FROM group_plans WHERE room=? AND id IN ({placeholders})
                ORDER BY created, rowid""", (room, *wanted)).fetchall()
            return [self.view(row) for row in rows]
        rows = self.db.execute("""SELECT * FROM group_plans WHERE room=?
            ORDER BY (status IN ('proposed','running','waiting')) DESC, updated DESC LIMIT 50""",
            (room,)).fetchall()
        return [self.view(row) for row in rows]

    def _joined_bot(self, room, actor, *, usable=False):
        row = self.db.execute("""SELECT a.id,a.name,a.kind FROM members m
            JOIN actors a ON a.id=m.actor WHERE m.room=? AND m.actor=?""", (room, actor)).fetchone()
        check(row is not None and row["kind"] == "bot", "MEMBER_UNAVAILABLE", 409)
        if usable:
            # A companion whose group grant was withdrawn cannot be given another turn.
            check(self.store.access(room, actor)[0] != "none", "MEMBER_UNAVAILABLE", 409)
        return row

    def may_manage(self, plan, room, actor):
        return actor == plan["creator"] or self.store.role(room, actor) in ("owner", "admin")

    def create(self, room, user, actor, body):
        check(actor == user and self.store.actor(actor)["kind"] == "human", "FORBIDDEN", 403)
        self.store.require_active_room(room)
        check(not self.store.direct_room(room), "GROUP_REQUIRED", 400)
        self.store.role(room, actor)
        check(set(body) == {"operationId", "sourceMessageId", "organizerId", "request", "steps"},
              "UNSUPPORTED_CAPABILITY", 400)
        source = string(body.get("sourceMessageId"), 100)
        message = self.store.message(room, source)
        check(not message.get("deleted") and message.get("author", {}).get("kind") != "system",
              "INVALID_PARAMS", 400)
        organizer = string(body.get("organizerId"), 100)
        self._joined_bot(room, organizer)
        request = body.get("request")
        check(isinstance(request, str) and 0 < len(request) <= MAX_REQUEST, "INVALID_PARAMS", 400)
        drafts = body.get("steps")
        check(isinstance(drafts, list) and 0 < len(drafts) <= MAX_STEPS, "INVALID_PARAMS", 400)
        steps = []
        for draft in drafts:
            check(isinstance(draft, dict) and set(draft) == {"botId", "task"}, "INVALID_PARAMS", 400)
            bot = string(draft.get("botId"), 100)
            task = draft.get("task")
            check(isinstance(task, str) and 0 < len(task) <= MAX_TASK, "INVALID_PARAMS", 400)
            steps.append((self._joined_bot(room, bot), task))
        check(self.db.execute("SELECT 1 FROM group_plans WHERE room=? AND source=?",
                              (room, source)).fetchone() is None, "PLAN_EXISTS", 409)
        # A held request that was already released (answered, or cancelled by the host) must
        # not come back as a late card: cancel-planning fences a decision that lost the race.
        held = self.db.execute("SELECT released FROM message_deferrals WHERE room=? AND message=?",
                               (room, source)).fetchone()
        check(held is None or held["released"] is None, "PLAN_CLOSED", 409)
        # One group carries one unfinished arrangement. A fresh request may replace an
        # unstarted card of its own (the old card becomes superseded); a running or waiting
        # one must be finished or stopped first, and another member's proposed card is not
        # this member's to replace.
        open_rows = self.db.execute("""SELECT * FROM group_plans WHERE room=?
            AND status IN ('proposed','running','waiting') ORDER BY rowid""", (room,)).fetchall()
        for old in open_rows:
            check(old["status"] == "proposed" and old["creator"] == actor, "PLAN_OPEN", 409)
        for old in open_rows:
            self._changed(old, status="superseded")
        plan, stamp = uid(), now()
        self.db.execute("""INSERT INTO group_plans
            (id,room,source,organizer,creator,request,kind,status,current,revision,created,updated)
            VALUES(?,?,?,?,?,?,'work','proposed',NULL,1,?,?)""",
            (plan, room, source, organizer, actor, request, stamp, stamp))
        for position, (bot, task) in enumerate(steps):
            self.db.execute("""INSERT INTO group_plan_steps
                (plan,position,bot,bot_name,task,status) VALUES(?,?,?,?,?,'pending')""",
                (plan, position, bot["id"], bot["name"], task))
        # The plan owns this request now: a later release must not add an unplanned turn.
        self.db.execute("""UPDATE message_deferrals SET released=?
            WHERE room=? AND message=? AND released IS NULL""", (stamp, room, source))
        row = self._row(room, plan)
        self._attach_card(row)
        self._emit(row, "proposed")
        return self.view(row)

    def open_card(self, room):
        """The card the group is working through, if any (discussion queue or arrangement)."""
        return self.db.execute("""SELECT * FROM group_plans WHERE room=?
            AND status IN ('proposed','running','waiting') ORDER BY rowid LIMIT 1""",
            (room,)).fetchone()

    def close_waiting_talk(self, room):
        """A qualifying new message replaces a queue that was waiting for 继续."""
        rows = self.db.execute("""SELECT * FROM group_plans WHERE room=? AND kind='talk'
            AND status='waiting' ORDER BY rowid""", (room,)).fetchall()
        for old in rows:
            self._changed(old, status="stopped")
            self._cancel_active(old)
        return bool(rows)

    def supplement(self, room, plan, message):
        """Hand words the organizer added mid-queue to the turn that is answering them.

        §4.0: while a discussion turn is running, an unaddressed message from the organizer
        (or an admin) in an "all" group is a supplement to that turn, not a new question. The
        message already sits in the timeline; this records the link the client shows. A live
        runner learns about it with the next claim; an answer already under way cannot be
        interrupted by this server.
        """
        check(plan["kind"] == "talk" and plan["status"] == "running", "PLAN_CLOSED", 409)
        check(plan["current"] is not None, "PLAN_CLOSED", 409)
        active = self._active(plan["id"], plan["current"])
        during = 1 if active is not None and active["status"] == "running" else 0
        self.db.execute("""INSERT OR IGNORE INTO group_plan_notes
            (plan,message,position,created,during_turn) VALUES(?,?,?,?,?)""",
            (plan["id"], message["id"], plan["current"], now(), during))
        self._emit(plan, plan["status"])

    def open_talk(self, room, message, targets):
        """Open the server's turn-taking queue for a request that wakes several companions.

        §4.0: one companion speaks at a time. The first five turns go on by themselves and
        the sixth waits for 继续. The caller closes a queue that was waiting for 继续 and
        keeps messages posted while a turn is running out of a second queue.
        """
        check(self.store.single_speaker)
        self.store.require_active_room(room)
        check(not self.store.direct_room(room), "GROUP_REQUIRED", 400)
        check(len(targets) > 1)
        open_rows = self.db.execute("""SELECT * FROM group_plans WHERE room=?
            AND status IN ('proposed','running','waiting') ORDER BY rowid""", (room,)).fetchall()
        check(not open_rows, "PLAN_OPEN", 409)
        text = "".join(block.get("text", "") for block in message.get("content", [])
                       if isinstance(block, dict) and block.get("type") == "text")
        plan, stamp = uid(), now()
        self.db.execute("""INSERT INTO group_plans
            (id,room,source,organizer,creator,request,kind,status,current,revision,created,updated)
            VALUES(?,?,?,?,?,?,'talk','running',0,1,?,?)""",
            (plan, room, message["id"], message["authorId"], message["authorId"],
             text[:MAX_REQUEST] or "…", stamp, stamp))
        for position, bot in enumerate(targets):
            self.db.execute("""INSERT INTO group_plan_steps
                (plan,position,bot,bot_name,task,status) VALUES(?,?,?,?,'','pending')""",
                (plan, position, bot["id"], bot["name"]))
        row = self._row(room, plan)
        self._attach_card(row)
        self._begin(row, 0, self._steps(plan)[0])
        self._emit(row, "running")
        return plan

    def comment(self, room, user, actor, plan_id, body):
        """Add the requester's words to the step the plan is working on.

        The desktop sends an unaddressed message to this route while a plan is running or
        waiting for the next action. The message stays in the timeline but wakes nobody by
        itself: it becomes context for the current step. While that step is running the note
        is picked up after the turn and the same companion continues; while the plan waits,
        the note starts a rework of the step that just finished.
        """
        self.store.require_active_room(room)
        check(not self.store.direct_room(room), "GROUP_REQUIRED", 400)
        plan = self._row(room, plan_id)
        check(plan["status"] in ("running", "waiting"), "PLAN_CLOSED", 409)
        # A talk queue waiting for 继续 takes a new request, not a rework of the last answer.
        if plan["kind"] == "talk":
            check(plan["status"] == "running", "PLAN_CLOSED", 409)
        check(self.may_manage(plan, room, actor), "ROLE_REQUIRED", 403)
        check(plan["current"] is not None, "PLAN_CLOSED", 409)
        check(not body.get("deferExecution"), "INVALID_PARAMS", 400)
        steps = self._steps(plan["id"])
        position = plan["current"]
        check(position < len(steps), "PLAN_CLOSED", 409)
        if plan["status"] == "waiting":
            # A rework is the only reason to accept a note now; refuse before storing it if
            # the step's companion can no longer take the work.
            self._joined_bot(room, steps[position]["bot"], usable=True)
        active = self._active(plan["id"], position)
        during_turn = 1 if plan["status"] == "running" and active is not None \
            and active["status"] in ("running", "stopping") else 0
        message = self.store.post(room, actor, body, quiet=True)
        stamp = now()
        self.db.execute("""INSERT INTO group_plan_notes
            (plan,message,position,created,during_turn) VALUES(?,?,?,?,?)""",
            (plan["id"], message["id"], position, stamp, during_turn))
        if plan["status"] == "waiting":
            self._begin(plan, position, steps[position], reuse=True)
            self._changed(plan, status="running")
        else:
            self._emit(plan, plan["status"])
        return message

    def act(self, room, user, actor, plan_id, body):
        self.store.require_active_room(room)
        check(not self.store.direct_room(room), "GROUP_REQUIRED", 400)
        action = body.get("action")
        check(isinstance(action, str) and action in ACTIONS, "UNSUPPORTED_ACTION", 400)
        allowed = {"operationId", "expectedRevision", "action"}
        if action in ("remove", "reassign", "skip"):
            allowed.add("position")
        if action == "reassign":
            allowed.add("botId")
        if action == "skip":
            allowed.add("executionId")
        check(set(body) <= allowed, "INVALID_PARAMS", 400)
        expected = body.get("expectedRevision")
        check(type(expected) is int and expected >= 1, "INVALID_PARAMS", 400)
        plan = self._row(room, plan_id)
        check(expected == plan["revision"], "REVISION_CONFLICT", 409,
              {"revision": plan["revision"]})
        if action == "stop":
            # Ending a plan ends its unfinished steps too, so only the person who asked for it
            # may do so; group management alone never cancels somebody else's companions.
            check(actor == plan["creator"], "ROLE_REQUIRED", 403)
            if self.store.single_speaker:
                # §4.0 stop ownership: a personal companion only obeys its owner. Stopping part
                # of a card is not implemented, so a card spanning several owners is refused
                # rather than cancelling turns the caller does not own.
                check(self._stops_all_itself(plan, actor), "ROLE_REQUIRED", 403)
        else:
            check(self.may_manage(plan, room, actor), "ROLE_REQUIRED", 403)
        position = body.get("position")
        if action in ("remove", "reassign"):
            check(type(position) is int and 0 <= position <= 11, "INVALID_PARAMS", 400)
        if action == "start":
            check(plan["status"] == "proposed", "PLAN_CLOSED", 409)
            steps = self._steps(plan["id"])
            for step in steps:
                self._joined_bot(room, step["bot"], usable=True)
            self._begin(plan, 0, steps[0])
            self._changed(plan, status="running", current=0)
        elif action == "dismiss":
            check(plan["status"] == "proposed", "PLAN_CLOSED", 409)
            self._changed(plan, status="dismissed")
        elif action == "stop":
            check(plan["status"] in OPEN, "PLAN_CLOSED", 409)
            # Close first: what settles from here on must not reopen the steps.
            self._changed(plan, status="stopped")
            self._cancel_active(plan)
        elif action == "continue":
            check(plan["status"] == "waiting" and plan["current"] is not None, "PLAN_CLOSED", 409)
            steps = self._steps(plan["id"])
            current = plan["current"]
            check(current < len(steps) and (steps[current]["status"] == "done" or
                  plan["kind"] == "talk" and steps[current]["status"] == "skipped"), "PLAN_CLOSED", 409)
            following = self._next_talk_step(plan, current) if plan["kind"] == "talk" else current + 1
            check(following is not None and following < len(steps) and steps[following]["status"] == "pending",
                  "PLAN_CLOSED", 409)
            self._joined_bot(room, steps[following]["bot"], usable=True)
            self._begin(plan, following, steps[following])
            self._changed(plan, status="running", current=following)
        elif action == "retry":
            check(plan["status"] == "waiting" and plan["current"] is not None, "PLAN_CLOSED", 409)
            steps = self._steps(plan["id"])
            current = plan["current"]
            check(current < len(steps) and steps[current]["status"] == "failed", "PLAN_CLOSED", 409)
            self._joined_bot(room, steps[current]["bot"], usable=True)
            self._begin(plan, current, steps[current], reuse=True)
            self._changed(plan, status="running")
        elif action == "remove":
            check(plan["status"] == "proposed", "PLAN_CLOSED", 409)
            steps = self._steps(plan["id"])
            check(len(steps) > 1, "INVALID_PARAMS", 400)
            check(position < len(steps), "INVALID_PARAMS", 400)
            self.db.execute("DELETE FROM group_plan_steps WHERE plan=? AND position=?",
                            (plan["id"], position))
            self.db.execute("""UPDATE group_plan_steps SET position=position-1
                WHERE plan=? AND position>?""", (plan["id"], position))
            self._changed(plan)
            self._refresh_card(plan)
        elif action == "reassign":
            bot_id = body.get("botId")
            check(isinstance(bot_id, str) and 0 < len(bot_id) <= 100, "INVALID_PARAMS", 400)
            steps = self._steps(plan["id"])
            check(position < len(steps), "INVALID_PARAMS", 400)
            step = steps[position]
            check(plan["status"] == "proposed" or
                  (plan["status"] == "waiting" and step["status"] in ("pending", "failed")),
                  "PLAN_CLOSED", 409)
            bot = self._joined_bot(room, bot_id)
            self.db.execute("""UPDATE group_plan_steps SET bot=?,bot_name=? WHERE plan=? AND position=?""",
                            (bot["id"], bot["name"], plan["id"], position))
            self._changed(plan)
            self._refresh_card(plan)
        else:
            self._skip_talk(plan, user, body)
        return self.view(self._row(room, plan["id"]))

    def _next_talk_step(self, plan, position):
        return next((step["position"] for step in self._steps(plan["id"])
                     if step["position"] > position and step["status"] == "pending"), None)

    def _advance_talk(self, plan, position):
        following = self._next_talk_step(plan, position)
        if following is None:
            self._changed(plan, status="done")
        elif following < TALK_AUTO:
            self._begin(plan, following, self._steps(plan["id"])[following])
            self._changed(plan, status="running", current=following)
        else:
            self._changed(plan, status="waiting")

    def _skip_talk(self, plan, user, body):
        check(plan["kind"] == "talk" and plan["status"] in ("running", "waiting")
              and plan["current"] is not None, "PLAN_CLOSED", 409)
        position = body.get("position")
        steps = self._steps(plan["id"])
        check(type(position) is int and 0 <= position < len(steps), "INVALID_PARAMS", 400)
        step = steps[position]
        # Group manager rights do not imply authority over another person's companion. The
        # public Cindy has no owner; the person who asked for the card is its requester.
        check(self._may_stop_step(plan, step, user), "ROLE_REQUIRED", 403)
        current = plan["current"]
        if position > current:
            check(step["status"] == "pending" and "executionId" not in body, "PLAN_CLOSED", 409)
            self.db.execute("UPDATE group_plan_steps SET status='skipped' WHERE plan=? AND position=?",
                            (plan["id"], position))
            if (plan["status"] == "waiting" and steps[current]["status"] in ("done", "skipped")
                    and self._next_talk_step(plan, current) is None):
                self._changed(plan, status="done")
            else:
                self._changed(plan)
            return
        check(position == current and plan["status"] == "running", "PLAN_CLOSED", 409)
        active = self._active(plan["id"], current)
        check(active is not None and body.get("executionId") == active["id"], "PLAN_CLOSED", 409)
        check(active["status"] == "queued", "TURN_ALREADY_STARTED", 409)
        self.store.work.finish(plan["room"], step["bot"], active["id"], "cancelled")
        self.db.execute("UPDATE group_plan_steps SET status='skipped' WHERE plan=? AND position=?",
                        (plan["id"], position))
        self._advance_talk(plan, position)

    def _may_stop_step(self, plan, step, actor):
        if self.store.is_assistant(plan["room"], step["bot"]):
            return plan["creator"] == actor
        return self.store.actor(step["bot"])["owner"] == actor

    def _stops_all_itself(self, plan, actor):
        for step in self._steps(plan["id"]):
            if step["status"] not in ("done", "skipped") and not self._may_stop_step(plan, step, actor):
                return False
        return True

    def _begin(self, plan, position, step, *, reuse=False):
        room, work = plan["room"], self.store.work
        if not reuse and self._latest(plan, position) is not None:
            raise ApiError(409, "PLAN_CLOSED")
        if reuse:
            latest = self.db.execute("""SELECT id,status FROM group_work WHERE plan=? AND plan_step=?
                ORDER BY rowid DESC LIMIT 1""", (plan["id"], position)).fetchone()
            if latest is not None and latest["status"] in ("queued", "running", "stopping"):
                raise ApiError(409, "PLAN_CLOSED")
            if latest is None:
                work.enqueue_plan(room, plan["id"], position, step["bot"], plan["source"],
                                  plan["creator"])
            else:
                # A failed step may have been handed to another companion before its retry.
                self.db.execute("UPDATE group_work SET bot=? WHERE id=?",
                                (step["bot"], latest["id"]))
                work.requeue(latest["id"], room, step["bot"])
        else:
            work.enqueue_plan(room, plan["id"], position, step["bot"], plan["source"],
                              plan["creator"])
        self.db.execute("UPDATE group_plan_steps SET status='running' WHERE plan=? AND position=?",
                        (plan["id"], position))
        # Notes this turn was started with have reached it; only notes that arrive during the
        # run are left to decide whether the same step continues afterwards.
        self.db.execute("""UPDATE group_plan_notes SET handled=1
            WHERE plan=? AND position=? AND handled=0""", (plan["id"], position))

    def _cancel_active(self, plan):
        if plan["current"] is None:
            return
        active = self._active(plan["id"], plan["current"])
        if active is None:
            return
        if active["status"] == "queued":
            self.store.work.finish(plan["room"], self._steps(plan["id"])[plan["current"]]["bot"],
                                   active["id"], "cancelled")
        elif active["status"] == "running":
            self.db.execute("UPDATE group_work SET status='stopping',updated=? WHERE id=?",
                            (now(), active["id"]))
            self.store.work.notify(plan["room"], self._steps(plan["id"])[plan["current"]]["bot"],
                                   active["id"], "stopping")

    def _changed(self, plan, *, status=None, current=_KEEP):
        assignments, args = ["revision=revision+1", "updated=?"], [now()]
        if status is not None:
            assignments.append("status=?")
            args.append(status)
        if current is not _KEEP:
            assignments.append("current=?")
            args.append(current)
        args.append(plan["id"])
        self.db.execute(f"UPDATE group_plans SET {','.join(assignments)} WHERE id=?", args)
        row = self.db.execute("SELECT status FROM group_plans WHERE id=?", (plan["id"],)).fetchone()
        self._emit({"id": plan["id"], "room": plan["room"]}, row["status"])

    def _emit(self, plan, status=None):
        self.store.emit("conversation:" + plan["room"], "plan.changed", plan["id"],
                        {"status": status, "conversationId": plan["room"]})

    def _latest(self, plan, position):
        return self.db.execute("""SELECT id FROM group_work WHERE plan=? AND plan_step=?
            ORDER BY rowid DESC LIMIT 1""", (plan["id"], position)).fetchone()

    def after_turn(self, work, action, posted_id):
        """A plan step's execution settled through its runner."""
        plan = self.db.execute("SELECT * FROM group_plans WHERE id=?", (work["plan"],)).fetchone()
        if plan is None or plan["status"] not in OPEN or plan["current"] != work["plan_step"]:
            return
        latest = self._latest(plan, work["plan_step"])
        if latest is None or latest["id"] != work["id"]:
            return
        step = self.db.execute("SELECT * FROM group_plan_steps WHERE plan=? AND position=?",
                               (plan["id"], work["plan_step"])).fetchone()
        if step is None or step["status"] != "running":
            return
        if action == "complete":
            self.db.execute("""UPDATE group_plan_steps SET status='done',result=?
                WHERE plan=? AND position=?""", (posted_id, plan["id"], work["plan_step"]))
            if plan["kind"] == "talk":
                # The queue advances itself through its first five turns; from the sixth on
                # each turn waits for the person to press 继续 (§4.0).
                self._advance_talk(plan, work["plan_step"])
                return
            # Words the requester added mid-turn belong to this step. Keep the answer and let
            # the same companion continue once, instead of stopping at 继续.
            waiting_note = self.db.execute("""SELECT 1 FROM group_plan_notes
                WHERE plan=? AND position=? AND during_turn=1 AND handled=0""",
                (plan["id"], work["plan_step"])).fetchone()
            if waiting_note is not None:
                try:
                    self._joined_bot(plan["room"], step["bot"], usable=True)
                    self._begin(plan, work["plan_step"], step, reuse=True)
                except ApiError:
                    pass
                else:
                    self._changed(plan, status="running")
                    return
            final = work["plan_step"] == len(self._steps(plan["id"])) - 1
            self._changed(plan, status="done" if final else "waiting")
        elif action in ("fail", "cancel"):
            self.db.execute("UPDATE group_plan_steps SET status='failed' WHERE plan=? AND position=?",
                            (plan["id"], work["plan_step"]))
            self._changed(plan, status="waiting")

    def execution_ended(self, work, *, owned_stop=False):
        """An execution was cancelled or settled by its lease, outside the plan's own actions."""
        row = self.db.execute("SELECT * FROM group_work WHERE id=?", (work,)).fetchone()
        if row is None or not row["plan"]:
            return
        plan = self.db.execute("SELECT * FROM group_plans WHERE id=?", (row["plan"],)).fetchone()
        if plan is None or plan["status"] not in OPEN or plan["current"] != row["plan_step"]:
            return
        latest = self._latest(plan, row["plan_step"])
        if latest is None or latest["id"] != row["id"]:
            return
        step = self.db.execute("SELECT * FROM group_plan_steps WHERE plan=? AND position=?",
                               (plan["id"], row["plan_step"])).fetchone()
        if step is None or step["status"] != "running":
            return
        if owned_stop and plan["kind"] == "talk":
            # A human may stop only their own turn. Continue the queue after that turn
            # has actually settled, never while its previous runner still holds a lease.
            self.db.execute("UPDATE group_plan_steps SET status='skipped' WHERE plan=? AND position=?",
                            (plan["id"], row["plan_step"]))
            self._advance_talk(plan, row["plan_step"])
            return
        self.db.execute("UPDATE group_plan_steps SET status='failed' WHERE plan=? AND position=?",
                        (plan["id"], row["plan_step"]))
        self._changed(plan, status="waiting")

    def room_closed(self, room):
        """Archiving or dissolving a group ends the arrangements still open in it."""
        rows = self.db.execute("SELECT * FROM group_plans WHERE room=? AND status IN ('proposed','running','waiting')",
                               (room,)).fetchall()
        for plan in rows:
            self._changed(plan, status="stopped")

    def _fallback(self, plan):
        steps = self._steps(plan["id"])
        if plan["kind"] == "talk":
            return "\n".join(f"{index + 1}. {step['bot_name']}"
                             for index, step in enumerate(steps))
        return "\n".join(f"{index + 1}. {step['bot_name']}: {step['task']}"
                         for index, step in enumerate(steps))

    def _attach_card(self, plan):
        message = self.store.message(plan["room"], plan["source"])
        fallback = self._fallback(plan)
        card = {"type": "card", "namespace": "cindy.plan", "schemaRevision": 1,
                "data": {"planId": plan["id"]}, "fallback": fallback}
        message["content"] = list(message.get("content", [])) + [card]
        self._save_card(plan["room"], plan["source"], message)

    def _refresh_card(self, plan):
        message = self.store.message(plan["room"], plan["source"])
        card = next((block for block in message.get("content", [])
                     if isinstance(block, dict) and block.get("type") == "card"
                     and block.get("namespace") == "cindy.plan"
                     and block.get("data", {}).get("planId") == plan["id"]), None)
        if card is None:
            return
        card["fallback"] = self._fallback(plan)
        self._save_card(plan["room"], plan["source"], message)

    def _save_card(self, room, source, message):
        message["revision"] = int(message.get("revision", 1)) + 1
        self.db.execute("UPDATE messages SET body=? WHERE room=? AND id=?",
                        (encode(message), room, source))
        self.store.emit("conversation:" + room, "message.updated", source, {"message": message})
