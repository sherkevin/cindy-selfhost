"""Durable, text-only execution delivery. The caller owns the SQLite transaction."""
import time

from store import check, now, string, uid


WORK_TABLE = """CREATE TABLE IF NOT EXISTS group_work (
    id TEXT PRIMARY KEY, room TEXT NOT NULL REFERENCES rooms(id),
    bot TEXT NOT NULL REFERENCES actors(id), source TEXT NOT NULL REFERENCES messages(id),
    requested_by TEXT NOT NULL REFERENCES actors(id), lane TEXT NOT NULL, seq INTEGER NOT NULL,
    depth INTEGER NOT NULL, status TEXT NOT NULL, epoch INTEGER NOT NULL DEFAULT 0,
    executor TEXT, expires REAL, created TEXT NOT NULL, updated TEXT NOT NULL,
    mask_owner TEXT REFERENCES actors(id), mask_kind TEXT,
    plan TEXT NOT NULL DEFAULT '', plan_step INTEGER NOT NULL DEFAULT -1,
    UNIQUE (bot,source,plan,plan_step)
);
"""
WORK_INDEXES = """
CREATE INDEX IF NOT EXISTS work_lane ON group_work(bot,room,lane,status,seq);
CREATE INDEX IF NOT EXISTS work_claim ON group_work(bot,status,expires);
CREATE INDEX IF NOT EXISTS work_stopping ON group_work(status,expires);
"""
SCHEMA = WORK_TABLE + WORK_INDEXES + """
CREATE TABLE IF NOT EXISTS work_claims (
    bot TEXT NOT NULL, op TEXT NOT NULL, executor TEXT NOT NULL, target TEXT,
    work TEXT NOT NULL REFERENCES group_work(id), epoch INTEGER NOT NULL, PRIMARY KEY (bot,op)
);
CREATE TABLE IF NOT EXISTS work_chain (
    work TEXT PRIMARY KEY REFERENCES group_work(id), origin TEXT NOT NULL REFERENCES messages(id)
);
CREATE INDEX IF NOT EXISTS work_by_origin ON work_chain(origin);
"""

LEASE_SECONDS = 90
MAX_HANDOFFS = 12
MAX_JOBS_PER_ORIGIN = 64


def view(row, access=("chat", 1)):
    result = {"id": row["id"], "conversation_id": row["room"], "bot_id": row["bot"],
              "source_message_id": row["source"], "requester_id": row["requested_by"],
              "context_seq": str(row["seq"]), "epoch": row["epoch"], "status": row["status"],
              "access_mode": access[0], "access_revision": access[1],
              "created_at": row["created"], "updated_at": row["updated"]}
    if row["mask_owner"]:
        # A stand-in speaks for its own person, so the group grant of a member never applies to it.
        result.update({"mask_owner_id": row["mask_owner"], "mask_kind": row["mask_kind"],
                       "access_mode": "owner", "access_revision": 1})
    if row["plan"]:
        # A plan step: the runner reads the plan and serves that one step.
        result.update({"plan_id": row["plan"], "plan_step": row["plan_step"]})
    return result


