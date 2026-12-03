"""Authenticated Host task-entry acceptance for the two isolated N06 workdirs.

Starts the real preview stack with two synthetic accounts, two operator
identities and two target devices with isolated workdirs.  The minimal Host
`/tasks` entry logs in with each synthetic account token, lists only that
account's task, and opens the task-bound file page.  HTTP and real Chromium
cover list/preview, transfer and SHA-256, task/controller/target switching,
path and symlink escapes, revocation and the other account remaining usable.

Run:

  /path/to/venv/bin/python selfhost/tests/device_preview_web_files.py \
    --upstream /path/.../cindy --deps /path/.../node_modules \
    --work /path/on/data3/device-task-web-run \
    --evidence-dir /path/on/data3/.../device \
    --chrome /path/to/chrome-headless-shell \
    --playwright /path/to/playwright-core/index.mjs

The script refuses a non-empty --work directory instead of deleting caller data.
"""
import argparse
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from device_preview_workers import PREVIEW, REPO, Worker, assert_loopback, run_checked, write_private

OPERATOR_A = "web-operator-a"
OPERATOR_B = "web-operator-b"
PHONE_ID = "web-phone"
TABLET_ID = "web-tablet"
TASK_PHONE = "task-n06-phone"
TASK_TABLET = "task-n06-tablet"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write_evidence(evidence_dir, name, payload):
    path = evidence_dir / name
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    return str(path)


class Client:
    def __init__(self, base):
        self.base = base
        self.cookie = None

    def request(self, method, route, params=None, body=None, origin=True, timeout=240):
        url = self.base + route
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(url, data=data, method=method)
        if origin:
            request.add_header("Origin", self.base)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        if self.cookie:
            request.add_header("Cookie", self.cookie)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
                set_cookie = response.headers.get("set-cookie")
                if set_cookie:
                    self.cookie = set_cookie.split(";", 1)[0]
                return response.status, json.loads(raw), raw
        except urllib.error.HTTPError as error:
            raw = error.read()
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = {"ok": False, "code": "NON_JSON_ERROR", "raw": raw[:200].decode("utf-8", "replace")}
            return error.code, payload, raw

    def ok(self, method, route, params=None, body=None, origin=True, timeout=240):
        status, payload, raw = self.request(method, route, params=params, body=body, origin=origin, timeout=timeout)
        assert status == 200, f"{method} {route} -> {status}: {payload}"
        assert payload and payload.get("ok") is True, (method, route, payload)
        return payload

    def err(self, method, route, params=None, body=None, origin=True, allowed=range(400, 504), timeout=240):
        status, payload, raw = self.request(method, route, params=params, body=body, origin=origin, timeout=timeout)
        assert status in allowed, f"{method} {route} unexpectedly returned {status}: {payload}"
        assert payload and payload.get("ok") is False, (method, route, payload)
        assert "SYNTHETIC OUTSIDE SECRET" not in raw.decode("utf-8", "replace"), (method, route)
        return payload

    def login(self, token):
        payload = self.ok("POST", "/api/login", body={"token": token})
        assert self.cookie, "login did not set a session cookie"
        return payload


def http_text(base, route, timeout=30):
    with urllib.request.urlopen(urllib.request.Request(base + route), timeout=timeout) as response:
        return response.status, response.headers.get("content-type", ""), response.read().decode("utf-8")


def wait_ready(worker, mark, timeout=60):
    fs_ready, _ = worker.wait("file-service-ready", after=mark, timeout=timeout)
    assert fs_ready["originalRpc"] is True, fs_ready
    ready, _ = worker.wait("worker-ready", after=mark, timeout=timeout)
    assert ready["files"] is True, ready
    return fs_ready


