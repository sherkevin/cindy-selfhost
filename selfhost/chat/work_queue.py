"""Durable, text-only execution delivery. The caller owns the SQLite transaction."""
import hashlib
import json
import time

from store import check, now, string, uid


WORK_TABLE = """CREATE TABLE IF NOT EXISTS group_work (
    id TEXT PRIMARY KEY, room TEXT NOT NULL REFERENCES rooms(id),
    bot TEXT NOT NULL REFERENCES actors(id), source TEXT NOT NULL REFERENCES messages(id),
    requested_by TEXT NOT NULL REFERENCES actors(id), lane TEXT NOT NULL, seq INTEGER NOT NULL,
    depth INTEGER NOT NULL, status TEXT NOT NULL, epoch INTEGER NOT NULL DEFAULT 0,
    executor TEXT, device TEXT, offline_notice INTEGER NOT NULL DEFAULT 0,
    expires REAL, created TEXT NOT NULL, updated TEXT NOT NULL,
    mask_owner TEXT REFERENCES actors(id), mask_kind TEXT,
    plan TEXT NOT NULL DEFAULT '', plan_step INTEGER NOT NULL DEFAULT -1,
    round TEXT NOT NULL DEFAULT '', circle INTEGER NOT NULL DEFAULT 0,
    paused INTEGER NOT NULL DEFAULT 0, interjection_seq INTEGER NOT NULL DEFAULT 0,
    interjection_delivered TEXT NOT NULL DEFAULT '[]', interjection_scan INTEGER NOT NULL DEFAULT 0,
    UNIQUE (bot,source,plan,plan_step,round,circle)
);
"""
WORK_INDEXES = """
CREATE INDEX IF NOT EXISTS work_lane ON group_work(bot,room,lane,status,seq);
CREATE INDEX IF NOT EXISTS work_claim ON group_work(bot,status,expires);
CREATE INDEX IF NOT EXISTS work_stopping ON group_work(status,expires);
"""
DISCUSSION_TABLE = """CREATE TABLE IF NOT EXISTS discussion_rounds (
    id TEXT PRIMARY KEY, room TEXT NOT NULL REFERENCES rooms(id),
    source TEXT NOT NULL REFERENCES messages(id), requester TEXT NOT NULL REFERENCES actors(id),
    lane TEXT NOT NULL, responders TEXT NOT NULL,
    cursor INTEGER NOT NULL DEFAULT 0, circle INTEGER NOT NULL DEFAULT 0,
    posted INTEGER NOT NULL DEFAULT 0, spoke INTEGER NOT NULL DEFAULT 0,
    dropped TEXT NOT NULL DEFAULT '[]',
    sequential INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL,
    created TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS discussion_room ON discussion_rounds(room,state);
"""

