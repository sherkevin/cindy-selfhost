"""Run native Codex with a deterministic, loopback-only Responses test double."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import threading
import time
import uuid


class Responses(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/v1/responses":
            return self.send_error(404)
        length = int(self.headers.get("Content-Length", 0))
        if not (0 < length < 4_000_000):
            return self.send_error(400)
        body = json.loads(self.rfile.read(length))
        if body.get("model") != "fixture":
            return self.send_error(400)
        # Extract solely from the actual user messages sent by Codex. The server
        # does not store a per-thread history or look up prior requests.
        user = [entry.get("content", "") for entry in body.get("input", [])
                if isinstance(entry, dict) and entry.get("role") == "user"]
        answer = self.reply(user)
        rid = "resp_" + uuid.uuid4().hex
        mid = "msg_" + uuid.uuid4().hex
        item = {"type": "message", "id": mid, "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": answer, "annotations": []}]}
        response = {"id": rid, "object": "response", "created_at": int(time.time()), "model": "fixture",
                    "status": "completed", "output": [item],
                    "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}}
        events = [
            ("response.created", {"response": {**response, "status": "in_progress", "output": []}}),
            ("response.output_item.added", {"output_index": 0, "item": {**item, "status": "in_progress", "content": []}}),
            ("response.output_text.delta", {"item_id": mid, "output_index": 0, "content_index": 0, "delta": answer}),
            ("response.output_item.done", {"output_index": 0, "item": item}),
            ("response.completed", {"response": response}),
        ]
        data = "".join("event: " + kind + "\ndata: " + json.dumps({"type": kind, "sequence_number": n, **fields}) +
                       "\n\n" for n, (kind, fields) in enumerate(events)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def reply(self, user_messages):
        markers = set(re.findall(r"LAB_[A-F0-9]{16}", json.dumps(user_messages)))
        self.server.counts.append(len(markers))
        return " ".join(sorted(markers))


def run(args):
    os.umask(0o077)
    parent = args.dir.resolve(strict=True)
    root = parent / ("codex-run-" + uuid.uuid4().hex)
    root.mkdir(mode=0o700)
    workspace = root / "workspace"
    workspace.mkdir(mode=0o700)
    binary = str(args.binary.resolve(strict=True))
    with open(binary, "rb") as header:
        assert header.read(4) == b"\x7fELF", "Expected native Codex executable"
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8",
           "HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1",
           "NO_PROXY": "localhost,127.0.0.1", "DO_NOT_TRACK": "1"}
    for key in ("HOME", "CODEX_HOME", "TMPDIR", "XDG_STATE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
        folder = root / key.lower()
        folder.mkdir(mode=0o700)
        env[key] = str(folder)
    relay = ThreadingHTTPServer(("127.0.0.1", 0), Responses)
    relay.counts = []
    threading.Thread(target=relay.serve_forever, daemon=True).start()
    try:
        addr = f"http://127.0.0.1:{relay.server_port}/v1"
        config = (f'model = "fixture"\nmodel_provider = "local_fixture"\n'
                  f'approval_policy = "never"\nsandbox_mode = "read-only"\n'
                  f'[model_providers.local_fixture]\nname = "Local fixture"\n'
                  f'base_url = "{addr}"\nwire_api = "responses"\n'
                  f'request_max_retries = 0\nstream_max_retries = 0\nsupports_websockets = false\n'
                  f'[analytics]\nenabled = false\n[feedback]\nenabled = false\n')
        (Path(env["CODEX_HOME"]) / "config.toml").write_text(config)
        version = subprocess.check_output([binary, "--version"], cwd=workspace, env=env, text=True).strip()
        markers = {g: "LAB_" + secrets.token_hex(8).upper() for g in ("A", "B")}
        ids, records = {}, []
        for op, group in [("seed", "A"), ("seed", "B"), ("resume", "B"), ("resume", "A")]:
            cmd = [binary, "exec"]
            if op == "resume":
                cmd += ["resume"]
            cmd += ["--skip-git-repo-check", "--json"]
            if op == "resume":
                cmd += [ids[group]]
                prompt = "Repeat the synthetic label from this conversation."
            else:
                prompt = f"Record this synthetic label: {markers[group]}"
            result = subprocess.run([*cmd, prompt], env=env, cwd=workspace, stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True, timeout=80)
            events = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
            if result.returncode:
                # These diagnostics can only concern the empty test profile.
                raise RuntimeError("Codex failed: " + str([e for e in events if "error" in e.get("type", "")])[:500] +
                                   result.stderr[-300:])
            thread_id = next(e["thread_id"] for e in events if e.get("type") == "thread.started")
            uuid.UUID(thread_id)
            if op == "seed":
                ids[group] = thread_id
            assert thread_id == ids[group]
            items = [e["item"] for e in events if e.get("type") == "item.completed"]
            observed = [i["type"] for i in items]
            errors = [i.get("message") for i in items if i["type"] == "error"]
            assert all(e and e.startswith("Model metadata for `fixture` not found. Defaulting to fallback metadata;")
                       for e in errors), f"Unexpected Codex diagnostic: {errors}"
            assert all(t in ("reasoning", "agent_message", "error") for t in observed), f"Unexpected action: {observed}"
            assert [i["text"] for i in items if i["type"] == "agent_message"] == [markers[group]]
            records.append({"group": group, "operation": op, "threadId": thread_id, "ownMarkerOnly": True,
                            "fixtureMetadataFallbackWarnings": len(errors)})
        assert ids["A"] != ids["B"]
        assert relay.counts == [1, 1, 1, 1], "Expected one isolated label on every actual backend request"
        print(json.dumps({"harness": version, "model": "local deterministic fixture", "role": "Project lead",
                          "requestMarkerCounts": relay.counts, "turns": records, "toolCalls": 0}, indent=2))
    finally:
        relay.shutdown()
        relay.server_close()
        assert root.parent == parent and root.is_dir() and not root.is_symlink()
        shutil.rmtree(root)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--dir", type=Path, required=True)
    run(parser.parse_args())
