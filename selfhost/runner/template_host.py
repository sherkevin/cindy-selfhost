"""Outward-only text-worker host. Executables and model routes come solely from its local operator."""

import argparse
import contextlib
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

from model_adapters import trusted_config_file
from platform_runtime import managed_process, private_dir, protect_new_windows_path, state_lock, verify_access
from text_runner import Api, ApiError


class TemplateHost:
    def __init__(self, config, state, token):
        self.config, self.state = config, state
        self.limit = config["max_workers"]
        if type(self.limit) is not int or not 1 <= self.limit <= 16:
            raise ValueError("Invalid local max_workers")
        self.api = Api(config["base_url"], token, namespace="hosts")
        self.templates = {}
        for key, path in config["templates"].items():
            obj = json.loads(trusted_config_file(path).read_text())
            if obj.get("harness") not in ("claude", "codex") or not obj.get("role"):
                raise ValueError("Invalid local text-worker template")
            self.templates[key] = obj

    def run_slot(self, item, worker):
        route = "slots/" + quote(item["slotId"], safe="")

        def slot(action):
            return self.api.request("POST", route, {"action": action, "workerId": worker})

        try:
            local = self.templates.get(item["templateKey"])
            if not local or (local["role"], local["harness"]) != (item["role"], item["harness"]):
                raise ValueError("No matching approved local template")
            actor = item["actorId"]
            uuid.UUID(actor)
            # One role can enter more than one authorized room. Its child worker
            # binds native sessions by actor, room and topic, independently.
            home = self.state / ("a" + hashlib.sha256(actor.encode()).hexdigest()[:24])
            private_dir(home)
            with tempfile.TemporaryDirectory(dir=self.state, prefix="slot-") as tmp:
                root = Path(tmp)
                if os.name == "nt":
                    protect_new_windows_path(root)
                private_dir(root)
                cfg = {**local, "actor_id": actor, "base_url": self.config["base_url"]}
                cfg.setdefault("members", {})
                grant = root / "grant"
                grant.write_text(item["runnerToken"])
                verify_access(grant, True)
                settings = root / "settings.json"
                settings.write_text(json.dumps(cfg), encoding="utf-8")
                cmd = [
                    sys.executable,
                    str(Path(__file__).with_name("text_runner.py")),
                    "--once",
                    "--config",
                    str(settings),
                    "--state",
                    str(home),
                    "--token-file",
                    str(grant),
                ]
                with managed_process(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                ) as process:
                    while True:
                        try:
                            output = process.communicate(timeout=25)[0]
                            break
                        except subprocess.TimeoutExpired:
                            slot("renew")
                    if process.returncode:
                        raise RuntimeError("Native worker process failed")
                    event = json.loads(output)
                    print(
                        json.dumps(
                            {
                                k: event[k]
                                for k in (
                                    "role",
                                    "status",
                                    "jobId",
                                    "roomId",
                                    "nativeSessionId",
                                    "nativeElapsedSeconds",
                                    "errorCategory",
                                    "errorAt",
                                    "reason",
                                )
                                if k in event
                            },
                            ensure_ascii=False,
                        ),
                        flush=True,
                    )
        finally:
            with contextlib.suppress(ApiError, OSError):
                slot("release")

    def serve(self, once=False):
        from http.client import HTTPException

        active = {}
        with ThreadPoolExecutor(max_workers=self.limit) as pool:
            while True:
                for f in list(active):
                    if f.done():
                        active.pop(f)
                        try:
                            f.result()
                        except (ApiError, OSError, ValueError, RuntimeError, HTTPException) as error:
                            print("Slot failed: " + type(error).__name__, file=sys.stderr, flush=True)
                            if once or isinstance(error,(ValueError,RuntimeError)):
                                raise
                if len(active) < self.limit:
                    worker = uuid.uuid4().hex
                    item = self.api.request(
                        "POST",
                        "acquire",
                        {
                            "operationId": uuid.uuid4().hex,
                            "workerId": worker,
                            "templateKeys": list(self.templates),
                            "capabilities": {
                                "maxWorkers": self.limit,
                                "activeSlots": list(active.values()),
                                "templates": {key: {"role": t["role"], "harness": t["harness"]}
                                              for key, t in self.templates.items()},
                            },
                        },
                    )["assignment"]
                    if item:
                        active[pool.submit(self.run_slot, item, worker)] = item["slotId"]
                        if once:
                            next(iter(active)).result()
                            return
                        continue
                if once:
                    print(json.dumps({"status": "idle"}), flush=True)
                    return
                time.sleep(0.75)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ("config", "state", "token-file"):
        parser.add_argument("--" + k, required=True, type=Path)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    token = trusted_config_file(args.token_file.absolute())
    verify_access(token, True)
    state = args.state.resolve()
    private_dir(state)
    secret = token.read_text().strip()
    if not secret.startswith("hst_"):
        raise ValueError("Expected a project host credential")
    with state_lock(state / "host.lock"):
        TemplateHost(
            json.loads(trusted_config_file(args.config.absolute()).read_text()), state, secret
        ).serve(args.once)