SCHEMA = WORK_TABLE + WORK_INDEXES + DISCUSSION_TABLE + """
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
# A desktop with nothing to do probes at most once a minute (chatWorkPolling.ts:85 caps the
# idle fallback at 60 s). Silence for longer than that means the chosen computer stopped
# answering, which is what the `offline` wait reason reports (§9).
ASSISTANT_OFFLINE_SECONDS = 90
MAX_HANDOFFS = 12
MAX_JOBS_PER_ORIGIN = 64
# A round is one person's message and the circles of answers it earns (§4.2). Everyone who
# answers speaks once per circle; a round runs at most three circles and ten companion
# messages, and a circle in which nobody spoke ends it early.
MAX_CIRCLES = 3
MAX_ROUND_POSTS = 10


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
    if "paused" in row.keys():
        result["paused"] = bool(row["paused"])
    if row["plan"]:
        # A plan step: the runner reads the plan and serves that one step.
        result.update({"plan_id": row["plan"], "plan_step": row["plan_step"]})
    if row["device"]:
        # §9: the group Cindy runs on the member's chosen computer; clients name it.
        result["executor"] = {"deviceId": row["device"]}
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
        for name, kind in (("mask_owner", "TEXT REFERENCES actors(id)"), ("mask_kind", "TEXT"),
                           ("device", "TEXT"), ("offline_notice", "INTEGER NOT NULL DEFAULT 0")):
            if name not in columns:
                self.db.execute(f"ALTER TABLE group_work ADD COLUMN {name} {kind}")
        for name, kind in (("plan", "TEXT NOT NULL DEFAULT ''"), ("plan_step", "INTEGER NOT NULL DEFAULT -1")):
            if name not in columns:
                self.db.execute(f"ALTER TABLE group_work ADD COLUMN {name} {kind}")
                columns.add(name)
        for name, kind in (("paused", "INTEGER NOT NULL DEFAULT 0"),
                           ("interjection_seq", "INTEGER NOT NULL DEFAULT 0"),
                           ("interjection_delivered", "TEXT NOT NULL DEFAULT '[]'"),
                           ("interjection_scan", "INTEGER NOT NULL DEFAULT 0")):
            if name not in columns:
                self.db.execute(f"ALTER TABLE group_work ADD COLUMN {name} {kind}")
                columns.add(name)
        # A round remembers the companions whose turn failed, so a broken member is not asked
        # again in the next circle (§4.2 drops it for the round).
        round_columns = {row[1] for row in self.db.execute("PRAGMA table_info(discussion_rounds)")}
        if "dropped" not in round_columns:
            self.db.execute("ALTER TABLE discussion_rounds ADD COLUMN dropped TEXT NOT NULL DEFAULT '[]'")
        # A plan gives one companion several turns on the same request message, so the
        # earlier (bot,source) key cannot express every step; a continuing discussion gives it
        # another turn on the same request in a later round. Rebuild the table once for
        # databases whose rows predate either; children reference it by name and keep their rows.
        if not self._plan_key():
            self._rebuild_work_table()

    def _plan_key(self):
        """Whether the work table already distinguishes a plan's steps and rounds in its key."""
        for index in self.db.execute("PRAGMA index_list(group_work)").fetchall():
            if not index["unique"]:
                continue
            names = [column["name"] for column in
                     self.db.execute(f"PRAGMA index_info('{index['name']}')").fetchall()]
            if names == ["bot", "source", "plan", "plan_step", "round", "circle"]:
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
                    executor TEXT, device TEXT, offline_notice INTEGER NOT NULL DEFAULT 0,
                    expires REAL, created TEXT NOT NULL, updated TEXT NOT NULL,
                    mask_owner TEXT REFERENCES actors(id), mask_kind TEXT,
                    plan TEXT NOT NULL DEFAULT '', plan_step INTEGER NOT NULL DEFAULT -1,
                    round TEXT NOT NULL DEFAULT '', circle INTEGER NOT NULL DEFAULT 0,
                    UNIQUE (bot,source,plan,plan_step,round,circle))""")
                self.db.execute("""INSERT INTO group_work_new
                    (id,room,bot,source,requested_by,lane,seq,depth,status,epoch,executor,device,
                     offline_notice,expires,
                     created,updated,mask_owner,mask_kind,plan,plan_step,round,circle)
                    SELECT id,room,bot,source,requested_by,lane,seq,depth,status,epoch,executor,NULL,0,expires,
                     created,updated,mask_owner,mask_kind,plan,plan_step,'',0 FROM group_work""")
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

    def capability_notice(self, room, bot, work, epoch, code):
        """Post the companion's own authorization prompt once per execution attempt.

        The fixed fallback is what the original web adapter turns into the same
        `cindy.capability-notice` card the Desktop draws; a denied server-side tool call
        has to leave that evidence in the group, and a retry of the same epoch must not
        stack duplicate notices.
        """
        prior = self.db.execute(
            "SELECT message FROM capability_notices WHERE work=? AND epoch=? AND code=?",
            (work, epoch, code)).fetchone()
        if prior is not None:
            return prior["message"]
        name = self.store.actor(bot)["name"]
        text = (
            f"{name} could not run this tool: group authorization has expired "
            "or does not allow this action."
            if code == "GROUP_AUTHORIZATION_REQUIRED"
            else f"{name}'s group authorization could not be verified, so this tool "
                 "did not run. Try again after the connection recovers."
        )
        message = self.store.post(
            room, bot,
            {"operationId": f"capability:{work}:{epoch}:{code}",
             "content": [{"type": "text", "text": text}], "mentions": []},
            quiet=True)
        self.db.execute("INSERT INTO capability_notices VALUES(?,?,?,?)",
                        (work, epoch, code, message["id"]))
        return message["id"]

    def enqueue(self, room, message, depth=0, origin=None, *, targets=None, source_round="", slot=""):
        # The room's reply mode decides whether a message that names nobody wakes anyone;
        # explicit mentions are passed through unchanged.
        targets = self.store.response_targets(room, message) if targets is None else targets
        if source_round:
            # The companion is answering inside a round, and everyone in that round already
            # has a turn coming (§4.2: one message each per circle). Naming one of them hands
            # nothing extra on; only a companion outside the round is woken by the mention.
            round_row = self.db.execute(
                "SELECT responders FROM discussion_rounds WHERE id=? AND state='active'",
                (source_round,)).fetchone()
            if round_row is not None:
                covered = set(json.loads(round_row["responders"]))
                targets = [target for target in targets if target not in covered]
        if depth > MAX_HANDOFFS or not targets:
            return
        origin = origin or message["id"]
        queued = self.db.execute("SELECT COUNT(*) FROM work_chain WHERE origin=?", (origin,)).fetchone()[0]
        for target in targets:
            if queued >= MAX_JOBS_PER_ORIGIN:
                break
            target_row = self.store.actor(target)
            if target == message["authorId"] or target_row["kind"] != "bot":
                continue
            # A retired companion is not queued at all; restoring it reuses the same identity.
            if target_row["disabled"]:
                continue
            # A companion whose group grant was withdrawn is not queued again by a retried mention.
            if self.store.access(room, target)[0] == "none":
                continue
            if self.milestones and not self.milestones.may_enqueue(origin):
                break
            work, stamp = uid(), now()
            # A second ordinary turn from the same message needs its own unique slot; the
            # schema's round column is otherwise empty outside a discussion round.
            self.db.execute("""INSERT INTO group_work
                (id,room,bot,source,requested_by,lane,seq,depth,status,round,created,updated)
                VALUES(?,?,?,?,?,?,?,?,'queued',?,?,?)""",
                (work, room, target, message["id"], message["authorId"],
                 message["threadRootId"] or "", int(message["seq"]), depth, slot, stamp, stamp))
            self.db.execute("INSERT INTO work_chain VALUES(?,?)", (work,origin))
            queued += 1
            self.notify(room, target, work, "queued")

    # ---- discussion rounds (bot-group-chat.md §4) ---------------------------

    def start_discussion(self, room, message, targets):
        """A person's message opens a round; the companions answer it and then talk it over.

        The first circle is answered together when the message named nobody (§4.1: a broadcast
        is each companion's own answer) and in the named order when it named companions. Later
        circles take turns, and each starts one place further along (§4.2).
        """
        targets = [bot for bot in dict.fromkeys(targets)
                   if self._eligible(room, bot, message["authorId"])]
        if not targets:
            return None
        if self.milestones and not self.milestones.may_enqueue(message["id"]):
            return None
        # An @everyone broadcast expands into a mentions list in the pinned desktop, but the
        # person named no one in particular: its first circle still thinks in parallel (§4.1).
        named = bool(message["mentions"]) and not message.get("mentionsAll")
        sequential = int(named or len(targets) == 1)
        stamp = now()
        round_id = uid()
        self.db.execute("""INSERT INTO discussion_rounds
            (id,room,source,requester,lane,responders,cursor,circle,posted,spoke,sequential,
             state,created,updated) VALUES(?,?,?,?,?,?,0,0,0,0,?,'active',?,?)""",
            (round_id, room, message["id"], message["authorId"],
             message["threadRootId"] or "", json.dumps(targets), sequential, stamp, stamp))
        round_row = self.db.execute("SELECT * FROM discussion_rounds WHERE id=?",
                                    (round_id,)).fetchone()
        if sequential:
            self._turn(round_row, targets[0], int(message["seq"]), 0)
        else:
            for bot in targets:
                self._turn(round_row, bot, int(message["seq"]), 0)
        return round_id

    def start_talk(self, room, message, targets):
        """§4.0 dispatch for a person's group message when the server declares the queue.

        One companion answers directly. Several form the turn-taking queue the server advances
        itself: the first five turns go on, the sixth and later wait for 继续. A topic never
        queues its replies. Messages that arrive while a card is in progress do not open a
        second queue: the organizer's unaddressed words in an "all" group supplement the turn
        that is answering, and other qualifying messages wake companions one by one.
        """
        targets = [bot for bot in dict.fromkeys(targets)
                   if self._eligible(room, bot, message["authorId"])]
        if not targets:
            return None
        if self.milestones and not self.milestones.may_enqueue(message["id"]):
            return None
        named = bool(message["mentions"]) or bool(message.get("mentionsAll"))
        thread = bool(message.get("threadRootId"))
        if thread:
            # §4.0: a topic never opens a queue. Several names answer in order; in an "all"
            # group a message that names nobody gets only the first companion's answer.
            self.enqueue(room, message, 0, None, targets=targets if named else targets[:1])
            return None
        # A queue waiting for 继续 gives way to this message; one that is still speaking keeps
        # its place and this message gets ordinary replies instead of a second card.
        card = self.plans.open_card(room)
        if card is not None and card["kind"] == "talk" and card["status"] == "waiting":
            self.plans.close_waiting_talk(room)
            card = None
        if card is not None:
            if card["kind"] == "talk" and card["status"] == "running" and not named \
                    and self.store.actor(message["authorId"])["kind"] == "human" \
                    and self._all_mode(room) \
                    and self.plans.may_manage(card, room, message["authorId"]):
                self.plans.supplement(room, card, message)
                return None
            self.enqueue(room, message, 0, None, targets=targets if named else targets[:1])
            return None
        if len(targets) == 1:
            self.enqueue(room, message, 0, None, targets=targets)
            return None
        return self.plans.open_talk(room, message,
                                    [self.store.actor(bot) for bot in targets])

    def _all_mode(self, room):
        row = self.db.execute("SELECT response_mode FROM room_settings WHERE room=?",
                              (room,)).fetchone()
        return (row["response_mode"] if row else "all") == "all"

    def end_rounds(self, room):
        """A new person's message supersedes whatever the group was saying (§4.2).

        Queued turns of the old round are withdrawn and a running one is told to stop, so the
        new message is answered instead of waiting behind the old discussion.
        """
        rounds = self.db.execute("SELECT id FROM discussion_rounds WHERE room=? AND state='active'",
                                 (room,)).fetchall()
        if not rounds:
            return
        for row in rounds:
            self._end_round(row["id"])
            self._abort_round(room, row["id"])

    def has_active_round(self, room):
        return self.db.execute("SELECT 1 FROM discussion_rounds WHERE room=? AND state='active'",
                               (room,)).fetchone() is not None

    def cancel_source_round(self, room, source):
        """Stop the round one request opened, if it is still going."""
        round_row = self.db.execute("""SELECT id FROM discussion_rounds
            WHERE room=? AND source=? AND state='active'""", (room, source)).fetchone()
        if round_row is None:
            return
        self._end_round(round_row["id"])
        self._abort_round(room, round_row["id"])

    def continue_discussion(self, room, message):
        """「继续讨论」: another round on a finished request, same companions, taking turns.

        The pinned desktop asks for this on any finished discussion. The previous round names
        who answered and in what order; the new round keeps that order and always takes turns
        (§4.2). A request with no earlier round falls back to the room's reply rules.
        """
        prior = self.db.execute("""SELECT * FROM discussion_rounds WHERE room=? AND source=?
            ORDER BY rowid DESC LIMIT 1""", (room, message["id"])).fetchone()
        if prior is not None and prior["state"] == "active":
            # A second click, or a retried request, must not stack a second round on a request
            # that is still being answered.
            return None
        if self.db.execute("""SELECT 1 FROM discussion_rounds
            WHERE room=? AND state='active' AND source<>?""",
            (room, message["id"])).fetchone():
            # One room discusses one question at a time: continuing an older request must not
            # run a second round beside the discussion a newer message already opened.
            return None
        responders = (json.loads(prior["responders"]) if prior is not None
                      else self.store.response_targets(room, message))
        responders = [bot for bot in dict.fromkeys(responders)
                      if self._eligible(room, bot, message["authorId"])]
        check(responders, "MEMBER_UNAVAILABLE", 409)
        if self.milestones and not self.milestones.may_enqueue(message["id"]):
            return None
        stamp = now()
        round_id = uid()
        self.db.execute("""INSERT INTO discussion_rounds
            (id,room,source,requester,lane,responders,cursor,circle,posted,spoke,sequential,
             state,created,updated) VALUES(?,?,?,?,?,?,0,0,0,0,1,'active',?,?)""",
            (round_id, room, message["id"], message["authorId"],
             message["threadRootId"] or "", json.dumps(responders), stamp, stamp))
        round_row = self.db.execute("SELECT * FROM discussion_rounds WHERE id=?",
                                    (round_id,)).fetchone()
        self._turn(round_row, responders[0], self._room_seq(room), 0)
        return round_id

    def has_round(self, room, source):
        """Whether this message ever opened a discussion round."""
        return self.db.execute("SELECT 1 FROM discussion_rounds WHERE room=? AND source=?",
                               (room, source)).fetchone() is not None

    def _round_has_room(self, row):
        """Whether this turn's answer may still be posted into its round.

        The first circle is queued at once, so more than ten companions can be waiting when a
        room has grown that large. A reply that arrives after the quota is used up is dropped,
        exactly as §4.2 says a late reply in the same circle is. A round that has been stopped
        or superseded publishes nothing either: its remaining turns may still settle, but their
        content is discarded.
        """
        if not row["round"]:
            return True
        round_row = self.db.execute("SELECT posted,state FROM discussion_rounds WHERE id=?",
                                    (row["round"],)).fetchone()
        return round_row is None or (round_row["state"] == "active"
                                     and round_row["posted"] < MAX_ROUND_POSTS)

    def _room_seq(self, room):
        return int(self.db.execute("SELECT seq FROM rooms WHERE id=?", (room,)).fetchone()[0])

    def _eligible(self, room, bot, requester):
        """Whether this companion can take its turn in the room right now."""
        if bot == requester or self.store.actor(bot)["kind"] != "bot":
            return False
        if self.store.actor(bot)["disabled"]:
            return False
        if self.store.access(room, bot)[0] == "none":
            return False
        if self.store.dissolution(room) or self.store.is_archived(room):
            return False
        return self.db.execute("SELECT 1 FROM members WHERE room=? AND actor=?",
                               (room, bot)).fetchone() is not None

    def _turn(self, round_row, bot, seq, circle):
        """Queue one scheduled turn; one companion speaks once per circle of a round."""
        work, stamp = uid(), now()
        inserted = self.db.execute("""INSERT OR IGNORE INTO group_work
            (id,room,bot,source,requested_by,lane,seq,depth,status,created,updated,round,circle)
            VALUES(?,?,?,?,?,?,?,0,'queued',?,?,?,?)""",
            (work, round_row["room"], bot, round_row["source"], round_row["requester"],
             round_row["lane"], seq, stamp, stamp, round_row["id"], circle)).rowcount
        if not inserted:
            return None
        self.db.execute("INSERT OR IGNORE INTO work_chain VALUES(?,?)",
                        (work, round_row["source"]))
        self.notify(round_row["room"], bot, work, "queued")
        return work

    @staticmethod
    def _order(responders, circle):
        offset = circle % len(responders)
        return responders[offset:] + responders[:offset]

    def _settle_round(self, row, posted):
        """Advance the round after one of its turns settles.

        Circle one answers together (or in the named order); later circles take turns, each
        companion reading the answers before it, and each circle starts one place further along.
        """
        if not row["round"]:
            return
        round_row = self.db.execute("SELECT * FROM discussion_rounds WHERE id=?",
                                    (row["round"],)).fetchone()
        if round_row is None or round_row["state"] != "active":
            return
        if self.store.dissolution(round_row["room"]) or self.store.is_archived(round_row["room"]):
            self._end_round(round_row["id"])
            return
        responders = json.loads(round_row["responders"])
        dropped = set(json.loads(round_row["dropped"]))
        posted_total = round_row["posted"] + (1 if posted else 0)
        spoke = 1 if round_row["spoke"] or posted else 0
        circle = round_row["circle"]
        cursor = round_row["cursor"] + 1
        while True:
            if posted_total >= MAX_ROUND_POSTS:
                self._save_round(round_row["id"], posted_total, spoke, circle, cursor)
                self._end_round(round_row["id"])
                return
            if cursor < len(responders):
                if circle == 0 and not round_row["sequential"]:
                    # The first circle was queued at once; its other answers are still coming.
                    self._save_round(round_row["id"], posted_total, spoke, circle, cursor)
                    return
                bot = self._order(responders, circle)[cursor]
                if bot in dropped or not self._eligible(round_row["room"], bot, round_row["requester"]):
                    cursor += 1
                    continue
                self._save_round(round_row["id"], posted_total, spoke, circle, cursor)
                self._turn(round_row, bot, self._room_seq(round_row["room"]), circle)
                return
            # This circle is complete. Nobody speaking ends the round; so does the last circle
            # and the message quota.
            if not spoke or len(responders) == 1 or circle + 1 >= MAX_CIRCLES:
                self._save_round(round_row["id"], posted_total, spoke, circle, cursor)
                self._end_round(round_row["id"])
                return
            circle += 1
            cursor = 0
            spoke = 0
            self._save_round(round_row["id"], posted_total, spoke, circle, cursor)

    def _save_round(self, round_id, posted, spoke, circle, cursor):
        self.db.execute("""UPDATE discussion_rounds SET posted=?,spoke=?,circle=?,cursor=?,updated=?
            WHERE id=?""", (posted, spoke, circle, cursor, now(), round_id))

    def _abort_round(self, room, round_id, skip=None):
        """Withdraw every remaining turn of a round that will no longer speak.

        A parallel first circle can have several turns queued when one of them is stopped;
        ending the round must cancel the siblings too, or they would publish after the group
        already said it was done. A running sibling is told to stop, and its late answer is
        refused by `update()`.
        """
        rows = self.db.execute("""SELECT id,bot,status FROM group_work
            WHERE round=? AND status IN ('queued','running','stopping')""",
            (round_id,)).fetchall()
        for row in rows:
            if row["id"] == skip:
                continue
            if row["status"] == "queued":
                self.finish(room, row["bot"], row["id"], "cancelled")
            elif row["status"] == "running":
                self.db.execute("UPDATE group_work SET status='stopping',updated=? WHERE id=?",
                                (now(), row["id"]))
                self.notify(room, row["bot"], row["id"], "stopping")

    def _end_round(self, round_id):
        self.db.execute("UPDATE discussion_rounds SET state='ended',updated=? WHERE id=?",
                        (now(), round_id))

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
            WHERE room=? AND bot=? AND status IN ('queued','running','stopping','needs_input')""", (room, bot)).fetchall()
        for row in rows:
            self.finish(room, bot, row["id"], "cancelled")
            self._plan_ended(row["id"])

    def _plan_ended(self, work, *, owned_stop=False):
        if self.plans is not None:
            self.plans.execution_ended(work, owned_stop=owned_stop)

    def enqueue_plan(self, room, plan, position, bot, source, requester):
        """Queue one plan step as an ordinary execution, tagged with its plan and position."""
        check(not self.store.actor(bot)["disabled"], "BOT_DISABLED", 409)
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
        self.db.execute("""UPDATE group_work SET status='queued',executor=NULL,expires=NULL,updated=?,
            paused=0 WHERE id=?""", (now(), work))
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
        # No circle of a closing room survives it, and cancelling the queued turns must not
        # schedule the next circle a moment before the room disappears.
        self.db.execute("""UPDATE discussion_rounds SET state='ended',updated=?
            WHERE room=? AND state='active'""", (now(), room))
        rows = self.db.execute("SELECT id,bot FROM group_work WHERE room=? AND status IN ('queued','running','stopping')", (room,)).fetchall()
        for row in rows:
            self.finish(room,row["bot"],row["id"],"cancelled")
        if self.plans is not None:
            self.plans.room_closed(room)
        if self.recruitment:
            self.recruitment.retire_room(room)

    def finish(self, room, bot, work, status, *, posted=False, ends_round=False):
        row = self.db.execute("SELECT round FROM group_work WHERE id=?", (work,)).fetchone()
        self.db.execute("UPDATE group_work SET status=?,expires=NULL,updated=? WHERE id=?",
                        (status, now(), work))
        self.notify(room, bot, work, status)
        if row is None or not row["round"]:
            return
        round_row = self.db.execute("SELECT * FROM discussion_rounds WHERE id=?",
                                    (row["round"],)).fetchone()
        if round_row is None or round_row["state"] != "active":
            return
        if ends_round:
            # Someone ended the discussion: the round stops instead of handing the next
            # companion its turn in the stopped one's place (§4.2), and every other queued
            # turn of that round is withdrawn rather than answering a closed question.
            self._end_round(round_row["id"])
            self._abort_round(room, round_row["id"], skip=work)
            return
        if status == "failed":
            # A companion whose turn could not run is left out of the rest of the round.
            dropped = json.loads(round_row["dropped"])
            if bot not in dropped:
                dropped.append(bot)
                self.db.execute("UPDATE discussion_rounds SET dropped=?,updated=? WHERE id=?",
                                (json.dumps(dropped), now(), round_row["id"]))
        # A scheduled turn has settled: the round decides what happens next (§4.2) — the next
        # companion in this circle, the next circle, or the end. An answer that was posted
        # counts against the round's quota; silence and failure do not.
        self._settle_round(row, posted)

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
            self.finish(row["room"], row["bot"], row["id"], "cancelled", ends_round=True)
            self._plan_ended(row["id"], owned_stop=True)

    def next_job(self, bot, target=None, *, project=None, room=None, include_direct=False,
                 requested_by=None, exclude=()):
        self.settle_stopping()
        # One active turn per bot and conversation/topic; other rooms can run concurrently.
        # Ordinary chat databases need no project tables. Scoped runners select before LIMIT.
        scope = "" if project is None else """
            AND EXISTS (SELECT 1 FROM control_rooms r WHERE r.room=w.room AND r.project=?)"""
        args = (bot, self.clock(), target, target) + (() if project is None else (project,))
        scope += " AND NOT EXISTS (SELECT 1 FROM room_settings rs WHERE rs.room=w.room AND rs.archived=1) AND NOT EXISTS (SELECT 1 FROM room_dissolutions d WHERE d.room=w.room)"
        scope += " AND NOT EXISTS (SELECT 1 FROM member_access ma WHERE ma.room=w.room AND ma.actor=w.bot AND ma.access='none')"
        # A retired companion keeps its grant and history but takes no new or queued turn.
        scope += " AND NOT EXISTS (SELECT 1 FROM actors a WHERE a.id=w.bot AND a.disabled=1)"
        if not include_direct:
            scope += " AND NOT EXISTS (SELECT 1 FROM companion_rooms d WHERE d.room=w.room)"
        if room is not None:
            scope += " AND w.room=?"
            args += (room,)
        # A public assistant has no owner to claim on its behalf: only the member whose
        # request opened the turn runs it, on the account that asked.
        if requested_by is not None:
            scope += " AND w.requested_by=?"
            args += (requested_by,)
        if exclude:
            scope += " AND w.id NOT IN (" + ",".join("?" for _ in exclude) + ")"
            args += tuple(exclude)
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

    def start(self, row, executor, device=None):
        if self.milestones:
            self.milestones.charge(row["id"])
        # Reclaim keeps the pause flag: a lease takeover must not publish a held turn.
        self.db.execute("""UPDATE group_work SET status='running',epoch=epoch+1,executor=?,device=?,
            expires=?,updated=? WHERE id=?""",
            (executor, device, self.clock()+LEASE_SECONDS, now(), row["id"]))
        self.notify(row["room"], row["bot"], row["id"], "running")
        return view(self.db.execute("SELECT * FROM group_work WHERE id=?", (row["id"],)).fetchone(),
                    self.store.access(row["room"], row["bot"]))

    def claim(self, bot, body, user=None, device=None):
        check(self.host_managed is None or not self.host_managed(bot), "TEMPLATE_HOST_REQUIRED", 403)
        assistant = self.store.is_assistant_actor(bot)
        executor = string(body.get("executorId"), 256)
        operation = string(body.get("operationId"), 200)
        if assistant and device and body.get("deviceName"):
            # The desktop names the computer it claims from; remember it for the list (§9).
            self.store.note_device(user, device, string(body.get("deviceName"), 160))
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
            check(not assistant or old["requested_by"] == user, "ROLE_REQUIRED", 403)
            if assistant and self.store.group_assistant_device and old["device"] is not None:
                # A replay must come from the computer that actually holds this lease; a turn
                # claimed before device binding stays on its original lease (§9 upgrade rule).
                check(device is not None and old["device"] == device, "DEVICE_NOT_ASSIGNED", 403)
            # A stand-in was never a member of the group it answers in.
            if old["mask_owner"] is None:
                self.store.role(old["room"], bot)
            check(include_direct or not self.store.direct_room(old["room"]),"DIRECT_ROOM_VERSION_REQUIRED",409)
            check(old["epoch"] == receipt["epoch"] and old["status"] == "running"
                  and old["expires"] > self.clock(), "STALE_EXECUTOR", 409)
            return {"execution": view(old, self.store.access(old["room"], old["bot"]))}
        if assistant and self.store.group_assistant_device:
            row = self._next_assistant_job(bot, target, user, device, include_direct)
        else:
            row = self.next_job(bot,target,include_direct=include_direct,
                                requested_by=user if assistant else None)
        if row is None:
            return {"execution": None}
        execution = self.start(row, executor,
                               device if assistant and self.store.group_assistant_device else None)
        self.db.execute("INSERT INTO work_claims VALUES(?,?,?,?,?,?)",
                        (bot,operation,executor,target,row["id"],row["epoch"]+1))
        return {"execution": execution}

    def _next_assistant_job(self, bot, target, user, device, include_direct, *, probe=False):
        """Pick the oldest turn this member can run here, holding the ones with no computer."""
        seen = []
        while True:
            row = self.next_job(bot, target, include_direct=include_direct, requested_by=user,
                                exclude=seen)
            if row is None:
                return None
            seen.append(row["id"])
            bound = self.store.assistant_device_for(row["room"], user)
            if bound is None:
                if probe:
                    return row
                # No computer chosen in this group yet: keep the request and tell this member.
                self.db.execute("UPDATE group_work SET status='needs_input',updated=? WHERE id=?",
                                (now(), row["id"]))
                self.store.assistant_notice(row["room"], bot, user, "unbound")
                self.notify(row["room"], bot, row["id"], "needs_input")
                continue
            if device is None or device != bound:
                # This account's other computer, or a key with no device: leave it for the
                # computer the member chose. If that computer has gone quiet, say so once
                # instead of leaving the turn silently queued (§9 offline).
                if row["offline_notice"] == 0 and self._device_asleep(user, bound):
                    # Advertise a quiet device once so the desktop can claim and emit
                    # the offline notice. A probe itself never changes execution state.
                    if probe:
                        return row
                    self.db.execute("UPDATE group_work SET offline_notice=1 WHERE id=?", (row["id"],))
                    self.store.assistant_notice(row["room"], bot, user, "offline")
                    self.notify(row["room"], bot, row["id"], "queued")
                continue
            return row

    def _device_asleep(self, actor, device):
        """Whether the chosen computer stopped answering work probes (§9)."""
        seen = self.store.device_seen(actor, device)
        return seen is None or self.clock() - seen > ASSISTANT_OFFLINE_SECONDS

    def release_waits(self, room, member):
        """Let the turns held for a computer choice run now that the member chose one."""
        rows = self.db.execute("""SELECT id,bot FROM group_work w
            WHERE w.room=? AND w.requested_by=? AND w.status='needs_input'
              AND w.bot IN (SELECT actor FROM room_assistants WHERE room=?)""",
            (room, member, room)).fetchall()
        for row in rows:
            self.db.execute("UPDATE group_work SET status='queued',updated=? WHERE id=?", (now(), row["id"]))
            self.notify(room, row["bot"], row["id"], "queued")
        return len(rows)

    def availability(self, user, body, device=None):
        ids = body.get("botIds")
        check(isinstance(ids, list) and len(ids) <= 128 and all(isinstance(x,str) for x in ids))
        check(len(ids) == len(set(ids)))
        direct = type(body.get("directRoomVersion")) is int and body["directRoomVersion"] == 1
        if self.store.group_assistant_device and device:
            # Probing is how a desktop says it is awake; the offline wait reason reads this (§9).
            self.store.note_presence(user, device, self.clock())
            if body.get("deviceName"):
                self.store.note_device(user, device, string(body["deviceName"], 160))
        items = []
        for bot in ids:
            if self.store.is_assistant_actor(bot):
                # The group's Cindy belongs to no account: its queue is this member's asks.
                if self.store.group_assistant_device:
                    pending = bool(device and self._next_assistant_job(
                        bot, None, user, device, direct, probe=True) is not None)
                else:
                    pending = self.next_job(bot, include_direct=direct, requested_by=user) is not None
                items.append({"botId":bot, "pending":pending, "enabled":True})
                continue
            self.store.owned_bot(user, bot)
            items.append({"botId":bot, "pending":self.next_job(bot,include_direct=direct) is not None, "enabled":True})
        return {"items":items}

    def list_room(self, room):
        self.settle_stopping()
        return [view(r, self.store.access(r["room"], r["bot"])) for r in self.db.execute("""SELECT * FROM group_work WHERE room=?
            ORDER BY (status IN ('running','queued','stopping')) DESC, rowid DESC LIMIT 100""", (room,))]

    def _interjection_item(self, row, message_row):
        """One message if it belongs to this turn under the current scope."""
        try:
            message = json.loads(message_row["body"])
        except (ValueError, TypeError):
            return None
        if message.get("deleted"):
            return None
        if row["plan"] == "":
            # Only the person who opened this turn may interject, in this lane, by
            # naming this companion. Another task's message never enters this turn.
            if (message.get("authorId") != row["requested_by"]
                    or row["bot"] not in (message.get("mentions") or [])
                    or (message.get("threadRootId") or "") != row["lane"]):
                return None
        text = "\n".join(
            part["text"] for part in message.get("content", [])
            if part.get("type") == "text" and isinstance(part.get("text"), str))
        if not text.strip():
            return None
        return {"id": message_row["id"], "seq": int(message_row["seq"]), "text": text[:4000]}

    def interjections(self, row, limit=5):
        """Authorized operator words for this turn, with bounded scan and persisted delivery.

        Delivered ids stay in interjection_delivered until acknowledged; the scan cursor lets
        an unrelated run of messages be paged past (up to 500 per heartbeat) without ever
        starving a later authorized note. The scan cursor never passes an unprocessed message.
        """
        try:
            delivered_ids = [str(item) for item in json.loads(row["interjection_delivered"] or "[]")][:200]
        except (ValueError, TypeError):
            delivered_ids = []
        items, known = [], set()
        if delivered_ids:
            marks = ",".join("?" for _ in delivered_ids)
            for message_row in self.db.execute(
                f"SELECT id,seq,body FROM messages WHERE room=? AND id IN ({marks}) ORDER BY seq",
                (row["room"], *delivered_ids),
            ).fetchall():
                item = self._interjection_item(row, message_row)
                if item is not None:
                    items.append(item)
                    known.add(item["id"])
        scan = max(int(row["interjection_scan"]), int(row["interjection_seq"]), int(row["seq"]))
        if len(items) < limit:
            if row["plan"]:
                rows = self.db.execute(
                    """SELECT m.id,m.seq,m.body FROM group_plan_notes n
                       JOIN messages m ON m.id=n.message
                       WHERE n.plan=? AND n.position=? AND n.during_turn=1 AND n.handled=0
                       ORDER BY m.seq LIMIT 50""",
                    (row["plan"], row["plan_step"]),
                ).fetchall()
                for message_row in rows:
                    item = self._interjection_item(row, message_row)
                    if item is None or item["id"] in known:
                        continue
                    items.append(item)
                    known.add(item["id"])
                    if len(items) >= limit:
                        break
            else:
                scanned = 0
                while len(items) < limit and scanned < 500:
                    page = self.db.execute(
                        """SELECT id,seq,body FROM messages WHERE room=? AND seq>?
                           ORDER BY seq LIMIT 50""",
                        (row["room"], scan),
                    ).fetchall()
                    if not page:
                        break
                    for message_row in page:
                        scanned += 1
                        scan = int(message_row["seq"])
                        item = self._interjection_item(row, message_row)
                        if item is None or item["id"] in known:
                            continue
                        items.append(item)
                        known.add(item["id"])
                        if len(items) >= limit:
                            break
                    if len(page) < 50:
                        break
        # All delivered but unacknowledged ids remain; acknowledged ids are removed by ack.
        self.db.execute(
            "UPDATE group_work SET interjection_delivered=?,interjection_scan=? WHERE id=?",
            (json.dumps(sorted(known)), scan, row["id"]),
        )
        return items[:limit]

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
        check(isinstance(body, dict) and body.get("action") in ("stop", "pause", "resume"),
              "UNSUPPORTED_ACTION")
        action = body["action"]
        row = self.db.execute("SELECT * FROM group_work WHERE id=? AND room=?", (work, room)).fetchone()
        check(row, "EXECUTION_NOT_FOUND", 404)
        bot = self.store.actor(row["bot"])
        # §9: the public Cindy has no private owner. Only the person whose request started
        # this turn may stop it, never a group manager or another member.
        allowed = bot["owner"] == user or (
            self.store.is_assistant(room, row["bot"]) and row["requested_by"] == user)
        check(allowed, "ROLE_REQUIRED", 403)
        self.settle_stopping(work)
        row = self.db.execute("SELECT * FROM group_work WHERE id=?", (work,)).fetchone()
        if action in ("pause", "resume"):
            check(row["status"] == "running", "INVALID_STATE", 409)
            expected = row["epoch"]
            if run_epoch is not None:
                check(run_epoch == expected, "RUN_EPOCH_CONFLICT", 409, {"runEpoch": expected})
            wanted = 1 if action == "pause" else 0
            if bool(row["paused"]) != bool(wanted):
                self.db.execute("UPDATE group_work SET paused=?,updated=? WHERE id=?",
                                (wanted, now(), work))
                self.notify(room, row["bot"], work, "running")
            row = self.db.execute("SELECT * FROM group_work WHERE id=?", (work,)).fetchone()
            return {"execution": view(row, self.store.access(room, row["bot"]))}
        if row["status"] in ("stopping", "succeeded", "failed", "cancelled"):
            # Already asked for, or already settled: stopping again changes nothing.
            return {"execution": view(row, self.store.access(room, row["bot"]))}
        expected = row["epoch"] + 1 if row["status"] == "queued" else row["epoch"]
        if run_epoch is not None:
            check(run_epoch == expected, "RUN_EPOCH_CONFLICT", 409, {"runEpoch": expected})
        if row["status"] in ("queued", "needs_input"):
            # A turn that never started has no lease to settle: cancel it at once. Binding a
            # computer later must not revive it (`release_waits` only touches needs_input).
            self.finish(room, row["bot"], work, "cancelled", ends_round=True)
            self._plan_ended(work, owned_stop=True)
        else:
            self.db.execute("UPDATE group_work SET status='stopping',updated=? WHERE id=?", (now(), work))
            self.notify(room, row["bot"], work, "stopping")
        row = self.db.execute("SELECT * FROM group_work WHERE id=?", (work,)).fetchone()
        return {"execution": view(row, self.store.access(room, row["bot"]))}

    def live_turn(self, room, bot, user, device):
        """The running turn this member's computer holds, if any (§9 card writes)."""
        row = self.db.execute("""SELECT * FROM group_work
            WHERE room=? AND bot=? AND requested_by=? AND status='running' AND expires>?
            ORDER BY rowid DESC LIMIT 1""", (room, bot, user, self.clock())).fetchone()
        if row is None:
            return None
        if self.store.group_assistant_device and row["device"] is not None:
            check(device is not None and row["device"] == device, "DEVICE_NOT_ASSIGNED", 403)
        return row

    def authorize_assistant_execution(self, room, bot, work, user, device):
        """Guard every write to a public assistant's execution before any receipt replay."""
        row = self.db.execute("SELECT * FROM group_work WHERE id=? AND room=? AND bot=?",
                              (work, room, bot)).fetchone()
        check(row, "EXECUTION_NOT_FOUND", 404)
        check(row["requested_by"] == user, "ROLE_REQUIRED", 403)
        if self.store.group_assistant_device and row["device"] is not None:
            # The lease belongs to the member's chosen computer; same-account devices differ.
            # A lease claimed before device binding keeps running under the upgrade rule.
            check(device is not None and row["device"] == device, "DEVICE_NOT_ASSIGNED", 403)

    def update(self, room, bot, work, body, user=None):
        row = self.db.execute("SELECT * FROM group_work WHERE id=? AND room=? AND bot=?",
                              (work,room,bot)).fetchone()
        check(row, "EXECUTION_NOT_FOUND", 404)
        # Only the account that asked may drive a public assistant's execution; an executor
        # id and lease still have to match below.
        if user is not None and self.store.is_assistant(room, bot):
            check(row["requested_by"] == user, "ROLE_REQUIRED", 403)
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
                self.finish(room, bot, work, "cancelled", ends_round=(action == "cancel"))
                self._plan_ended(work, owned_stop=True)
                return {}
            check(action != "complete", "EXECUTION_STOPPING", 409)
        check(type(body.get("epoch")) is int and body["epoch"] == row["epoch"]
              and body.get("executorId") == row["executor"] and row["status"] == "running"
              and row["expires"] > self.clock(), "STALE_EXECUTOR", 409)
        if action == "heartbeat":
            self.db.execute("UPDATE group_work SET expires=?,updated=? WHERE id=?",
                            (self.clock()+LEASE_SECONDS, now(), work))
            capabilities = body.get("capabilities", [])
            check(isinstance(capabilities, list)
                  and all(c in ("pause", "interject") for c in capabilities),
                  "INVALID_CAPABILITY", 400)
            acknowledged = body.get("acknowledged", [])
            check(isinstance(acknowledged, list) and len(acknowledged) <= 50
                  and all(isinstance(item, str) and 0 < len(item) <= 100 for item in acknowledged)
                  and (not acknowledged or "interject" in capabilities),
                  "INVALID_INTERJECTION_ACK", 400)
            result = {"paused": bool(row["paused"])}
            if "interject" in capabilities and row["status"] == "running":
                if acknowledged:
                    # Only ids actually delivered for this turn may be acknowledged. An
                    # arbitrary room message, another lane/task or an undelivered id is
                    # refused without moving any cursor.
                    try:
                        delivered_ids = set(json.loads(row["interjection_delivered"] or "[]"))
                    except (ValueError, TypeError):
                        delivered_ids = set()
                    check(set(acknowledged) <= delivered_ids, "INVALID_INTERJECTION_ACK", 400)
                    marks = ",".join("?" for _ in acknowledged)
                    seen = self.db.execute(
                        f"SELECT id,seq FROM messages WHERE room=? AND id IN ({marks})",
                        (room, *acknowledged),
                    ).fetchall()
                    acked = {item["id"]: int(item["seq"]) for item in seen}
                    remaining = delivered_ids - set(acknowledged)
                    remaining_seqs = []
                    if remaining:
                        marks = ",".join("?" for _ in remaining)
                        remaining_seqs = [int(item["seq"]) for item in self.db.execute(
                            f"SELECT seq FROM messages WHERE room=? AND id IN ({marks})",
                            (room, *remaining),
                        ).fetchall()]
                    if remaining_seqs:
                        # Do not move past an unacknowledged delivered item.
                        marker = max(int(row["interjection_seq"]), min(remaining_seqs) - 1)
                    else:
                        marker = max([int(row["interjection_seq"]), *acked.values()])
                    self.db.execute(
                        "UPDATE group_work SET interjection_seq=?,interjection_delivered=?,"
                        "interjection_scan=MAX(interjection_scan,?) WHERE id=?",
                        (marker, json.dumps(sorted(remaining)), marker, work))
                    if row["plan"]:
                        for message_id in acknowledged:
                            self.db.execute(
                                "UPDATE group_plan_notes SET handled=1 WHERE plan=? AND "
                                "position=? AND message=?",
                                (row["plan"], row["plan_step"], message_id))
                    row = self.db.execute(
                        "SELECT * FROM group_work WHERE id=?", (work,)).fetchone()
                delivered = self.interjections(row)
                if delivered:
                    result["interjections"] = delivered
            return result
        endings = {"complete":"completed", "fail":"failed", "cancel":"cancelled"}
        check(isinstance(action,str) and action in endings, "UNSUPPORTED_ACTION")
        if action == "complete":
            # A pause that raced the final heartbeat still wins: the held answer may not
            # be published until an explicit resume.
            check(not row["paused"], "EXECUTION_PAUSED", 409)
        posted_id = None
        if action == "complete" and body.get("content") and self._round_has_room(row):
            message = {"content":body["content"], "mentions":body.get("mentions",[])}
            if row["lane"]:
                message["threadRootId"] = row["lane"]
            origin = self.db.execute("SELECT origin FROM work_chain WHERE work=?", (work,)).fetchone()[0]
            # A stand-in's answer is written by the companion and attributed to the person it
            # stands for; the pairing is what the person's mention inbox shows beside the question.
            attribution = self.mask.attribution(row["mask_owner"], bot) if row["mask_owner"] else None
            posted = self.store.post(room, bot, message, depth=row["depth"]+1, origin=origin,
                                     mask_attribution=attribution, source_round=row["round"],
                                     acting_for=(row["requested_by"]
                                                 if self.store.is_assistant(room, bot) else None))
            posted_id = posted["id"]
            if attribution:
                self.mask.answer(room, row["source"], row["mask_owner"], posted["id"])
        self.finish(room, bot, work, endings[action], posted=posted_id is not None,
                    ends_round=(action == "cancel"))
        if self.milestones:
            self.milestones.after_turn(row, body)
        if row["plan"] and self.plans is not None:
            self.plans.after_turn(row, action, posted_id)
        return {}
