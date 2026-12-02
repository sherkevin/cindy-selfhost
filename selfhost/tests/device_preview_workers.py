"""Two-worker + partner loopback deployment smoke for the device preview.

Starts the independently runnable preview stack through `selfhost/device/preview.mjs`
(auto-created chat accounts, chat service, gateway and both upstream relays on loopback),
then launches three distinct worker processes for one account:

  alpha-partner   the partner/owner-console style process
  alpha-phone     logical device client 1
  alpha-laptop    logical device client 2

All messages travel through the actual local Device Link relay; one Agent-Net
encrypted datagram is also exchanged.  The smoke covers start/stop, worker process
restart with stored credentials, relay stack restart, revocation, cross-account
denial, invalid authentication and loopback-only endpoints.

Run:

  /path/to/venv/bin/python selfhost/tests/device_preview_workers.py \
    --upstream /path/.../cindy \
    --deps /path/.../node_modules \
    --work /path/on/data3/device-workers-run
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PREVIEW = REPO / "selfhost" / "device" / "preview.mjs"


def wait_http(url, token=None, deadline=30.0):
    end = time.monotonic() + deadline
    last = None
    while time.monotonic() < end:
        request = urllib.request.Request(url)
        if token:
            request.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(request, timeout=1.5) as response:
                return response.status
        except urllib.error.HTTPError as error:
            if error.code in (401, 404):
                return error.code
            last = error
        except OSError as error:
            last = error
        time.sleep(0.1)
    raise RuntimeError(f"service did not answer {url}: {last}")


def http_json(url, token=None, method="GET", body=None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method=method)
    if token:
        request.add_header("Authorization", "Bearer " + token)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read())


def run_checked(command, **kwargs):
    return subprocess.run(command, check=True, text=True, **kwargs)


def write_private(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)


class Worker:
    """One worker process with its JSON-lines stdout consumed by a reader thread."""

    def __init__(self, name, node, entry, config_path, log_dir):
        self.name = name
        self.node = node
        self.entry = entry
        self.config_path = config_path
        self.log_dir = log_dir
        self.events = []
        self.condition = threading.Condition()
        self.process = None
        self.stderr = None
        self.reader = None
        self.event_log = log_dir / f"{name}.events.jsonl"

    def start(self):
        self.stderr = (self.log_dir / f"{self.name}.stderr.log").open("a", encoding="utf-8")
        self.process = subprocess.Popen(
            [self.node, str(self.entry), "--config", str(self.config_path)],
            cwd=REPO,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.stderr,
            text=True,
            bufsize=1,
        )
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        return self

    def _read(self):
        evidence = self.event_log.open("a", encoding="utf-8")
        try:
            for line in self.process.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    evidence.write(json.dumps({"type": "unparsed", "line": line}) + "\n")
                    continue
                evidence.write(line + "\n")
                evidence.flush()
                with self.condition:
                    self.events.append(event)
                    self.condition.notify_all()
        finally:
            evidence.close()

    def mark(self):
        with self.condition:
            return len(self.events)

    def wait(self, types, after=0, match=None, timeout=30.0):
        if isinstance(types, str):
            types = {types}
        else:
            types = set(types)
        end = time.monotonic() + timeout
        with self.condition:
            while True:
                for index in range(after, len(self.events)):
                    event = self.events[index]
                    if event.get("type") in types and (match is None or match(event)):
                        return event, index + 1
                remaining = end - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"{self.name}: timed out waiting for {sorted(types)}")
                self.condition.wait(min(remaining, 0.25))

    def send(self, command):
        if not self.process or self.process.poll() is not None:
            raise RuntimeError(f"{self.name}: worker is not running")
        self.process.stdin.write(json.dumps(command) + "\n")
        self.process.stdin.flush()

    def stop(self, timeout=10.0):
        if not self.process or self.process.poll() is not None:
            return self.process.returncode if self.process else None
        try:
            self.send({"type": "stop"})
        except (BrokenPipeError, RuntimeError):
            pass
        try:
            return self.process.wait(timeout)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                return self.process.wait(5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                return self.process.wait(5)

    def kill(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(5)
        if self.stderr:
            self.stderr.close()

    def close_log(self):
        if self.stderr:
            self.stderr.close()


def worker_configs(work, gateway_url, node_entry, token_path):
    (work / "workers").mkdir(mode=0o700)
    workers = {}
    for device_id, device_name, platform in (
        ("alpha-partner", "Alpha partner console", "linux"),
        ("alpha-phone", "Alpha phone", "linux"),
        ("alpha-laptop", "Alpha laptop", "linux"),
    ):
        state_dir = work / "workers" / device_id
        config_path = work / "workers" / f"{device_id}.json"
        write_private(config_path, {
            "gatewayUrl": gateway_url,
            "tokenFile": str(token_path),
            "deviceId": device_id,
            "deviceName": device_name,
            "platform": platform,
            "stateDir": str(state_dir),
        })
        workers[device_id] = Worker(
            device_id,
            Path(node_entry["node"]),
            node_entry["worker"],
            config_path,
            work / "logs",
        )
    return workers


def assert_loopback(url):
    parsed = urllib.parse.urlparse(url)
    assert parsed.hostname in ("127.0.0.1", "::1", "localhost"), f"non-loopback endpoint {url}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", type=Path, required=True)
    parser.add_argument("--deps", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--node", default=shutil.which("node") or "node")
    parser.add_argument("--python", default=sys.executable)
    args = parser.parse_args()

    work = args.work.resolve()
    if work.exists():
        raise SystemExit(f"--work must be a new directory; existing data is preserved: {work}")
    work.mkdir(parents=True, mode=0o700)
    logs = work / "logs"
    logs.mkdir(mode=0o700)
    dist = work / "dist"

    started_at = time.time()
    workers = {}
    stack_up = False
    checks = {}
    try:
        build = run_checked([
            args.node, str(REPO / "selfhost" / "device" / "build.mjs"),
            "--upstream", str(args.upstream.resolve()),
            "--deps", str(args.deps.resolve()),
            "--out", str(dist),
        ], cwd=REPO, capture_output=True)
        metadata = json.loads(build.stdout)
        for line in build.stderr.splitlines():
            print("build:", line)
        for output in metadata["outputs"]:
            assert (dist / output["file"]).is_file()

        up = run_checked([
            args.node, str(PREVIEW), "up", "--work", str(work),
            "--python", args.python, "--accounts", "Alpha Owner,Beta Owner",
        ], cwd=REPO, capture_output=True)
        summary = json.loads(up.stdout)
        stack_up = True
        assert summary["loopbackOnly"] is True
        assert_loopback(summary["chat"]["url"])
        assert_loopback(summary["gateway"]["url"])
        status = json.loads(run_checked([
            args.node, str(PREVIEW), "status", "--work", str(work),
        ], cwd=REPO, capture_output=True).stdout)
        assert status["running"] is True
        checks["stackStartStatus"] = True
        try:
            urllib.request.urlopen(summary["gateway"]["url"] + "/v1/device/devices", timeout=3)
            raise AssertionError("gateway directory answered without a bearer token")
        except urllib.error.HTTPError as error:
            assert error.code == 401
        assert urllib.request.urlopen(summary["gateway"]["url"] + "/v1/device/info", timeout=3).status == 200
        checks["gatewayRequiresAuth"] = True

        accounts = json.loads((work / "accounts.json").read_text("utf-8"))
        assert (work / "accounts.json").stat().st_mode & 0o077 == 0
        assert len({account["actorId"] for account in accounts}) == 2

        token_path = work / "alpha.token"
        token_result = run_checked([
            args.node, str(PREVIEW), "token", "--work", str(work),
            "--account", "0", "--out", str(token_path),
        ], cwd=REPO, capture_output=True)
        assert token_path.stat().st_mode & 0o077 == 0
        assert token_path.read_text("utf-8").strip() == accounts[0]["token"]
        assert accounts[0]["token"] not in token_result.stdout
        checks["tokenFileCommand"] = True

        # ── Three distinct worker processes ─────────────────────────────────
        node_entry = {
            "node": args.node,
            "worker": dist / "worker.mjs",
        }
        workers = worker_configs(work, summary["gateway"]["url"], node_entry, token_path)
        marks = {}
        for name, worker in workers.items():
            marks[name] = worker.start().mark()
        pending = {}
        for name, worker in workers.items():
            event, _ = worker.wait("pending", timeout=45)
            pending[name] = event
            assert event["deviceId"] == name
        assert len(pending) == 3
        checks["threeWorkerProcesses"] = True

        directory = run_checked([
            args.node, str(PREVIEW), "pair", "--work", str(work), "--account", "0",
        ], cwd=REPO, capture_output=True)
        listed = {entry["deviceId"] for entry in json.loads(directory.stdout)["pending"]}
        assert listed == set(workers), f"pair CLI listed {sorted(listed)}"

        for name in workers:
            run_checked([
                args.node, str(PREVIEW), "approve", "--work", str(work),
                "--device", name, "--account", "0",
            ], cwd=REPO, capture_output=True)
        ready_marks = {}
        for name, worker in workers.items():
            event, after = worker.wait("worker-ready", after=marks[name], timeout=45)
            assert "device-link" in event["channels"] and "agent-net" in event["channels"], event
            ready_marks[name] = after
        checks["pairApproveCli"] = True

        # ── Real relay data exchange between distinct processes ─────────────
        partner = workers["alpha-partner"]
        phone = workers["alpha-phone"]
        laptop = workers["alpha-laptop"]

        mark = phone.mark()
        partner.send({"type": "send", "to": "alpha-phone", "text": "partner->phone", "id": "m1"})
        event, _ = phone.wait("received", after=mark, match=lambda e: e.get("id") == "m1", timeout=15)
        assert event["from"] == "alpha-partner" and event["text"] == "partner->phone"

        mark = laptop.mark()
        phone.send({"type": "send", "to": "alpha-laptop", "text": "phone->laptop", "id": "m2"})
        event, _ = laptop.wait("received", after=mark, match=lambda e: e.get("id") == "m2", timeout=15)
        assert event["from"] == "alpha-phone" and event["text"] == "phone->laptop"

        mark = partner.mark()
        laptop.send({"type": "send", "to": "alpha-partner", "text": "laptop->partner", "id": "m3"})
        event, _ = partner.wait("received", after=mark, match=lambda e: e.get("id") == "m3", timeout=15)
        assert event["from"] == "alpha-laptop" and event["text"] == "laptop->partner"
        checks["deviceLinkBothDirections"] = True

        mark = partner.mark()
        phone.send({"type": "send-agent", "to": "alpha-partner", "text": "agent-phone->partner", "id": "a1"})
        event, _ = partner.wait("agent-received", after=mark, match=lambda e: e.get("id") == "a1", timeout=20)
        assert event["from"] == "alpha-phone" and event["text"] == "agent-phone->partner"
        checks["agentNetEncryptedDatagram"] = True

        # ── Stack stop/start: workers reconnect with stored credentials ─────
        down = json.loads(run_checked([
            args.node, str(PREVIEW), "down", "--work", str(work),
        ], cwd=REPO, capture_output=True).stdout)
        assert down["stopped"] is True
        stack_up = False
        status = json.loads(run_checked([
            args.node, str(PREVIEW), "status", "--work", str(work),
        ], cwd=REPO, capture_output=True).stdout)
        assert status["running"] is False
        checks["stackStop"] = True

        marks = {name: worker.mark() for name, worker in workers.items()}
        up_again = json.loads(run_checked([
            args.node, str(PREVIEW), "up", "--work", str(work),
            "--python", args.python,
        ], cwd=REPO, capture_output=True).stdout)
        stack_up = True
        assert up_again["started"] is True
        wait_http(summary["gateway"]["url"] + "/v1/device/info")
        for name, worker in workers.items():
            event, _ = worker.wait("ready", after=marks[name], timeout=30,
                                    match=lambda e: e.get("channel") == "device-link")
            assert event["deviceId"] == name
            # The two channels reconnect independently and either may report first.
            worker.wait("ready", after=marks[name], timeout=30,
                        match=lambda e: e.get("channel") == "agent-net")
        checks["stackRestartReconnect"] = True

        mark = laptop.mark()
        partner.send({"type": "send", "to": "alpha-laptop", "text": "after-stack-restart", "id": "m4"})
        event, _ = laptop.wait("received", after=mark, match=lambda e: e.get("id") == "m4", timeout=15)
        assert event["text"] == "after-stack-restart"
        checks["dataAfterStackRestart"] = True

        # ── Worker process restart: same device, stored credential ──────────
        laptop_config = workers["alpha-laptop"].config_path
        laptop.stop()
        workers["alpha-laptop"].close_log()
        restarted = Worker("alpha-laptop", Path(args.node), dist / "worker.mjs", laptop_config, logs)
        workers["alpha-laptop"] = restarted
        mark = restarted.start().mark()
        resumed, after = restarted.wait("registered", after=mark, timeout=30)
        assert resumed.get("resumed") is True, resumed
        restarted.wait("ready", after=after, timeout=20, match=lambda e: e.get("channel") == "device-link")
        checks["workerProcessRestart"] = True

        mark = restarted.mark()
        partner.send({"type": "send", "to": "alpha-laptop", "text": "after-worker-restart", "id": "m5"})
        event, _ = restarted.wait("received", after=mark, match=lambda e: e.get("id") == "m5", timeout=15)
        assert event["text"] == "after-worker-restart"

        # ── Revocation: open session closes, credential dies, others survive ─
        revoke = json.loads(run_checked([
            args.node, str(PREVIEW), "revoke", "--work", str(work),
            "--device", "alpha-laptop", "--account", "0",
        ], cwd=REPO, capture_output=True).stdout)
        assert revoke["device"]["status"] == "revoked"
        revoked, _ = restarted.wait("revoked", timeout=20)
        assert revoked.get("channel") == "device-link"
        restarted.process.wait(10)
        checks["revokeClosesWorker"] = True

        mark = partner.mark()
        partner.send({"type": "send", "to": "alpha-laptop", "text": "to-revoked", "id": "m6"})
        error, _ = partner.wait("relay-error", after=mark,
                                match=lambda e: e.get("id") == "m6", timeout=15)
        assert error["code"] == "DEVICE_OFFLINE"

        state_file = work / "workers" / "alpha-laptop" / "worker-state.json"
        state = json.loads(state_file.read_text("utf-8"))
        credential = state["relay"]["credential"]
        request = urllib.request.Request(
            state["relay"]["baseUrl"] + "/api/device-link/devices",
            headers={"Authorization": "CindyRelay " + credential},
        )
        try:
            urllib.request.urlopen(request, timeout=5)
            raise AssertionError("revoked credential still worked")
        except urllib.error.HTTPError as error:
            assert error.code == 401, error.code
        checks["revokeInvalidatesCredential"] = True

        mark = phone.mark()
        partner.send({"type": "send", "to": "alpha-phone", "text": "others-still-work", "id": "m7"})
        event, _ = phone.wait("received", after=mark, match=lambda e: e.get("id") == "m7", timeout=15)
        assert event["text"] == "others-still-work"
        checks["othersSurviveRevoke"] = True

        # ── Explicit auth: cross-account approval and invalid token ─────────
        cross = subprocess.run([
            args.node, str(PREVIEW), "approve", "--work", str(work),
            "--device", "alpha-phone", "--account", "1",
        ], cwd=REPO, text=True, capture_output=True)
        assert cross.returncode != 0 and "DEVICE_NOT_REGISTERED" in cross.stderr, (
            f"cross-account approve returned {cross.returncode}: {cross.stderr!r} {cross.stdout!r}")
        checks["crossAccountDenied"] = True

        deny_config = work / "workers" / "invalid-token.json"
        write_private(deny_config, {
            "gatewayUrl": summary["gateway"]["url"],
            "token": "not-a-real-selfhost-token",
            "deviceId": "invalid-token-device",
            "deviceName": "Invalid token device",
            "platform": "linux",
            "stateDir": str(work / "workers" / "invalid-token"),
        })
        denied = subprocess.run([
            args.node, str(dist / "worker.mjs"), "--config", str(deny_config),
        ], cwd=REPO, text=True, capture_output=True, timeout=30)
        assert denied.returncode != 0
        assert "INVALID_TOKEN" in denied.stdout
        checks["invalidTokenRejected"] = True

        # ── Explicit loopback-only endpoint check ───────────────────────────
        for account in accounts:
            assert urllib.parse.urlparse(summary["gateway"]["url"]).hostname == "127.0.0.1"
        for worker in workers.values():
            config = json.loads(worker.config_path.read_text("utf-8"))
            assert_loopback(config["gatewayUrl"])
        for event_file in logs.glob("*.events.jsonl"):
            for url in re.findall(r"https?://[^\s\"\\]+", event_file.read_text("utf-8")):
                assert_loopback(url)
        checks["loopbackOnly"] = True

        # ── Final stop and evidence ─────────────────────────────────────────
        for worker in workers.values():
            worker.stop()
            worker.close_log()
        down = json.loads(run_checked([
            args.node, str(PREVIEW), "down", "--work", str(work),
        ], cwd=REPO, capture_output=True).stdout)
        stack_up = False
        assert down["stopped"] is True
        status = json.loads(run_checked([
            args.node, str(PREVIEW), "status", "--work", str(work),
        ], cwd=REPO, capture_output=True).stdout)
        assert status["running"] is False

        state_file = (work / "workers" / "alpha-phone" / "worker-state.json")
        assert state_file.stat().st_mode & 0o077 == 0, "worker state is not owner-only"

        evidence = {
            "ok": True,
            "upstream": metadata["upstreamCommit"],
            "bundles": metadata["outputs"],
            "accounts": [{"name": account["name"], "actorId": account["actorId"]} for account in accounts],
            "workers": sorted(workers),
            "checks": checks,
            "endpoints": {
                "chat": summary["chat"]["url"],
                "gateway": summary["gateway"]["url"],
            },
            "outboundPolicy": "loopback only",
            "workDir": str(work),
            "logFiles": sorted(str(path.relative_to(work)) for path in logs.iterdir()),
            "startedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started_at)),
            "finishedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        (work / "evidence.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
        os.chmod(work / "evidence.json", 0o600)
        print(json.dumps(evidence, indent=2, ensure_ascii=False))
        return 0
    finally:
        for worker in workers.values():
            try:
                worker.stop()
                worker.close_log()
            except Exception:
                try:
                    worker.kill()
                except Exception:
                    pass
        if stack_up:
            try:
                run_checked([args.node, str(PREVIEW), "down", "--work", str(work)],
                            cwd=REPO, capture_output=True)
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