class GroupWork:
    def __init__(self, store, clock=time.time):
        self.store = store
        self.db = store.db
        self.clock = clock
        self.host_managed = None
        self.milestones = None
        self.recruitment = None
        self.mask = None
        self.plans = None
        self.db.executescript(SCHEMA)
        # A database created before personal proxy replies gains the two columns in place.
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(group_work)")}
        for name, kind in (("mask_owner", "TEXT REFERENCES actors(id)"), ("mask_kind", "TEXT")):
            if name not in columns:
                self.db.execute(f"ALTER TABLE group_work ADD COLUMN {name} {kind}")
        for name, kind in (("plan", "TEXT NOT NULL DEFAULT ''"), ("plan_step", "INTEGER NOT NULL DEFAULT -1")):
            if name not in columns:
                self.db.execute(f"ALTER TABLE group_work ADD COLUMN {name} {kind}")
                columns.add(name)
        # A plan gives one companion several turns on the same request message, so the
        # earlier (bot,source) key cannot express every step. Rebuild the table once for
        # databases whose rows predate plans; children reference it by name and keep their rows.
        if not self._plan_key():
            self._rebuild_work_table()

    def _plan_key(self):
        """Whether the work table already distinguishes a plan's steps in its unique key."""
        for index in self.db.execute("PRAGMA index_list(group_work)").fetchall():
            if not index["unique"]:
                continue
            names = [column["name"] for column in
                     self.db.execute(f"PRAGMA index_info('{index['name']}')").fetchall()]
            if names == ["bot", "source", "plan", "plan_step"]:
                return True
        return False

    def _rebuild_work_table(self):
        self.db.execute("PRAGMA foreign_keys=OFF")
        try:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                self.db.execute("""CREATE TABLE group_work_new (
                    id TEXT PRIMARY KEY, room TEXT NOT NULL REFERENCES rooms(id),
                    bot TEXT NOT NULL REFERENCES actors(id), source TEXT NOT NULL REFERENCES messages(id),
                    requested_by TEXT NOT NULL REFERENCES actors(id), lane TEXT NOT NULL, seq INTEGER NOT NULL,
                    depth INTEGER NOT NULL, status TEXT NOT NULL, epoch INTEGER NOT NULL DEFAULT 0,
                    executor TEXT, expires REAL, created TEXT NOT NULL, updated TEXT NOT NULL,
                    mask_owner TEXT REFERENCES actors(id), mask_kind TEXT,
                    plan TEXT NOT NULL DEFAULT '', plan_step INTEGER NOT NULL DEFAULT -1,
                    UNIQUE (bot,source,plan,plan_step))""")
                self.db.execute("""INSERT INTO group_work_new
                    (id,room,bot,source,requested_by,lane,seq,depth,status,epoch,executor,expires,
                     created,updated,mask_owner,mask_kind,plan,plan_step)
                    SELECT id,room,bot,source,requested_by,lane,seq,depth,status,epoch,executor,expires,
                     created,updated,mask_owner,mask_kind,plan,plan_step FROM group_work""")
                self.db.execute("DROP TABLE group_work")
                self.db.execute("ALTER TABLE group_work_new RENAME TO group_work")
                for statement in WORK_INDEXES.strip().splitlines():
                    if statement.strip():
                        self.db.execute(statement)
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
        finally:
            self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA foreign_key_check").fetchall()

    def view(self, row):
        """One execution as a worker reads it, with the group grant it currently runs under."""
        return view(row, self.store.access(row["room"], row["bot"]))

    def notify(self, room, bot, work, status):
        self.store.emit("conversation:"+room, "execution.changed", work,
                        {"status": status, "botId": bot, "conversationId": room})

    def enqueue(self, room, message, depth=0, origin=None, *, targets=None):
        # The room's reply mode decides whether a message that names nobody wakes anyone;
        # explicit mentions are passed through unchanged.
        targets = self.store.response_targets(room, message) if targets is None else targets
        if depth > MAX_HANDOFFS or not targets:
            return
        origin = origin or message["id"]
        queued = self.db.execute("SELECT COUNT(*) FROM work_chain WHERE origin=?", (origin,)).fetchone()[0]
        for target in targets:
            if queued >= MAX_JOBS_PER_ORIGIN:
                break
            if target == message["authorId"] or self.store.actor(target)["kind"] != "bot":
                continue
            # A companion whose group grant was withdrawn is not queued again by a retried mention.
            if self.store.access(room, target)[0] == "none":
                continue
            if self.milestones and not self.milestones.may_enqueue(origin):
                break
            work, stamp = uid(), now()
            self.db.execute("""INSERT INTO group_work
                (id,room,bot,source,requested_by,lane,seq,depth,status,created,updated)
                VALUES(?,?,?,?,?,?,?,?,'queued',?,?)""",
                (work, room, target, message["id"], message["authorId"],
                 message["threadRootId"] or "", int(message["seq"]), depth, stamp, stamp))
            self.db.execute("INSERT INTO work_chain VALUES(?,?)", (work,origin))
            queued += 1
            self.notify(room, target, work, "queued")

    def revoke(self, room, target):
        rows = self.db.execute("""SELECT id,bot FROM group_work
            WHERE room=? AND (bot=? OR requested_by=?) AND status IN ('queued','running','stopping')""",
            (room, target, target)).fetchall()
        for row in rows:
            self.finish(room, row["bot"], row["id"], "cancelled")
            self._plan_ended(row["id"])

    def revoke_bot(self, room, bot):
        """Stop what this companion still has queued or running in one group."""
        rows = self.db.execute("""SELECT id FROM group_work
            WHERE room=? AND bot=? AND status IN ('queued','running','stopping')""", (room, bot)).fetchall()
        for row in rows:
            self.finish(room, bot, row["id"], "cancelled")
            self._plan_ended(row["id"])

    def _plan_ended(self, work):
        if self.plans is not None:
            self.plans.execution_ended(work)

    def enqueue_plan(self, room, plan, position, bot, source, requester):
        """Queue one plan step as an ordinary execution, tagged with its plan and position."""
        stamp, work = now(), uid()
        seq = self.db.execute("SELECT seq FROM rooms WHERE id=?", (room,)).fetchone()[0]
        self.db.execute("""INSERT INTO group_work
            (id,room,bot,source,requested_by,lane,seq,depth,status,created,updated,plan,plan_step)
            VALUES(?,?,?,?,?,'',?,0,'queued',?,?,?,?)""",
            (work, room, bot, source, requester, int(seq), stamp, stamp, plan, position))
        # The step's answer may hand further work on; keep the plan's request as the origin.
        self.db.execute("INSERT OR IGNORE INTO work_chain VALUES(?,?)", (work, source))
        self.notify(room, bot, work, "queued")
        return work

    def requeue(self, work, room, bot):
        """Put a failed plan step's execution back in the queue for a retry."""
        self.db.execute("""UPDATE group_work SET status='queued',executor=NULL,expires=NULL,updated=?
            WHERE id=?""", (now(), work))
        self.notify(room, bot, work, "queued")

    def enqueue_mask(self, room, message, human, bot):
        """One stand-in turn for a person a message mentions. The companion need not be a member."""
        work, stamp = uid(), now()
        inserted = self.db.execute("""INSERT OR IGNORE INTO group_work
            (id,room,bot,source,requested_by,lane,seq,depth,status,created,updated,mask_owner,mask_kind)
            VALUES(?,?,?,?,?,?,?,0,'queued',?,?,?,'reply')""",
            (work, room, bot, message["id"], human, message["threadRootId"] or "",
             int(message["seq"]), stamp, stamp, human)).rowcount
        if not inserted:
            # The companion was already asked here as itself; one answer, not two.
            return None
        self.db.execute("INSERT OR IGNORE INTO work_chain VALUES(?,?)", (work, message["id"]))
        self.notify(room, bot, work, "queued")
        return work

    def revoke_mask(self, room, human):
        """Stop the stand-in turns one person still has queued or running in one group."""
        rows = self.db.execute("""SELECT id,bot FROM group_work
            WHERE room=? AND mask_owner=? AND status IN ('queued','running','stopping')""", (room, human)).fetchall()
        for row in rows:
            self.finish(room, row["bot"], row["id"], "cancelled")

    def archive_room(self, room, *, permanent=False):
        # Same transaction as the room revision, so new claims and late results cannot race the stop.
        if self.milestones:
            states = ("configured","paused","active","needs_attention") if permanent else ("active",)
            placeholders=",".join("?" for _ in states)
            plan = self.db.execute(f"SELECT * FROM milestone_plans WHERE room=? AND state IN ({placeholders})", (room,*states)).fetchone()
            if plan:
                self.milestones.stop(plan, "cancelled" if permanent else "paused", "conversation dissolved" if permanent else "conversation archived")
            if permanent:
                self.db.execute("UPDATE control_tasks SET manual_state='cancelled',resolved=? WHERE room=? AND manual_state='awaiting_member'",(now(),room))
        rows = self.db.execute("SELECT id,bot FROM group_work WHERE room=? AND status IN ('queued','running','stopping')", (room,)).fetchall()
        for row in rows:
            self.finish(room,row["bot"],row["id"],"cancelled")
        if self.plans is not None:
            self.plans.room_closed(room)
        if self.recruitment:
            self.recruitment.retire_room(room)

    def finish(self, room, bot, work, status):
        self.db.execute("UPDATE group_work SET status=?,expires=NULL,updated=? WHERE id=?",
                        (status, now(), work))
        self.notify(room, bot, work, status)

    def settle_stopping(self, work=None):
        """A turn asked to stop settles as cancelled once its lease runs out.

        A runner that obeys the stop ends it sooner with `cancel`; one that has gone away must
        not leave the row blocking this companion's later turns forever.
        """
        query = "SELECT id,room,bot FROM group_work WHERE status='stopping' AND expires IS NOT NULL AND expires<=?"
        args = (self.clock(),)
        if work is not None:
            query += " AND id=?"
            args += (work,)
        for row in self.db.execute(query, args).fetchall():
            self.finish(row["room"], row["bot"], row["id"], "cancelled")
            self._plan_ended(row["id"])

    def next_job(self, bot, target=None, *, project=None, room=None, include_direct=False):
        self.settle_stopping()
        # One active turn per bot and conversation/topic; other rooms can run concurrently.
        # Ordinary chat databases need no project tables. Scoped runners select before LIMIT.
        scope = "" if project is None else """
            AND EXISTS (SELECT 1 FROM control_rooms r WHERE r.room=w.room AND r.project=?)"""
        args = (bot, self.clock(), target, target) + (() if project is None else (project,))
        scope += " AND NOT EXISTS (SELECT 1 FROM room_settings rs WHERE rs.room=w.room AND rs.archived=1) AND NOT EXISTS (SELECT 1 FROM room_dissolutions d WHERE d.room=w.room)"
        scope += " AND NOT EXISTS (SELECT 1 FROM member_access ma WHERE ma.room=w.room AND ma.actor=w.bot AND ma.access='none')"
        if not include_direct:
            scope += " AND NOT EXISTS (SELECT 1 FROM companion_rooms d WHERE d.room=w.room)"
        if room is not None:
            scope += " AND w.room=?"
            args += (room,)
        if self.milestones:
            scope += self.milestones.claim_filter()
            args += (self.clock(),)
        return self.db.execute("""SELECT w.* FROM group_work w
            LEFT JOIN members m ON m.room=w.room AND m.actor=w.bot
            WHERE w.bot=? AND (w.status='queued' OR (w.status='running' AND w.expires<=?))
            AND (m.actor IS NOT NULL OR w.mask_owner IS NOT NULL)
            AND (? IS NULL OR w.id=?)""" + scope + """ AND NOT EXISTS (
               SELECT 1 FROM group_work prior WHERE prior.bot=w.bot AND prior.room=w.room
               AND prior.lane=w.lane AND prior.seq<w.seq AND prior.status IN ('queued','running','stopping')
            ) ORDER BY w.rowid LIMIT 1""", args).fetchone()

    def start(self, row, executor):
        if self.milestones:
            self.milestones.charge(row["id"])
        self.db.execute("""UPDATE group_work SET status='running',epoch=epoch+1,executor=?,
            expires=?,updated=? WHERE id=?""", (executor, self.clock()+LEASE_SECONDS, now(), row["id"]))
        self.notify(row["room"], row["bot"], row["id"], "running")
        return view(self.db.execute("SELECT * FROM group_work WHERE id=?", (row["id"],)).fetchone(),
                    self.store.access(row["room"], row["bot"]))

    def claim(self, bot, body):
        check(self.host_managed is None or not self.host_managed(bot), "TEMPLATE_HOST_REQUIRED", 403)
        executor = string(body.get("executorId"), 256)
        operation = string(body.get("operationId"), 200)
        check(self.store.actor(bot)["kind"] == "bot", "BOT_REQUIRED", 403)
        target = body.get("executionId")
        include_direct = type(body.get("directRoomVersion")) is int and body["directRoomVersion"] == 1
        if target is not None:
            string(target, 100)
        # A lost response may replay the same live claim, never a superseded lease.
        receipt = self.db.execute("SELECT * FROM work_claims WHERE bot=? AND op=?", (bot,operation)).fetchone()
        if receipt is not None:
            check(receipt["executor"] == executor and target == receipt["target"], "OPERATION_CONFLICT", 409)
            old = self.db.execute("SELECT * FROM group_work WHERE id=?", (receipt["work"],)).fetchone()
            # A stand-in was never a member of the group it answers in.
            if old["mask_owner"] is None:
                self.store.role(old["room"], bot)
            check(include_direct or not self.store.direct_room(old["room"]),"DIRECT_ROOM_VERSION_REQUIRED",409)
            check(old["epoch"] == receipt["epoch"] and old["status"] == "running"
                  and old["expires"] > self.clock(), "STALE_EXECUTOR", 409)
            return {"execution": view(old, self.store.access(old["room"], old["bot"]))}
        row = self.next_job(bot,target,include_direct=include_direct)
        if row is None:
            return {"execution": None}
        execution = self.start(row, executor)
        self.db.execute("INSERT INTO work_claims VALUES(?,?,?,?,?,?)",
                        (bot,operation,executor,target,row["id"],row["epoch"]+1))
        return {"execution": execution}

    def availability(self, user, body):
        ids = body.get("botIds")
        check(isinstance(ids, list) and len(ids) <= 128 and all(isinstance(x,str) for x in ids))
        check(len(ids) == len(set(ids)))
        items = []
        for bot in ids:
            self.store.owned_bot(user, bot)
            direct = type(body.get("directRoomVersion")) is int and body["directRoomVersion"] == 1
            items.append({"botId":bot, "pending":self.next_job(bot,include_direct=direct) is not None, "enabled":True})
        return {"items":items}

    def list_room(self, room):
        self.settle_stopping()
        return [view(r, self.store.access(r["room"], r["bot"])) for r in self.db.execute("""SELECT * FROM group_work WHERE room=?
            ORDER BY (status IN ('running','queued','stopping')) DESC, rowid DESC LIMIT 100""", (room,))]

    def stop(self, room, user, actor, work, body, run_epoch):
        """A person ends one run of a companion in this group.

        Only the companion's owner may end its turn here; group roles grant no control over
        another account's companion. A queued turn is cancelled at once. A running one is marked stopping:
        its answer is no longer accepted, the runner is told at its next heartbeat, and the
        turn settles as cancelled when the lease runs out. The caller names the run it saw
        (`runEpoch`, from the execution list): a queued row's next run is its epoch plus one,
        a running row's current run is its epoch, so a stop aimed at a run that has since
        been replaced is refused instead of ending the newer one.
        """
        check(actor == user, "ROLE_REQUIRED", 403)
        self.store.role(room, user)
        check(isinstance(body, dict) and body.get("action") == "stop", "UNSUPPORTED_ACTION")
        row = self.db.execute("SELECT * FROM group_work WHERE id=? AND room=?", (work, room)).fetchone()
        check(row, "EXECUTION_NOT_FOUND", 404)
        bot = self.store.actor(row["bot"])
        check(bot["owner"] == user, "ROLE_REQUIRED", 403)
        self.settle_stopping(work)
        row = self.db.execute("SELECT * FROM group_work WHERE id=?", (work,)).fetchone()
        if row["status"] in ("stopping", "succeeded", "failed", "cancelled"):
            # Already asked for, or already settled: stopping again changes nothing.
            return {"execution": view(row, self.store.access(room, row["bot"]))}
        expected = row["epoch"] + 1 if row["status"] == "queued" else row["epoch"]
        if run_epoch is not None:
            check(run_epoch == expected, "RUN_EPOCH_CONFLICT", 409, {"runEpoch": expected})
        if row["status"] == "queued":
            self.finish(room, row["bot"], work, "cancelled")
            self._plan_ended(work)
        else:
            self.db.execute("UPDATE group_work SET status='stopping',updated=? WHERE id=?", (now(), work))
            self.notify(room, row["bot"], work, "stopping")
        row = self.db.execute("SELECT * FROM group_work WHERE id=?", (work,)).fetchone()
        return {"execution": view(row, self.store.access(room, row["bot"]))}

    def update(self, room, bot, work, body):
        row = self.db.execute("SELECT * FROM group_work WHERE id=? AND room=? AND bot=?",
                              (work,room,bot)).fetchone()
        check(row, "EXECUTION_NOT_FOUND", 404)
        self.settle_stopping(work)
        row = self.db.execute("SELECT * FROM group_work WHERE id=?", (work,)).fetchone()
        action = body.get("action")
        # A turn the person asked to stop accepts no further work. Its current runner learns
        # the stop at the next heartbeat (the lease is not extended), and can end the turn.
        if row["status"] == "stopping" and type(body.get("epoch")) is int and body["epoch"] == row["epoch"] \
                and body.get("executorId") == row["executor"]:
            if action == "heartbeat":
                return {"stopping": True}
            if action in ("cancel", "fail"):
                self.finish(room, bot, work, "cancelled")
                return {}
            check(action != "complete", "EXECUTION_STOPPING", 409)
        check(type(body.get("epoch")) is int and body["epoch"] == row["epoch"]
              and body.get("executorId") == row["executor"] and row["status"] == "running"
              and row["expires"] > self.clock(), "STALE_EXECUTOR", 409)
        if action == "heartbeat":
            self.db.execute("UPDATE group_work SET expires=?,updated=? WHERE id=?",
                            (self.clock()+LEASE_SECONDS, now(), work))
            return {}
        endings = {"complete":"completed", "fail":"failed", "cancel":"cancelled"}
        check(isinstance(action,str) and action in endings, "UNSUPPORTED_ACTION")
        posted_id = None
        if action == "complete" and body.get("content"):
            message = {"content":body["content"], "mentions":body.get("mentions",[])}
            if row["lane"]:
                message["threadRootId"] = row["lane"]
            origin = self.db.execute("SELECT origin FROM work_chain WHERE work=?", (work,)).fetchone()[0]
            # A stand-in's answer is written by the companion and attributed to the person it
            # stands for; the pairing is what the person's mention inbox shows beside the question.
            attribution = self.mask.attribution(row["mask_owner"], bot) if row["mask_owner"] else None
            posted = self.store.post(room, bot, message, depth=row["depth"]+1, origin=origin,
                                     mask_attribution=attribution)
            posted_id = posted["id"]
            if attribution:
                self.mask.answer(room, row["source"], row["mask_owner"], posted["id"])
        self.finish(room, bot, work, endings[action])
        if self.milestones:
            self.milestones.after_turn(row, body)
        if row["plan"] and self.plans is not None:
            self.plans.after_turn(row, action, posted_id)
        return {}
