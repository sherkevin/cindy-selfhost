"""Windows native Codex -> SSH forward -> Linux scoped group-queue acceptance."""
import argparse
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
import importlib.metadata
import json
import os
from pathlib import Path
import queue
import re
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
import time

_runner_modules = Path(__file__).resolve().parents[2] / "runner"
if _runner_modules.is_dir():
    sys.path.insert(0, str(_runner_modules))
from codex_loopback import Responses
from platform_runtime import check_native, protect_new_windows_path, verify_access


class ReceiptFixture(Responses):
    def reply(self, user_messages):
        texts = []
        for content in user_messages:
            if isinstance(content, list):
                content = "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
            texts.append(content.replace("\r\n", "\n"))
        candidates = [part.rsplit("CURRENT_TASK\n", 1)[1].lstrip() for part in texts if "CURRENT_TASK\n" in part]
        if len(candidates) != 1:
            raise ValueError(f"Expected one prompt with a current task, received {len(candidates)}")
        current, _ = json.JSONDecoder().raw_decode(candidates[0])
        match = re.fullmatch(r"Return the receipt for (CROSS_[0-9A-F]{16})", current["text"])
        if not match:
            raise ValueError("Expected one test challenge")
        self.server.receipts.append(match[1])
        return json.dumps({"text":"RECEIVED " + match[1], "mentions":[]})


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        proc.wait(8)


def stream(process, lines):
    for line in process.stdout:
        lines.put(line)
    lines.put(None)


def next_message(lines, timeout):
    line = lines.get(timeout=timeout)
    if line is None:
        raise RuntimeError("Linux fixture exited before its receipt")
    return json.loads(line)


def experiment(args, base):
    sec = ["-o","BatchMode=yes","-o","StrictHostKeyChecking=yes","-o","ConnectTimeout=8"]
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.@-]*", args.ssh):
        raise ValueError("Expected an SSH host alias")
    binary = args.codex.resolve(strict=True)
    check_native(binary)
    src = Path(__file__).resolve().parent
    host_script = (src / "windows_queue_host.py").read_text("utf-8")
    argv = ["env", "PYTHONDONTWRITEBYTECODE=1", "PYTHONPATH=" + args.remote_pythonpath,
            args.remote_python, "-u", "-c", host_script, "--chat", args.remote_chat, "--parent", args.remote_lab]
    with ExitStack() as jobs:
        linux = subprocess.Popen(["ssh","-T",*sec,args.ssh,shlex.join(argv)], stdout=subprocess.PIPE,
                                 stdin=subprocess.DEVNULL, text=True, encoding="utf-8")
        jobs.callback(stop, linux)
        lines = queue.Queue()
        threading.Thread(target=stream, args=(linux,lines), daemon=True).start()
        ready = next_message(lines, 25)
        assert ready["status"] == "ready" and ready["token"].startswith("rnr_")
        with socket.socket() as chooser:
            chooser.bind(("127.0.0.1",0))
            port = chooser.getsockname()[1]
        destination = f"127.0.0.1:{port}:127.0.0.1:{int(ready['port'])}"
        tunnel = subprocess.Popen(["ssh","-T","-N",*sec,"-o","ExitOnForwardFailure=yes","-L",destination,args.ssh],
                                  stdin=subprocess.DEVNULL)
        jobs.callback(stop, tunnel)
        for _ in range(70):
            if tunnel.poll() is not None:
                raise RuntimeError("SSH forward failed")
            try:
                with socket.create_connection(("127.0.0.1",port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            raise TimeoutError("SSH forward not ready")
        fixture = ThreadingHTTPServer(("127.0.0.1",0), ReceiptFixture)
        fixture.receipts = []
        jobs.callback(fixture.server_close)
        jobs.callback(fixture.shutdown)
        threading.Thread(target=fixture.serve_forever, daemon=True).start()
        grant = base / "scoped-token"
        grant.touch(exist_ok=False)
        verify_access(grant, True)
        grant.write_text(ready.pop("token"), encoding="utf-8")
        config = {"base_url":f"http://127.0.0.1:{port}","actor_id":ready["actor"],
                  "role":"Review engineer","harness":"codex","members":{},"model":"fixture","binary":str(binary),
                  "codex_base_url":f"http://127.0.0.1:{fixture.server_port}/v1",
                  "instructions":"Return the requested receipt in JSON without handing it to another member."}
        conf = base / "worker.json"
        conf.write_text(json.dumps(config), encoding="utf-8")
        cmd = [sys.executable,str(args.runner),"--config",str(conf),"--state",str(base/"state"),
               "--token-file",str(grant),"--once"]
        outcome = subprocess.run(cmd, capture_output=True, text=True, timeout=110, encoding="utf-8")
        if outcome.returncode:
            raise RuntimeError("Windows worker failed: " + outcome.stderr[-450:])
        receipts = [json.loads(line) for line in outcome.stdout.splitlines() if line.startswith("{")]
        if len(receipts) != 1 or receipts[0].get("status") != "completed":
            raise RuntimeError(f"Missing native completion, worker events={receipts}")
        windows = receipts[0]
        remote = next_message(lines, 15)
        assert remote["status"] == "completed" and remote["platform"] == "linux"
        assert linux.wait(10) == 0
        assert remote["jobId"] == windows["jobId"] and remote["roomId"] == windows["roomId"]
        assert fixture.receipts == [remote["challenge"]]
        return {"result":"PASS","queueOS":"linux","workerOS":sys.platform,
                "native":subprocess.check_output([str(binary),"--version"],text=True).strip(),
                "model":"Windows loopback deterministic fixture", "pywin32":importlib.metadata.version("pywin32"),
                "transport":"SSH forward, loopback on both sides","worker":windows,"groupReceipt":remote}


if __name__ == "__main__":
    if os.name != "nt":
        raise SystemExit("Run this driver on Windows")
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("remote-python","remote-pythonpath","remote-chat","remote-lab","ssh"):
        parser.add_argument("--"+arg, required=True)
    for arg in ("codex","runner","local-lab"):
        parser.add_argument("--"+arg, required=True, type=Path)
    args = parser.parse_args()
    args.local_lab.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.local_lab, prefix="windows-queue-") as folder:
        base = Path(folder).resolve()
        protect_new_windows_path(base)
        verify_access(base, True)
        proof = experiment(args, base)
    proof["temporaryDirectoriesRemoved"] = True
    print(json.dumps(proof, indent=2))
