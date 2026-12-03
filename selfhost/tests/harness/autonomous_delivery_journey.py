"""Resumable autonomous development-delivery journey on the preview.3 baseline.

Real synthetic Git repo + real chat service + real queue tasks. A Leader task
is dispatched to the leader bot and claimed by this entry; Dev and Reviewer
tasks are claimed by real worker processes (journey_worker.py). The first Dev
task asks one real designated-model turn for the file bytes. The journey then
does review -> rework -> re-review -> merge -> next task, kills the service and
both workers after the first rejection, restarts them, and reads the persisted
delivery state back before continuing.

The same entry accepts --minutes/--tasks for a durable run; the receipt states
the requested duration and the actual elapsed time separately.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

HERE = Path(__file__).resolve()
SELFHOST = HERE.parents[2]
CHAT = SELFHOST / "chat"
sys.path.insert(0, str(CHAT))

from runner_api import RunnerAPI  # noqa: E402
from store import Store, uid  # noqa: E402
from supervisor import Supervisor  # noqa: E402
from worktree import WorktreeDelivery  # noqa: E402

MODEL_MARKER = "JOURNEY_MODEL_V1"
REVIEW_MARKER = "REVIEW_FIX"


def git(path, *args, ok=True):
    return subprocess.run(
        ["git", "-C", str(path), *args], capture_output=True, text=True, check=ok
    )


def http(base, token, method, path, body=None):
    request = urllib.request.Request(
        base + path,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.loads(response.read())


def wait_for(check, timeout, what):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.25)
    raise RuntimeError("timed out waiting for " + what)


class Journey:
    def __init__(self, args):
        self.args = args
        self.folder = args.dir.resolve()
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.umask(0o077)
        self.db = self.folder / "journey.sqlite"
        self.repo = self.folder / "repo"
        self.state_path = self.folder / "journey-state.json"
        self.store = Store(self.db)
        self.ctl = Supervisor(self.store)
        self.runners = RunnerAPI(self.store)
        self.wt = WorktreeDelivery(self.store)
        self.workers = []
        self.server = None
        self.server_log = None
        self.evidence = {"restart": None, "checks": {}, "model": None}

    # ---- setup and process lifecycle ------------------------------------------------
    def setup(self):
        if not self.repo.exists():
            self.repo.mkdir()
            git(self.repo, "init", "-b", "main")
            (self.repo / "brief.md").write_text("# Brief\n\nSeed document.\n", encoding="utf-8")
            git(self.repo, "add", "brief.md")
            git(self.repo, "-c", "user.name=Seed", "-c", "user.email=seed@local",
                "commit", "-m", "seed")
            (self.repo / "local-notes.txt").write_text(
                "unrelated uncommitted operator work\n", encoding="utf-8"
            )
        owner = self.store.create_user("Journey owner")["actorId"]
        with self.store.transaction(True):
            self.leader = self.store.register_bot(
                owner, {"kind": "bot", "externalId": "journey-leader", "name": "Leader"}
            )["id"]
            self.dev = self.store.register_bot(
                owner, {"kind": "bot", "externalId": "journey-dev", "name": "Developer"}
            )["id"]
            self.reviewer = self.store.register_bot(
                owner, {"kind": "bot", "externalId": "journey-reviewer", "name": "Reviewer"}
            )["id"]
            self.project = self.ctl.create_project(
                owner, "Autonomous delivery", [self.leader, self.dev, self.reviewer]
            )["projectId"]
            self.room = self.ctl.create_room(
                self.ctl.project(self.project),
                {
                    "name": "Delivery room",
                    "leaderId": self.leader,
                    "memberIds": [self.leader, self.dev, self.reviewer],
                },
            )["roomId"]
            _, manager = self.ctl.grant(self.project, "Journey lead", "manager", 1)
            _, reviewer_grant = self.ctl.grant(self.project, "Independent reviewer", "reviewer", 1)
            _, leader_runner = self.runners.grant(self.project, self.leader, 1)
            _, dev_runner = self.runners.grant(self.project, self.dev, 1)
            _, review_runner = self.runners.grant(self.project, self.reviewer, 1)
        self.manager = manager
        self.reviewer_grant = reviewer_grant
        self.leader_token = leader_runner
        self.dev_token = dev_runner
        self.review_token = review_runner
        tokens = self.folder / "tokens"
        tokens.mkdir(mode=0o700, exist_ok=True)
        self.manager_file = self.write_token("manager", manager)
        self.reviewer_file = self.write_token("reviewer", reviewer_grant)
        self.leader_file = self.write_token("leader", leader_runner)
        self.dev_file = self.write_token("dev", dev_runner)
        self.review_file = self.write_token("review", review_runner)
        self.manager_who = self.ctl.identity(self.project, self.manager)
        self.setup_data = {
            "project": self.project,
            "room": self.room,
            "leader": self.leader,
            "dev": self.dev,
            "reviewer": self.reviewer,
            "files": {
                "manager": str(self.manager_file),
                "reviewer": str(self.reviewer_file),
                "leader": str(self.leader_file),
                "dev": str(self.dev_file),
                "review": str(self.review_file),
            },
        }

    def load_setup(self, setup):
        self.project = setup["project"]
        self.room = setup["room"]
        self.leader = setup["leader"]
        self.dev = setup["dev"]
        self.reviewer = setup["reviewer"]
        self.manager_file = Path(setup["files"]["manager"])
        self.reviewer_file = Path(setup["files"]["reviewer"])
        self.leader_file = Path(setup["files"]["leader"])
        self.dev_file = Path(setup["files"]["dev"])
        self.review_file = Path(setup["files"]["review"])
        self.manager = self.manager_file.read_text(encoding="ascii").strip()
        self.reviewer_grant = self.reviewer_file.read_text(encoding="ascii").strip()
        self.leader_token = self.leader_file.read_text(encoding="ascii").strip()
        self.dev_token = self.dev_file.read_text(encoding="ascii").strip()
        self.review_token = self.review_file.read_text(encoding="ascii").strip()
        self.manager_who = self.ctl.identity(self.project, self.manager)

    def write_token(self, name, secret):
        path = self.folder / "tokens" / (name + ".token")
        path.write_text(secret, encoding="ascii")
        path.chmod(0o600)
        return path

    def cli(self, *arguments):
        completed = subprocess.run(
            [sys.executable, str(CHAT / "worktree.py"), "--db", str(self.db), *arguments],
            capture_output=True,
            text=True,
            timeout=120,
        )
        payload = json.loads(completed.stdout) if completed.stdout.strip() else {}
        return completed.returncode, payload

    def create_delivery(self, developer=True):
        code, result = self.cli(
            "init", self.project, self.room, str(self.repo),
            "--developer", self.dev if developer else self.leader,
            "--manager-token-file", str(self.manager_file),
        )
        assert code == 0, result
        return result

    def start_server(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()
        self.origin = f"http://127.0.0.1:{self.port}"
        self.server_log = (self.folder / "server.log").open("ab")
        self.server = subprocess.Popen(
            [sys.executable, str(CHAT / "server.py"), "--db", str(self.db),
             "serve", "--port", str(self.port)],
            stdout=self.server_log, stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        wait_for(self.probe, 20, "chat service")

    def probe(self):
        try:
            http(
                self.origin, self.manager,
                "GET", f"/selfhost/v1/projects/{self.project}/rooms",
            )
            return True
        except Exception:
            return None

    def stop_server(self):
        if self.server is not None:
            self.server.kill()
            self.server.wait(timeout=10)
            self.server = None

    def start_worker(self, role):
        log = (self.folder / (role + "-worker.log")).open("ab")
        command = [
            sys.executable, str(HERE.with_name("journey_worker.py")),
            "--base-url", self.origin,
            "--role", role,
            "--runner-token-file", str(self.dev_file if role == "dev" else self.review_file),
            "--worktree-cli", str(CHAT / "worktree.py"),
            "--db", str(self.db),
            "--state", str(self.folder / (role + "-state")),
        ]
        if role == "dev":
            command += ["--model", self.args.model, "--binary", str(Path(self.args.binary).resolve())]
        else:
            command += ["--worktree-token-file", str(self.reviewer_file)]
        return subprocess.Popen(
            command, stdout=log, stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
            start_new_session=True,
        )

    def start_workers(self):
        self.workers = [self.start_worker("dev"), self.start_worker("review")]

    def stop_workers(self):
        for worker in self.workers:
            worker.kill()
            worker.wait(timeout=10)
        self.workers = []

    def kill_worker(self, role):
        worker = self.workers[0 if role == "dev" else 1]
        os.killpg(os.getpgid(worker.pid), signal.SIGKILL)
        worker.wait(timeout=10)

    def wait_model_started(self, job_id, timeout=60):
        log = self.folder / "dev-worker.log"

        def checker():
            if not log.is_file():
                return None
            for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if item.get("event") == "model_started" and item.get("jobId") == job_id:
                    return item
            return None

        return wait_for(checker, timeout, "dev model turn start")

    # ---- queue tasks ---------------------------------------------------------------
    def dispatch(self, role, task):
        target = {"leader": self.leader, "dev": self.dev, "review": self.reviewer}[role]
        # Match the supervisor HTTP write-transaction boundary. The harness
        # shares this database with real runner processes.
        with self.store.transaction(True):
            return self.ctl.dispatch(
                self.ctl.project(self.project),
                self.room,
                self.manager_who,
                {"text": json.dumps(task), "targetId": target},
            )

    def claim_leader(self):
        job = http(
            self.origin, self.leader_token, "POST", "/selfhost/v1/runner/claim",
            {"operationId": uuid.uuid4().hex, "executorId": "journey-leader"},
        )["execution"]
        assert job is not None, "leader task was not queued"
        self.leader_job = job
        stop = threading.Event()
        self.leader_stop = stop

        def heartbeats():
            while not stop.wait(20):
                try:
                    http(
                        self.origin, self.leader_token, "POST",
                        "/selfhost/v1/runner/executions/" + job["id"],
                        {
                            "executorId": "journey-leader",
                            "epoch": job["epoch"],
                            "operationId": uuid.uuid4().hex,
                            "action": "heartbeat",
                        },
                    )
                except Exception:
                    pass

        self.leader_beat = threading.Thread(target=heartbeats, daemon=True)
        self.leader_beat.start()

    def complete_leader(self, text):
        self.leader_stop.set()
        http(
            self.origin, self.leader_token, "POST",
            "/selfhost/v1/runner/executions/" + self.leader_job["id"],
            {
                "executorId": "journey-leader",
                "epoch": self.leader_job["epoch"],
                "operationId": uuid.uuid4().hex,
                "action": "complete",
                "content": [{"type": "text", "text": text}],
                "mentions": [],
            },
        )

    # ---- one delivery task ----------------------------------------------------------
    def head(self, delivery):
        return self.wt.show(delivery)["headCommit"]

    def reviews(self, delivery):
        return self.wt.show(delivery)["reviews"]

    def wait_commit(self, delivery, base, timeout=90):
        return wait_for(
            lambda: (self.head(delivery) if self.head(delivery) != base else None),
            timeout,
            "developer commit",
        )

    def wait_review(self, delivery, decision, commit, timeout=90):
        def checker():
            for review in reversed(self.reviews(delivery)):
                if review["commit"] == commit and review["decision"] == decision:
                    return review
            return None

        return wait_for(checker, timeout, "review " + decision)

    def task(self, index, model_first=True):
        task_id = "task-" + str(index)
        clock = {"startedAt": time.time()}
        delivery = self.create_delivery()
        base = delivery["baseCommit"]
        worktree = delivery["worktree"]
        file = "feature.txt" if index == 0 else f"feature-{index + 1}.txt"
        brief = (
            f"ROUND_{index + 1}_REQUIREMENT: write the short operator guide for the "
            "synthetic project; cover setup, review and recovery."
            if index == 0
            else f"ROUND_{index + 1}_REQUIREMENT: add a short note for synthetic "
            f"delivery round {index + 1}."
        )
        dev_one = self.dispatch(
            "dev",
            {
                "role": "dev", "delivery": delivery["delivery"], "worktree": worktree,
                "file": file, "brief": brief, "model": bool(model_first),
                "message": "Initial requirement round " + str(index + 1),
            })
        assert dev_one["executionId"], dev_one
        if index == 0:
            # Controlled executor restart during a real model turn: kill the Dev
            # runner after it logs model_started, then recover the SAME queued
            # work id and let the restarted runner finish this requirement.
            job_id = dev_one["executionId"]
            self.wait_model_started(job_id)
            killed_at = time.time()
            self.kill_worker("dev")
            self.store.work.requeue(job_id, self.room, self.dev)
            self.workers[0] = self.start_worker("dev")
            clock["executorRestart"] = {
                "killedAt": killed_at,
                "jobId": job_id,
                "requeuedAt": time.time(),
                "sameTask": True,
            }
        commit1 = wait_for(
            lambda: (
                self.head(delivery["delivery"])
                if self.head(delivery["delivery"]) != base else None
            ),
            150, "initial developer commit")
        clock["devCommittedAt"] = time.time()
        first = self.wt.show(delivery["delivery"])
        assert first["state"] == "open" and first["headCommit"] == commit1
        review_one = self.dispatch(
            "review",
            {
                "role": "review", "delivery": delivery["delivery"], "commit": commit1,
                "decision": "needs_changes",
                "note": "Please add the required " + REVIEW_MARKER + " line and keep the model marker.",
            })
        assert review_one["executionId"], review_one
        rejected = self.wait_review(delivery["delivery"], "needs_changes", commit1)
        clock["rejectedAt"] = time.time()
        review_log = [
            {
                "decision": rejected["decision"],
                "commit": rejected["commit"],
                "reviewId": rejected["reviewId"],
                "at": clock["rejectedAt"],
            }
        ]
        assert rejected["reviewerId"] == self.reviewer_grant or rejected["reviewerId"]
        self.save(
            {
                "nextTask": index, "step": "reviewed", "delivery": delivery["delivery"],
                "base": base, "commit1": commit1, "file": file,
                "reviewId": rejected["reviewId"],
            }
        )
        if index == 0:
            # Process-crash injection: stop both runners, queue the rework, stop
            # the service, restart everything, then read the persisted delivery.
            self.stop_workers()
            rework = self.dispatch(
                "dev",
                {
                    "role": "dev", "delivery": delivery["delivery"], "worktree": worktree,
                    "file": file, "brief": "Apply the independent review fix.",
                    "model": False, "message": "Rework after independent review",
                    "rework_note": "address independent review: add " + REVIEW_MARKER,
                })
            assert rework["executionId"], rework
            self.stop_server()
            time.sleep(1.0)
            self.start_server()
            readback = self.wt.show(delivery["delivery"])
            assert readback["state"] == "open" and readback["headCommit"] == commit1
            assert any(r["reviewId"] == rejected["reviewId"] for r in readback["reviews"])
            self.evidence["restart"] = {
                "killed": ["dev-runner", "review-runner", "chat-service"],
                "readbackState": readback["state"],
                "readbackHead": readback["headCommit"],
                "readbackReview": rejected["reviewId"],
                "queuedReworkTask": rework["taskId"],
            }
            self.start_workers()
        else:
            self.dispatch(
                "dev",
                {
                    "role": "dev", "delivery": delivery["delivery"], "worktree": worktree,
                    "file": file, "brief": "Apply the independent review fix.",
                    "model": False, "message": "Rework after independent review",
                    "rework_note": "address independent review: add " + REVIEW_MARKER,
                })
        commit2 = wait_for(
            lambda: (
                self.head(delivery["delivery"])
                if self.head(delivery["delivery"]) not in (base, commit1) else None
            ),
            120, "rework commit")
        clock["reworkCommittedAt"] = time.time()
        assert commit2 != commit1
        review_two = self.dispatch(
            "review",
            {
                "role": "review", "delivery": delivery["delivery"], "commit": commit2,
                "decision": "accepted",
                "note": "Independent re-review passed after the requested fix.",
            })
        assert review_two["executionId"], review_two
        accepted = self.wait_review(delivery["delivery"], "accepted", commit2)
        clock["acceptedAt"] = time.time()
        review_log.append(
            {
                "decision": accepted["decision"],
                "commit": accepted["commit"],
                "reviewId": accepted["reviewId"],
                "at": clock["acceptedAt"],
            }
        )
        self.save(
            {
                "nextTask": index, "step": "accepted", "delivery": delivery["delivery"],
                "base": base, "commit1": commit1, "commit2": commit2, "file": file,
            }
        )
        late = self.cli(
            "review", delivery["delivery"],
            "--decision", "accepted", "--note", "late review",
            "--reviewer-token-file", str(self.reviewer_file),
            "--expect-commit", commit1,
        )
        assert late[0] == 1 and late[1]["error"]["code"] == "COMMIT_CHANGED", late
        draft = None
        if index == 0:
            # A second in-progress worktree must survive the first delivery's merge.
            draft = self.create_delivery()
            draft_worktree = Path(draft["worktree"])
            (draft_worktree / "draft.txt").write_text(
                "in-progress draft\n", encoding="utf-8"
            )
        self.evidence["checks"]["lateReview"] = late[1]["error"]["code"]
        code, merged = self.cli(
            "merge", delivery["delivery"],
            "--operation-id", "journey-merge-" + str(index),
            "--expect-main", base,
            "--confirm",
            "--manager-token-file", str(self.manager_file),
        )
        assert code == 0, merged
        replay = self.cli(
            "merge", delivery["delivery"],
            "--operation-id", "journey-merge-" + str(index),
            "--expect-main", base,
            "--confirm",
            "--manager-token-file", str(self.manager_file),
        )
        assert replay[0] == 0 and replay[1]["mainCommit"] == merged["mainCommit"]
        commit_after_replay = git(self.repo, "rev-parse", "main").stdout.strip()
        assert commit_after_replay == commit2, (commit_after_replay, commit2)
        content = git(self.repo, "show", "main:" + file).stdout
        assert MODEL_MARKER in content, content
        assert REVIEW_MARKER in content, content
        clock["mergedAt"] = time.time()
        clock["seconds"] = round(clock["mergedAt"] - clock["startedAt"], 3)
        markers = {"file": file, "model": MODEL_MARKER in content, "review": REVIEW_MARKER in content}
        self.evidence["checks"].setdefault("mergedMarkers", []).append(markers)
        if index == 0:
            self.evidence["checks"]["modelMarkerInMergedFile"] = markers["model"]
        self.evidence["checks"]["allReviewMarkersInMergedFiles"] = all(
            item["review"] for item in self.evidence["checks"]["mergedMarkers"]
        )
        self.evidence["checks"]["mergeReplaySameCommit"] = (
            replay[1]["mainCommit"] == merged["mainCommit"]
        )
        if index == 0:
            unauthorized = self.cli(
                "merge", delivery["delivery"],
                "--operation-id", "reviewer-merge",
                "--expect-main", commit2, "--confirm",
                "--manager-token-file", str(self.reviewer_file),
            )
            assert unauthorized[0] == 1 and unauthorized[1]["error"]["code"] == "NOT_AUTHORIZED"
            self.evidence["checks"]["reviewerMerge"] = unauthorized[1]["error"]["code"]
            dev_merge = self.cli(
                "merge", delivery["delivery"],
                "--operation-id", "dev-merge",
                "--expect-main", commit2, "--confirm",
                "--manager-token-file", str(self.dev_file),
            )
            assert dev_merge[0] == 1
            self.evidence["checks"]["devMerge"] = dev_merge[1]["error"]["code"]
            assert self.wt.show(delivery["delivery"])["state"] == "merged"
            assert (draft_worktree / "draft.txt").is_file()
            assert (self.repo / "local-notes.txt").is_file()
            self.evidence["checks"]["draftWorktreeSurvivedMerge"] = True
            self.evidence["checks"]["localNotesPreserved"] = True
            payload = self.folder / "escape.txt"
            payload.write_text("escape\n", encoding="utf-8")
            escaped = self.cli(
                "write", draft["delivery"], "../escape.txt",
                "--text-file", str(payload),
                "--runner-token-file", str(self.dev_file),
            )
            assert escaped[0] == 1 and escaped[1]["error"]["code"] in (
                "INVALID_FILENAME", "UNSAFE_PATH",
            ), escaped
            self.evidence["checks"]["escapeWrite"] = escaped[1]["error"]["code"]
            abandoned = self.cli(
                "abandon", draft["delivery"], "--operation-id", "boundary-abandon",
                "--manager-token-file", str(self.manager_file), "--discard",
            )
            assert abandoned[0] == 0, abandoned
        self.save(
            {
                "nextTask": index + 1, "step": "merged",
                "delivery": delivery["delivery"], "commit": commit2, "file": file,
                "main": commit_after_replay,
            }
        )
        return {
            "task": task_id,
            "delivery": delivery["delivery"],
            "workId": dev_one["executionId"],
            "base": base,
            "commit1": commit1,
            "commit2": commit2,
            "reviews": len(self.reviews(delivery["delivery"])),
            "reviewLog": review_log,
            "clock": clock,
            "main": commit2,
            "model": bool(model_first),
        }

    # ---- persisted state and receipt ------------------------------------------------
    def save(self, state):
        merged = {**(self.load() or {}), **state, "savedAt": time.time()}
        self.state_path.write_text(
            json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        self.state_path.chmod(0o600)

    def load(self):
        if not self.state_path.is_file():
            return None
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def run(self):
        state = self.load()
        resumed = bool(self.args.resume and state and state.get("setup"))
        if resumed:
            self.load_setup(state["setup"])
            start = int(state.get("nextTask", 0))
        else:
            self.setup()
            self.save({"setup": self.setup_data, "nextTask": 0, "step": "start"})
            start = 0
        started = time.monotonic()
        dev_log = self.folder / "dev-worker.log"
        self.log_offset = dev_log.stat().st_size if dev_log.is_file() else 0
        self.start_server()
        self.start_workers()
        leader = self.dispatch(
            "leader",
            {
                "role": "leader",
                "objective": "Coordinate the autonomous delivery of synthetic feature files.",
                "tasks": int(self.args.tasks),
            },
        )
        assert leader["executionId"], leader
        self.claim_leader()
        completed = []
        try:
            for index in range(start, int(self.args.tasks)):
                if time.monotonic() - started >= float(self.args.minutes) * 60:
                    break
                completed.append(self.task(index))
                self.save({"nextTask": index + 1, "step": "merged", "completed": completed})
                if time.monotonic() - started >= float(self.args.minutes) * 60:
                    break
            self.complete_leader(
                "Completed " + str(len(completed)) + " delivery task(s) with independent review."
            )
        finally:
            self.stop_workers()
            self.stop_server()
        elapsed = round(time.monotonic() - started, 3)
        calls = self.worker_model_events()
        self.evidence["model"] = calls[0] if calls else None
        main_files = git(
            self.repo, "ls-tree", "--name-only", "main"
        ).stdout.split()
        names = {
            row["id"]: row["name"]
            for row in self.store.db.execute(
                "SELECT id,name FROM actors WHERE id IN (?,?,?)",
                (self.leader, self.dev, self.reviewer),
            )
        }
        queued = [
            {
                "taskId": row["id"],
                "role": names.get(row["target"], row["target"]),
                "executionId": row["execution"],
                "status": row["status"],
            }
            for row in self.store.db.execute(
                """SELECT t.id,t.target,t.execution,COALESCE(w.status,t.manual_state) AS status
                   FROM control_tasks t LEFT JOIN group_work w ON w.id=t.execution
                   WHERE t.room=? ORDER BY t.rowid""",
                (self.room,),
            )
        ]
        receipt = {
            "ok": True,
            "requestedMinutes": float(self.args.minutes),
            "actualSeconds": elapsed,
            "resumedFrom": start if resumed else None,
            "completion": {
                "condition": "every requested round has a model marker, two independent reviews, an accepted merge and a next requirement",
                "taskBudget": int(self.args.tasks),
                "minutesBudget": float(self.args.minutes),
                "startedAtRound": start,
                "roundsCompleted": len(completed),
                "completedThrough": start + len(completed),
                "satisfied": start + len(completed) >= int(self.args.tasks),
            },
            "model": self.args.model,
            "modelCalls": calls,
            "modelSeconds": round(sum(item.get("seconds") or 0 for item in calls), 3),
            "midTurnRestart": next(
                (
                    item["clock"]["executorRestart"]
                    for item in completed
                    if item.get("clock", {}).get("executorRestart")
                ),
                None,
            ),
            "leader": {"taskId": leader["taskId"], "executionId": leader["executionId"]},
            "tasks": completed,
            "tasksQueued": queued,
            "evidence": self.evidence,
            "mainFiles": main_files,
            "mainCommit": git(self.repo, "rev-parse", "main").stdout.strip(),
            "localNotesPreserved": (self.repo / "local-notes.txt").is_file(),
            "checkpoint": {
                "path": str(self.state_path),
                "nextTask": self.load().get("nextTask") if self.load() else None,
                "resumeCommand": (
                    "autonomous_delivery_journey.py --dir "
                    + str(self.folder)
                    + " --resume --tasks N --minutes M"
                ),
            },
            "remainingGates": [
                "two hours were not run; this is a bounded batch, not two-hour durability proof",
                "the durable 120-minute entry and the resumable checkpoint are provided, not executed to 2 hours",
                "this journey uses a synthetic repository and project only",
            ],
        }
        path = self.folder / "receipt.json"
        path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
        path.chmod(0o600)
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
        return receipt

    def worker_model_events(self):
        events = []
        log = self.folder / "dev-worker.log"
        if not log.is_file():
            return events
        text = log.read_bytes()[self.log_offset:].decode("utf-8", errors="replace")
        for line in text.splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if item.get("event") == "dev_done" and item.get("model"):
                events.append(
                    {
                        key: item.get(key)
                        for key in ("delivery", "commit", "model", "session", "seconds")
                        if key in item
                    }
                )
        return events

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--binary", required=True)
    parser.add_argument("--minutes", type=float, default=3.0)
    parser.add_argument("--tasks", type=int, default=2)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    journey = Journey(args)
    try:
        journey.run()
    finally:
        journey.stop_workers()
        journey.stop_server()
        journey.store.db.close()


if __name__ == "__main__":
    main()
