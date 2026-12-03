"""Role worker for the autonomous delivery journey acceptance.

It is a real queue consumer: claim through the runner HTTP API, read the
assigned task text, perform the fixed worktree operation for the role, and
complete the execution. Dev tasks may ask one real designated-model turn to
produce the file bytes; the model route comes from the inherited operator
environment. No shell command or free-form Git argument is accepted from a
task.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request
import uuid

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[2] / "runner"))

from model_adapters import native_turn, ReplyFormatError  # noqa: E402

PROMPT = (
    "You are the developer in a synthetic project delivery. Produce the complete "
    "plain-text content for {file}. The file is a short operator guide for a local "
    "synthetic project. Begin with the exact line JOURNEY_MODEL_V1. Keep it under "
    "40 lines and never include credentials. Return exactly one JSON object with "
    "text (the file content) and mentions (an empty array). Task: {brief}"
)


def text_turn_with_retry(config, lane, prompt, pulse, record_retry):
    """Retry only a verified malformed text-only reply before any file write.

    No retry for model/session mismatch, timeout, quota, lost lease or a
    tool-enabled turn. Each attempt uses a fresh native session; strict JSON
    and the exact task remain mandatory. No partial output is committed.
    """
    if config.get("project_files") is not False or config.get("_project_mcp"):
        raise ValueError("Reply retry is restricted to text-only tasks")
    for attempt in range(1, 4):
        pulse()
        try:
            session, reply = native_turn(config, lane, None, prompt, pulse)
            if set(reply) != {"text", "mentions"} or reply["mentions"]:
                raise ReplyFormatError("Unexpected text-only task reply")
            return session, reply, attempt
        except ReplyFormatError:
            record_retry(attempt, attempt < 3)
            if attempt == 3:
                raise


def http(base, token, method, path, body=None):
    request = urllib.request.Request(
        base + "/selfhost/v1/runner/" + path,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.loads(response.read())


def task_text(context):
    parts = context["message"].get("content") or []
    return "\n".join(
        part["text"] for part in parts
        if part.get("type") == "text" and isinstance(part.get("text"), str)
    )


def file_sha(worktree, name):
    path = Path(worktree) / name
    if not path.is_file():
        return "none"
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Worker:
    def __init__(self, args):
        self.args = args
        self.base = args.base_url.rstrip("/")
        self.token = args.runner_token_file.read_text(encoding="ascii").strip()
        self.executor = "journey-" + args.role + "-" + uuid.uuid4().hex
        self.state = args.state.resolve()
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        args.state.chmod(0o700)

    def log(self, **event):
        print(json.dumps({"role": self.args.role, **event}, ensure_ascii=False), flush=True)

    def worktree(self, *arguments):
        completed = subprocess.run(
            [sys.executable, str(self.args.worktree_cli), "--db", str(self.args.db), *arguments],
            capture_output=True,
            text=True,
            timeout=60,
        )
        payload = json.loads(completed.stdout) if completed.stdout.strip() else {}
        return completed.returncode, payload

    def model_content(self, task):
        binary = self.args.binary
        if not binary or not self.args.model:
            raise RuntimeError("MODEL_CONFIG_REQUIRED")
        config = {
            "harness": "claude",
            "model": self.args.model,
            "binary": str(Path(binary).resolve(strict=True)),
            "model_env": True,
            "role": "Autonomous delivery developer",
            "instructions": "Answer the operator's bounded file-writing task directly.",
            "members": {},
            "project_files": False,
        }
        prompt = PROMPT.format(file=task["file"], brief=task.get("brief", ""))
        self.log(
            event="model_started",
            jobId=getattr(self, "job_id", None),
            delivery=task["delivery"],
            file=task["file"],
        )
        started = time.monotonic()
        def pulse():
            http(self.base, self.token, "POST", "executions/" + self.job_id,
                 {"operationId": uuid.uuid4().hex, "executorId": self.executor,
                  "epoch": self.job_epoch, "action": "heartbeat"})
        def record_retry(attempt, will_retry):
            self.log(event="model_reply_invalid", jobId=self.job_id,
                     delivery=task["delivery"], attempt=attempt, willRetry=will_retry)
        session, reply, attempts = text_turn_with_retry(
            config, self.state / ("model-" + self.executor), prompt, pulse, record_retry
        )
        pulse()
        return reply["text"].strip() + "\n", {
            "model": self.args.model,
            "session": session,
            "attempts": attempts,
            "seconds": round(time.monotonic() - started, 3),
        }

    def develop(self, task):
        delivery, worktree, name = task["delivery"], task["worktree"], task["file"]
        if task.get("model"):
            content, model = self.model_content(task)
        else:
            path = Path(worktree) / name
            if path.is_file():
                content = path.read_text(encoding="utf-8")
            else:
                content = task.get("content") or task.get("brief") or "Synthetic delivery\n"
            content = content.rstrip("\n") + "\n"
            model = None
        if task.get("rework_note") and "REVIEW_FIX" not in content:
            content = content.rstrip("\n") + "\n\nREVIEW_FIX: " + task["rework_note"] + "\n"
        payload = self.state / "payload.txt"
        payload.write_text(content, encoding="utf-8")
        code, written = self.worktree(
            "write", delivery, name,
            "--text-file", str(payload),
            "--previous-sha", file_sha(worktree, name),
            "--runner-token-file", str(self.args.runner_token_file),
        )
        if code:
            raise RuntimeError("WRITE_FAILED " + json.dumps(written))
        code, committed = self.worktree(
            "commit", delivery,
            "--message", task.get("message", "Autonomous delivery update"),
            "--runner-token-file", str(self.args.runner_token_file),
        )
        if code:
            raise RuntimeError("COMMIT_FAILED " + json.dumps(committed))
        return {
            "event": "dev_done",
            "delivery": delivery,
            "commit": committed["commit"],
            "sha256": written["sha256"],
            "changed": committed["changed"],
            **(model or {}),
        }

    def review(self, task):
        token = self.args.worktree_token_file
        if token is None:
            raise RuntimeError("REVIEWER_TOKEN_REQUIRED")
        code, reviewed = self.worktree(
            "review", task["delivery"],
            "--decision", task["decision"],
            "--note", task["note"],
            "--reviewer-token-file", str(token),
            "--expect-commit", task["commit"],
        )
        if code:
            raise RuntimeError("REVIEW_FAILED " + json.dumps(reviewed))
        return {
            "event": "review_done",
            "delivery": task["delivery"],
            "commit": reviewed["commit"],
            "decision": reviewed["decision"],
            "reviewId": reviewed["reviewId"],
        }

    def once(self):
        claimed = http(
            self.base, self.token, "POST", "claim",
            {"operationId": uuid.uuid4().hex, "executorId": self.executor},
        )["execution"]
        if not claimed:
            return False
        job = claimed
        self.job_id = job["id"]
        self.job_epoch = job["epoch"]
        route = "executions/" + job["id"]
        base = {"executorId": self.executor, "epoch": job["epoch"]}
        context = http(
            self.base, self.token, "GET",
            route + "/context?executorId=" + self.executor + "&epoch=" + str(job["epoch"]),
        )
        try:
            task = json.loads(task_text(context))
            if not isinstance(task, dict) or task.get("role") != self.args.role:
                raise RuntimeError("ROLE_TASK_MISMATCH")
            result = self.develop(task) if self.args.role == "dev" else self.review(task)
            text = json.dumps({"status": "done", **result}, ensure_ascii=False)
            event = result
        except Exception as error:
            text = json.dumps(
                {"status": "failed", "error": str(error)[:2000]}, ensure_ascii=False
            )
            event = {"event": "failed", "error": str(error)[:2000]}
        http(
            self.base, self.token, "POST", route,
            {
                "operationId": uuid.uuid4().hex,
                "action": "complete",
                "content": [{"type": "text", "text": text}],
                "mentions": [],
                **base,
            },
        )
        self.log(jobId=job["id"], **event)
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--role", required=True, choices=("dev", "review"))
    parser.add_argument("--runner-token-file", type=Path, required=True)
    parser.add_argument("--worktree-token-file", type=Path)
    parser.add_argument("--worktree-cli", type=Path, required=True)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--model")
    parser.add_argument("--binary")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    worker = Worker(args)
    while True:
        try:
            active = worker.once()
        except Exception as error:
            worker.log(event="worker_error", error=str(error)[:1000])
            if args.once:
                raise
            active = False
        if args.once:
            if not active:
                worker.log(event="idle")
            break
        if not active:
            time.sleep(1)


if __name__ == "__main__":
    main()