def wait_adapter(process, stdout, stderr_path, timeout=40):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        line = stdout.readline()
        if line:
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            if payload.get("ok") is True:
                return payload
        if process.poll() is not None:
            break
        time.sleep(0.05)
    detail = stderr_path.read_text("utf-8") if stderr_path.exists() else ""
    raise AssertionError(f"file-web adapter did not start: {detail[-2000:]}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", type=Path, required=True)
    parser.add_argument("--deps", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--evidence-dir", type=Path, default=None)
    parser.add_argument("--node", default=shutil.which("node") or "node")
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--chrome", default=os.environ.get("CHROME_BIN"))
    parser.add_argument("--playwright", default=os.environ.get("PLAYWRIGHT_CORE"))
    args = parser.parse_args()
    os.environ["AINDY_NODE"] = args.node
    if not args.chrome or not Path(args.chrome).is_file():
        raise SystemExit("--chrome or CHROME_BIN must point to a Chromium headless binary")
    if not args.playwright or not Path(args.playwright).is_file():
        raise SystemExit("--playwright or PLAYWRIGHT_CORE must point to playwright-core/index.mjs")
    browser_script = REPO / "selfhost" / "tests" / "device_preview_web_browser.mjs"
    assert browser_script.is_file(), browser_script

    work = args.work.resolve()
    if work.exists():
        if any(work.iterdir()):
            raise SystemExit(f"--work must be a new or empty directory; existing data is preserved: {work}")
    else:
        work.mkdir(parents=True, mode=0o700)
    evidence_dir = (args.evidence_dir or os.environ.get("AINDY_DEVICE_EVIDENCE_DIR"))
    if not evidence_dir:
        raise SystemExit("--evidence-dir or AINDY_DEVICE_EVIDENCE_DIR is required")
    evidence_dir = Path(evidence_dir).resolve()
    evidence_dir.mkdir(parents=True, exist_ok=True)

    logs = work / "logs"
    logs.mkdir(mode=0o700)
    dist = work / "dist"
    files = work / "files"
    workers = {}
    checks = {}
    stack_up = []
    adapter = None
    adapter_log = None
    started_at = time.time()

    try:
        build = run_checked([
            args.node, str(PREVIEW), "build",
            "--upstream", str(args.upstream.resolve()),
            "--deps", str(args.deps.resolve()),
            "--out", str(dist),
        ], cwd=REPO, capture_output=True)
        metadata = json.loads(build.stdout)
        for line in build.stderr.splitlines():
            print("build:", line)
        for name in ("file-cli.mjs", "file-web.mjs", "file-browser.html", "file-host.html", "worker.mjs", "gateway.mjs"):
            assert (dist / name).is_file(), name
        checks["buildIncludesHostAndFileEntries"] = True

        stack_a_dir = work / "stack-a"
        stack_b_dir = work / "stack-b"
        for stack_dir in (stack_a_dir, stack_b_dir):
            stack_dir.mkdir(mode=0o700)
            (stack_dir / "dist").symlink_to(dist, target_is_directory=True)
        up_a = run_checked([
            args.node, str(PREVIEW), "up", "--work", str(stack_a_dir),
            "--python", args.python, "--accounts", "Alpha Owner",
        ], cwd=REPO, capture_output=True)
        stack_a = json.loads(up_a.stdout)
        stack_up.append(stack_a_dir)
        up_b = run_checked([
            args.node, str(PREVIEW), "up", "--work", str(stack_b_dir),
            "--python", args.python, "--accounts", "Beta Owner",
        ], cwd=REPO, capture_output=True)
        stack_b = json.loads(up_b.stdout)
        stack_up.append(stack_b_dir)
        assert stack_a["loopbackOnly"] is True and stack_b["loopbackOnly"] is True
        assert_loopback(stack_a["gateway"]["url"])
        assert_loopback(stack_b["gateway"]["url"])
        accounts_a = json.loads((stack_a_dir / "accounts.json").read_text("utf-8"))
        accounts_b = json.loads((stack_b_dir / "accounts.json").read_text("utf-8"))
        assert len(accounts_a) == 1 and len(accounts_b) == 1
        accounts = [accounts_a[0], accounts_b[0]]
        token_a = work / "alpha.token"
        token_b = work / "beta.token"
        run_checked([args.node, str(PREVIEW), "token", "--work", str(stack_a_dir), "--account", "0", "--out", str(token_a)], cwd=REPO, capture_output=True)
        run_checked([args.node, str(PREVIEW), "token", "--work", str(stack_b_dir), "--account", "0", "--out", str(token_b)], cwd=REPO, capture_output=True)
        token_a_value = token_a.read_text("utf-8").strip()
        token_b_value = token_b.read_text("utf-8").strip()
        assert token_a_value != token_b_value
        checks["twoSyntheticAccounts"] = True

        operator_a = files / "operator-a"
        operator_b = files / "operator-b"
        phone = files / "phone"
        tablet = files / "tablet"
        outside = files / "outside-writes"
        receive_a = operator_a / "received"
        receive_b = operator_b / "received"
        for directory in (
            operator_a, operator_b, receive_a, receive_b,
            phone / "notes", phone / "data", phone / "docs",
            tablet / "notes", tablet / "data", outside,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        (phone / "received").mkdir(exist_ok=True)
        (tablet / "received").mkdir(exist_ok=True)

        phone_readme = b"phone isolated N06 workdir\nsecond line\n"
        tablet_readme = b"tablet isolated N06 workdir - different content\n"
        phone_payload = bytes((index * 29 + 7) % 256 for index in range(200_000))
        tablet_payload = bytes((index * 31 + 9) % 256 for index in range(300_000))
        binary = b"\x00\x01\x02binary-only\x00synthetic\x00payload" + bytes(range(64))
        outside_secret = b"SYNTHETIC OUTSIDE SECRET - must never leave its sibling directory\n"
        unicode_text = ("a" * 11) + ("汉" * 2000)
        (phone / "notes" / "readme.txt").write_bytes(phone_readme)
        (phone / "notes" / "unicode.txt").write_text(unicode_text, encoding="utf-8")
        (phone / "data" / "payload.bin").write_bytes(phone_payload)
        (phone / "data" / "binary.bin").write_bytes(binary)
        (tablet / "notes" / "readme.txt").write_bytes(tablet_readme)
        (tablet / "data" / "tablet.bin").write_bytes(tablet_payload)
        (files / "outside-secret.txt").write_bytes(outside_secret)
        (outside / "existing.txt").write_bytes(b"outside destination stays unchanged\n")
        os.symlink("../../outside-secret.txt", phone / "notes" / "escape.txt")
        os.symlink("../../outside-writes", receive_a / "outside-dir")
        os.symlink("../../outside-writes/existing.txt", receive_a / "outside-file")
        checks["syntheticIsolatedWorkdirs"] = True

        task_context_payload = {
            "tasks": [
                {"taskId": TASK_PHONE, "title": "N06 synthetic phone task", "room": "room-n06",
                 "controller": OPERATOR_A, "deviceId": PHONE_ID, "dir": "notes"},
                {"taskId": TASK_TABLET, "title": "N06 synthetic tablet task", "room": "room-n06",
                 "controller": OPERATOR_B, "deviceId": TABLET_ID, "dir": "notes"},
            ],
        }
        task_context = work / "task-context.json"
        write_private(task_context, task_context_payload)
        task_context_evidence = write_evidence(evidence_dir, "web-task-context.json", task_context_payload)

        (work / "workers").mkdir(mode=0o700)
        specs = (
            (OPERATOR_A, "Web operator A", operator_a, receive_a, token_a, stack_a),
            (PHONE_ID, "Web phone", phone, phone / "received", token_a, stack_a),
            (OPERATOR_B, "Web operator B", operator_b, receive_b, token_b, stack_b),
            (TABLET_ID, "Web tablet", tablet, tablet / "received", token_b, stack_b),
        )
        for device_id, name, workdir, receive, token_path, stack_for_device in specs:
            config_path = work / "workers" / f"{device_id}.json"
            write_private(config_path, {
                "gatewayUrl": stack_for_device["gateway"]["url"],
                "tokenFile": str(token_path),
                "deviceId": device_id,
                "deviceName": name,
                "platform": "linux",
                "stateDir": str(work / "workers" / device_id),
                "fileService": {
                    "workdir": str(workdir),
                    "receiveDir": str(receive),
                    "maxPreviewBytes": 1000,
                    "maxTransferBytes": 4 * 1024 * 1024,
                    "chunkBytes": 16384,
                    "originalRpc": True,
                    "rpcIdleMs": 10000,
                },
            })
            workers[device_id] = Worker(device_id, Path(args.node), dist / "worker.mjs", config_path, logs)

        marks = {name: worker.start().mark() for name, worker in workers.items()}
        for name, worker in workers.items():
            event, _ = worker.wait("pending", after=marks[name], timeout=60)
            assert event["deviceId"] == name
        for stack_dir, device_ids in ((stack_a_dir, (OPERATOR_A, PHONE_ID)), (stack_b_dir, (OPERATOR_B, TABLET_ID))):
            pending = json.loads(run_checked([
                args.node, str(PREVIEW), "pair", "--work", str(stack_dir), "--account", "0",
            ], cwd=REPO, capture_output=True).stdout)["pending"]
            assert {entry["deviceId"] for entry in pending} == set(device_ids), pending
            for device_id in device_ids:
                run_checked([
                    args.node, str(PREVIEW), "approve", "--work", str(stack_dir),
                    "--device", device_id, "--account", "0",
                ], cwd=REPO, capture_output=True)
        for name, worker in workers.items():
            wait_ready(worker, marks[name])
        checks["accountsAndDevicesApproved"] = True

        for name in (OPERATOR_A, OPERATOR_B):
            workers[name].stop()
            workers[name].close_log()
            del workers[name]

        config_a = work / "workers" / f"{OPERATOR_A}.json"
        config_b = work / "workers" / f"{OPERATOR_B}.json"
        adapter_log = (work / "logs" / "file-web.stderr.log").open("w", encoding="utf-8")
        adapter = subprocess.Popen(
            [args.node, str(PREVIEW), "file-web", "--work", str(work),
             "--config", f"{OPERATOR_A}={config_a}", "--config", f"{OPERATOR_B}={config_b}",
             "--task-context", str(task_context), "--port", "0"],
            cwd=REPO, text=True, stdout=subprocess.PIPE, stderr=adapter_log, bufsize=1,
            start_new_session=True,
        )
        startup = wait_adapter(adapter, adapter.stdout, work / "logs" / "file-web.stderr.log")
        base = startup["url"]
        assert startup["loopbackOnly"] is True and startup["readOnly"] is True
        assert startup["authenticationRequired"] is True and startup["originalEntry"] is False
        assert startup["controllers"] == [OPERATOR_A, OPERATOR_B]
        checks["authenticatedHostEntry"] = True

        def run_browser(mode):
            env = os.environ.copy()
            env.update({
                "WEB_URL": base, "PLAYWRIGHT_CORE": str(args.playwright), "CHROME_BIN": str(args.chrome),
                "EVIDENCE": str(evidence_dir), "MODE": mode,
                "TOKEN_A": token_a_value, "TOKEN_B": token_b_value,
                "TASK_PHONE": TASK_PHONE, "TASK_TABLET": TASK_TABLET,
                "PHONE_SHA256": sha(phone_readme), "TABLET_SHA256": sha(tablet_readme),
                "PHONE_DEST": "phone/browser-readme.txt", "TABLET_DEST": "tablet/browser-readme.txt",
                "PHONE_RECEIVED": str(receive_a / "phone" / "browser-readme.txt") if mode == "normal" else "",
                "TABLET_RECEIVED": str(receive_b / "tablet" / "browser-readme.txt"),
                "TMPDIR": str(work / "browser-tmp"), "XDG_CACHE_HOME": str(work / "browser-cache"),
                "XDG_CONFIG_HOME": str(work / "browser-config"), "HOME": str(work / "browser-home"),
            })
            for directory in ("browser-tmp", "browser-cache", "browser-config", "browser-home"):
                (work / directory).mkdir(mode=0o700, exist_ok=True)
            process = subprocess.run([args.node, str(browser_script)], cwd=REPO, env=env,
                                     text=True, capture_output=True, timeout=300)
            result_path = evidence_dir / f"web-browser-{mode}.json"
            assert result_path.is_file(), (process.returncode, process.stdout, process.stderr)
            payload = json.loads(result_path.read_text("utf-8"))
            assert process.returncode == 0, (process.returncode, payload, process.stderr[-2000:])
            assert payload.get("ok") is True, payload
            return payload

        # ── G1: authenticated Host task entry and isolated account tasks ───
        page_status, page_type, page = http_text(base, "/")
        host_status, host_type, host_page = http_text(base, "/tasks")
        assert page_status == 200 and page_type.startswith("text/html")
        assert host_status == 200 and host_type.startswith("text/html")
        for marker in ("设备文件", "任务入口", 'id="task-banner"', 'id="file-table"', 'id="path-input"'):
            assert marker in page, marker
        for marker in ("设备任务入口", 'id="login-token"', 'id="tasks"', "非原版 renderer"):
            assert marker in host_page, marker
        health = Client(base).ok("GET", "/api/health")
        assert health["authenticationRequired"] is True and health["originalEntry"] is False
        assert "tasks" not in health and "controllers" not in health
        anon = Client(base)
        assert anon.err("GET", "/api/session", allowed=(401,))["code"] == "AUTHENTICATION_REQUIRED"
        assert anon.err("GET", "/api/list", params={"task": TASK_PHONE}, allowed=(401,))["code"] == "AUTHENTICATION_REQUIRED"
        assert anon.err("POST", "/api/login", body={"token": "synthetic-wrong-token"}, allowed=(401,))["code"] == "LOGIN_REJECTED"
        assert anon.err("POST", "/api/login", body={"token": token_a_value}, origin=False, allowed=(403,))["code"] == "ORIGIN_REJECTED"
        checks["loginRequired"] = True
        checks["originRequired"] = True

        client_a = Client(base)
        login_a = client_a.login(token_a_value)
        assert login_a["controller"] == OPERATOR_A
        assert {task["taskId"] for task in login_a["tasks"]} == {TASK_PHONE}
        session_a = client_a.ok("GET", "/api/session")
        assert session_a["controller"] == OPERATOR_A and {task["taskId"] for task in session_a["tasks"]} == {TASK_PHONE}
        task_a = client_a.ok("GET", "/api/task", params={"task": TASK_PHONE})
        assert task_a["task"]["deviceId"] == PHONE_ID and task_a["target"]["deviceId"] == PHONE_ID
        assert task_a["entry"]["original"] is False
        assert client_a.err("GET", "/api/task", params={"task": TASK_TABLET}, allowed=(403,))["code"] == "TASK_CONTEXT_MISMATCH"
        assert client_a.err("GET", "/api/task", params={"task": TASK_PHONE, "controller": OPERATOR_B}, allowed=(403,))["code"] == "TASK_CONTEXT_MISMATCH"
        assert client_a.err("GET", "/api/task", params={"task": TASK_PHONE, "to": TABLET_ID}, allowed=(403,))["code"] == "TASK_CONTEXT_MISMATCH"
        assert client_a.err("GET", "/api/list", allowed=(400,))["code"] == "TASK_REQUIRED"
        phone_list = client_a.ok("GET", "/api/list", params={"task": TASK_PHONE, "path": "notes"})
        assert "notes/readme.txt" in {entry["relPath"] for entry in phone_list["entries"]}
        phone_preview = client_a.ok("GET", "/api/preview", params={"task": TASK_PHONE, "path": "notes/readme.txt"})
        assert phone_preview["content"] == phone_readme.decode()
        assert phone_preview["target"] == PHONE_ID and phone_preview["task"]["taskId"] == TASK_PHONE
        info = client_a.ok("GET", "/api/info", params={"task": TASK_PHONE})
        assert info["originalFileService"]["schemaVersion"] == 4
        checks["accountATaskOnly"] = True
        checks["taskBinding"] = True
        checks["phoneListPreviewInfo"] = True

        client_b = Client(base)
        login_b = client_b.login(token_b_value)
        assert login_b["controller"] == OPERATOR_B
        assert {task["taskId"] for task in login_b["tasks"]} == {TASK_TABLET}
        assert client_b.err("GET", "/api/task", params={"task": TASK_PHONE}, allowed=(403,))["code"] == "TASK_CONTEXT_MISMATCH"
        tablet_list = client_b.ok("GET", "/api/list", params={"task": TASK_TABLET, "path": "notes"})
        assert {entry["relPath"] for entry in tablet_list["entries"]} == {"notes/readme.txt"}
        tablet_preview = client_b.ok("GET", "/api/preview", params={"task": TASK_TABLET, "path": "notes/readme.txt"})
        assert tablet_preview["content"] == tablet_readme.decode()
        assert tablet_preview["content"] != phone_preview["content"]
        checks["accountBTaskOnly"] = True
        checks["isolatedTextPreview"] = True

        browser_normal = run_browser("normal")
        for key in ("hostLoginA", "accountTaskIsolationA", "taskBindingA", "listPreviewA", "attributionA",
                    "hostLoginB", "accountTaskIsolationB", "tabletTaskPreview", "wrongTaskA", "wrongTaskB",
                    "noLoginRejected", "noTaskRejected", "phoneReceivedSha256", "tabletReceivedSha256"):
            assert browser_normal["checks"].get(key) is True, (key, browser_normal)
            checks[f"G1_browser_{key}"] = True
        for key in ("traversalRejected", "downloadVerifyA", "downloadVerifyB", "wrongTaskA", "wrongTaskB", "noLoginRejected", "noTaskRejected"):
            assert browser_normal["checks"].get(key) is True, (key, browser_normal)
            checks[f"G2_browser_{key}"] = True
        assert (receive_a / "phone" / "browser-readme.txt").read_bytes() == phone_readme
        assert (receive_b / "tablet" / "browser-readme.txt").read_bytes() == tablet_readme

        # ── G2: transfer, SHA, containment, revocation ───────────────────
        phone_download = client_a.ok("POST", "/api/download", body={
            "task": TASK_PHONE, "path": "notes/readme.txt", "dest": "phone/readme.txt",
            "expectSha256": sha(phone_readme),
        })
        phone_received = receive_a / "phone" / "readme.txt"
        assert phone_received.read_bytes() == phone_readme
        assert phone_download["sha256"] == sha(phone_readme)
        assert phone_download["sourceDevice"] == PHONE_ID
        assert phone_download["integrity"]["mode"] == "expected_sha256"
        tablet_download = client_b.ok("POST", "/api/download", body={
            "task": TASK_TABLET, "path": "notes/readme.txt", "dest": "tablet/readme.txt",
        })
        tablet_received = receive_b / "tablet" / "readme.txt"
        assert tablet_received.read_bytes() == tablet_readme
        assert tablet_download["integrity"]["mode"] == "local_only"
        assert tablet_download["sourceDevice"] == TABLET_ID
        verified = client_a.ok("POST", "/api/verify", body={"task": TASK_PHONE, "dest": "phone/readme.txt", "expectSha256": sha(phone_readme)})
        assert verified["integrity"]["mode"] == "expected_sha256" and verified["integrity"]["matches"] is True
        wrong = client_a.err("POST", "/api/verify", body={"task": TASK_PHONE, "dest": "phone/readme.txt", "expectSha256": "0" * 64}, allowed=(422,))
        assert wrong["code"] == "INTEGRITY_MISMATCH"
        checks["transferSha"] = True
        checks["verifySha"] = True

        traversal = client_a.err("GET", "/api/list", params={"task": TASK_PHONE, "path": "../outside-secret.txt"})
        absolute = client_a.err("GET", "/api/preview", params={"task": TASK_PHONE, "path": "/etc/passwd"})
        symlink = client_a.err("GET", "/api/preview", params={"task": TASK_PHONE, "path": "notes/escape.txt"})
        traversal_download = client_a.err("POST", "/api/download", body={"task": TASK_PHONE, "path": "../outside-secret.txt", "dest": "escape.bin"})
        symlink_download = client_a.err("POST", "/api/download", body={"task": TASK_PHONE, "path": "notes/escape.txt", "dest": "escape-link.bin"})
        dest_escape = client_a.err("POST", "/api/download", body={"task": TASK_PHONE, "path": "notes/readme.txt", "dest": "../../dest-escape.bin"})
        assert not (receive_a / "escape.bin").exists() and not (receive_a / "escape-link.bin").exists()
        assert not (files / "dest-escape.bin").exists() and not (work / "dest-escape.bin").exists()
        checks["traversalRejected"] = True
        checks["absoluteRejected"] = True
        checks["symlinkRejected"] = True
        checks["destinationTraversalRejected"] = True

        existing = receive_a / "existing.bin"
        existing.write_bytes(b"existing destination must stay\n")
        before = sha(existing.read_bytes())
        mismatch = client_a.err("POST", "/api/download", body={
            "task": TASK_PHONE, "path": "notes/readme.txt", "dest": "existing.bin", "expectSha256": "0" * 64,
        }, allowed=(422,))
        assert mismatch["destinationUnchanged"] is True and sha(existing.read_bytes()) == before
        outside_before = (outside / "existing.txt").read_bytes()
        parent = client_a.err("POST", "/api/download", body={"task": TASK_PHONE, "path": "notes/readme.txt", "dest": "outside-dir/escape.bin"})
        assert parent["code"] in ("UNSAFE_DESTINATION", "BAD_REQUEST", "FAILED", "OPERATION_FAILED"), parent
        file_error = client_a.err("POST", "/api/download", body={"task": TASK_PHONE, "path": "notes/readme.txt", "dest": "outside-file"})
        assert file_error["code"] in ("DESTINATION_IS_SYMLINK", "UNSAFE_DESTINATION", "BAD_REQUEST", "FAILED", "OPERATION_FAILED"), file_error
        assert (outside / "existing.txt").read_bytes() == outside_before
        assert client_a.err("POST", "/api/download", body={"task": TASK_PHONE, "controller": OPERATOR_B, "path": "notes/readme.txt", "dest": "switch.bin"}, allowed=(403,))["code"] == "TASK_CONTEXT_MISMATCH"
        assert client_a.err("POST", "/api/download", body={"task": TASK_PHONE, "to": TABLET_ID, "path": "notes/readme.txt", "dest": "switch.bin"}, allowed=(403,))["code"] == "TASK_CONTEXT_MISMATCH"
        checks["existingDestinationPreserved"] = True
        checks["receiveSymlinkRejected"] = True
        checks["controllerTargetSwitchRejected"] = True

        def parallel(controller_client, task_id, dest):
            return controller_client.ok("POST", "/api/download", body={"task": task_id, "path": "notes/readme.txt", "dest": dest}, timeout=300)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(parallel, client_a, TASK_PHONE, "parallel-a.bin")
            second = pool.submit(parallel, client_b, TASK_TABLET, "parallel-b.bin")
            result_a, result_b = first.result(), second.result()
        assert (receive_a / "parallel-a.bin").read_bytes() == phone_readme
        assert (receive_b / "parallel-b.bin").read_bytes() == tablet_readme
        assert result_a["sourceDevice"] == PHONE_ID and result_b["sourceDevice"] == TABLET_ID
        checks["parallelTwoAccounts"] = True

        revoke = json.loads(run_checked([
            args.node, str(PREVIEW), "revoke", "--work", str(stack_a_dir), "--device", PHONE_ID, "--account", "0",
        ], cwd=REPO, capture_output=True).stdout)
        assert revoke["device"]["status"] == "revoked"
        assert client_a.err("GET", "/api/list", params={"task": TASK_PHONE}, allowed=(403,))["code"] == "TARGET_NOT_AUTHORIZED"
        assert client_a.err("GET", "/api/preview", params={"task": TASK_PHONE, "path": "notes/readme.txt"}, allowed=(403,))["code"] == "TARGET_NOT_AUTHORIZED"
        assert client_a.err("POST", "/api/download", body={"task": TASK_PHONE, "path": "notes/readme.txt", "dest": "revoked.bin"}, allowed=(403,))["code"] == "TARGET_NOT_AUTHORIZED"
        assert client_a.err("GET", "/api/task", params={"task": TASK_TABLET}, allowed=(403,))["code"] == "TASK_CONTEXT_MISMATCH"
        assert client_b.ok("GET", "/api/list", params={"task": TASK_TABLET, "path": "notes"})
        after_revoke = client_b.ok("POST", "/api/download", body={"task": TASK_TABLET, "path": "notes/readme.txt", "dest": "tablet/after-revoke.txt"})
        assert (receive_b / "tablet" / "after-revoke.txt").read_bytes() == tablet_readme
        assert after_revoke["sha256"] == sha(tablet_readme)
        checks["revokedOldAccessFails"] = True
        checks["otherAccountStillWorks"] = True

        browser_revoked = run_browser("revoked")
        for key in ("revokedTaskRejected", "otherTaskStillWorks", "tabletReceivedSha256"):
            assert browser_revoked["checks"].get(key) is True, (key, browser_revoked)
            checks[f"G2_browser_{key}"] = True

        g1_checks = {
            "twoSyntheticAccounts": True, "loginRequired": True, "originRequired": True,
            "accountATaskOnly": True, "accountBTaskOnly": True, "taskBinding": True,
            "phoneListPreviewInfo": True, "isolatedTextPreview": True,
            "browserHostLogin": True, "browserTaskIsolation": True,
        }
        g1_evidence = write_evidence(evidence_dir, "web-g1.json", {
            "ok": True, "gate": "G1", "page": {"status": page_status, "contentType": page_type, "bytes": len(page.encode("utf-8"))},
            "hostPage": {"status": host_status, "contentType": host_type, "bytes": len(host_page.encode("utf-8"))},
            "health": health, "loginA": login_a, "loginB": login_b,
            "taskA": task_a, "lists": {"phone": phone_list, "tablet": tablet_list},
            "previews": {"phone": phone_preview, "tablet": tablet_preview},
            "browser": browser_normal, "checks": g1_checks, "workDir": str(work),
            "endpoints": {"gateways": [stack_a["gateway"]["url"], stack_b["gateway"]["url"]], "web": base},
        })
        checks.update({f"G1_{key}": value for key, value in g1_checks.items()})

        g2_checks = {
            "transferSha": True, "verifySha": True, "traversalRejected": True, "absoluteRejected": True,
            "symlinkRejected": True, "destinationTraversalRejected": True, "existingDestinationPreserved": True,
            "receiveSymlinkRejected": True, "controllerTargetSwitchRejected": True, "parallelTwoAccounts": True,
            "revokedOldAccessFails": True, "otherAccountStillWorks": True,
            "browserTraversalDownloadVerify": True, "browserWrongIdentityRejected": True,
            "browserRevokedOldAccessFails": True, "browserOtherTaskStillWorks": True,
        }
        g2_evidence = write_evidence(evidence_dir, "web-g2.json", {
            "ok": True, "gate": "G2",
            "downloads": {"phone": phone_download, "tablet": tablet_download, "parallelA": result_a, "parallelB": result_b, "afterRevoke": after_revoke},
            "verify": {"expected": verified, "mismatch": wrong},
            "rejections": {"traversal": traversal, "absolute": absolute, "symlink": symlink,
                           "traversalDownload": traversal_download, "symlinkDownload": symlink_download,
                           "destinationEscape": dest_escape, "receiveSymlinkParent": parent, "receiveSymlinkFile": file_error},
            "revocation": {"revoke": revoke, "list": client_a.err("GET", "/api/list", params={"task": TASK_PHONE}, allowed=(403,))},
            "integrity": {"phoneSha256": sha(phone_readme), "tabletSha256": sha(tablet_readme),
                          "phoneReceivedSha256": sha(phone_received.read_bytes()), "tabletReceivedSha256": sha(tablet_received.read_bytes())},
            "browserNormal": browser_normal, "browserRevoked": browser_revoked,
            "checks": g2_checks, "workDir": str(work),
            "endpoints": {"gateways": [stack_a["gateway"]["url"], stack_b["gateway"]["url"]], "web": base},
        })
        checks.update({f"G2_{key}": value for key, value in g2_checks.items()})

        # ── G3: build/host entry, runtime inventory and evidence ──────────
        interface_doc = REPO / "selfhost" / "device" / "FILE-WEB.zh-CN.md"
        assert interface_doc.is_file(), interface_doc
        interface_text = interface_doc.read_text("utf-8")
        for marker in ("/api/login", "/tasks", "TASK_CONTEXT_MISMATCH", "Chromium", "只读", "task-ui"):
            assert marker in interface_text, marker
        page_evidence = evidence_dir / "web-page.html"
        page_evidence.write_text(page, encoding="utf-8")
        os.chmod(page_evidence, 0o600)
        host_evidence = evidence_dir / "web-host-page.html"
        host_evidence.write_text(host_page, encoding="utf-8")
        os.chmod(host_evidence, 0o600)
        runtime = {
            "node": subprocess.run([args.node, "--version"], text=True, capture_output=True, check=True).stdout.strip(),
            "upstreamCommit": metadata["upstreamCommit"], "bundles": metadata["outputs"],
            "newDependencies": [],
            "accounts": [{"name": item["name"], "actorId": item["actorId"]} for item in accounts],
            "reused": [
                {"package": "packages/remote-file-service", "license": "Apache-2.0", "use": "FileServiceClient / NDJSON schema v4"},
                {"package": "packages/file-browser-core", "license": "Apache-2.0", "use": "workdir containment, realpath, binary detection"},
                {"package": "packages/device-link", "license": "Apache-2.0", "use": "Device Link transport"},
                {"package": "packages/device-link-protocol", "license": "Apache-2.0", "use": "wire protocol"},
                {"package": "packages/device-link-relay", "license": "Apache-2.0", "use": "loopback relay"},
                {"package": "ws", "license": "MIT", "version": "8.21.1", "use": "relay WebSocket client"},
                {"package": "jose", "license": "MIT", "version": "6.2.3", "use": "device certificates"},
                {"package": "ignore", "license": "MIT", "version": "7.0.5", "use": "upstream ignore rules"},
            ],
            "testHarness": {"browser": browser_normal["page"].get("browser"), "chromium": str(args.chrome),
                            "playwrightCore": str(args.playwright), "profileRoot": str(work / "browser-home")},
            "loopbackOnly": True,
        }
        runtime_path = write_evidence(evidence_dir, "web-runtime-dependencies.json", runtime)
        g3_checks = {"buildIncludesHostAndFileEntries": True, "hostTaskEntry": True,
                     "authenticationBoundary": True, "interfaceDocumentedForTaskUi": True,
                     "runtimeDependenciesListed": True}
        g3_evidence = write_evidence(evidence_dir, "web-g3.json", {
            "ok": True, "gate": "G3",
            "page": {"status": page_status, "snapshot": str(page_evidence), "hostSnapshot": str(host_evidence)},
            "interface": {"path": str(interface_doc), "hostEntry": "/tasks", "login": "/api/login",
                          "taskUiIntegration": "link or embed the loopback Host entry; no task-control mutation"},
            "runtime": runtime, "checks": g3_checks, "workDir": str(work),
            "endpoints": {"gateways": [stack_a["gateway"]["url"], stack_b["gateway"]["url"]], "web": base},
        })
        checks.update({f"G3_{key}": value for key, value in g3_checks.items()})

        for worker in workers.values():
            worker.stop()
            worker.close_log()
        for stack_dir in stack_up:
            down = json.loads(run_checked([args.node, str(PREVIEW), "down", "--work", str(stack_dir)], cwd=REPO, capture_output=True).stdout)
            assert down["stopped"] is True
        stack_up = []

        summary = {
            "ok": True, "module": "N06 authenticated Host task entry: two isolated same-host device workdirs",
            "upstream": metadata["upstreamCommit"], "bundles": metadata["outputs"],
            "accounts": [{"name": item["name"], "actorId": item["actorId"]} for item in accounts],
            "operators": [OPERATOR_A, OPERATOR_B], "targets": [PHONE_ID, TABLET_ID], "tasks": [TASK_PHONE, TASK_TABLET],
            "checks": checks,
            "evidence": {"g1": g1_evidence, "g2": g2_evidence, "g3": g3_evidence,
                         "browserNormal": str(evidence_dir / "web-browser-normal.json"),
                         "browserRevoked": str(evidence_dir / "web-browser-revoked.json"),
                         "taskContext": task_context_evidence, "runtime": runtime_path,
                         "page": str(page_evidence), "hostPage": str(host_evidence)},
            "integrity": {"phoneSha256": sha(phone_readme), "tabletSha256": sha(tablet_readme),
                          "phoneReceivedSha256": sha(phone_received.read_bytes()), "tabletReceivedSha256": sha(tablet_received.read_bytes())},
            "endpoints": {"gateways": [stack_a["gateway"]["url"], stack_b["gateway"]["url"]], "web": base},
            "outboundPolicy": "loopback only; synthetic Linux files; two synthetic accounts; no public port",
            "boundary": "two isolated same-host directories and tasks, not physical cross-machine",
            "workDir": str(work), "evidenceDir": str(evidence_dir),
            "startedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started_at)),
            "finishedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        summary_path = write_evidence(evidence_dir, "web-summary.json", summary)
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        print(f"EVIDENCE {summary_path}")
        return 0
    finally:
        if adapter and adapter.poll() is None:
            try:
                os.killpg(adapter.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                adapter.wait(10)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(adapter.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                adapter.wait(5)
        if adapter_log:
            adapter_log.close()
        for worker in workers.values():
            try:
                worker.stop()
                worker.close_log()
            except Exception:
                try:
                    worker.kill()
                except Exception:
                    pass
        for stack_dir in stack_up:
            try:
                run_checked([args.node, str(PREVIEW), "down", "--work", str(stack_dir)], cwd=REPO, capture_output=True)
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
