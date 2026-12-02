"""Live isolated smoke for the Aindy self-hosted device gateway.

Runs four real processes with only loopback ports:

  * this repository's selfhost chat service (two distinct accounts, temporary SQLite),
  * the gateway bundled from the pinned upstream Device Link / Agent-Net packages,
  * the two-device smoke driver built next to the gateway.

The smoke proves identity binding, account directory, pairing/authorization, same-account
Device Link routing, encrypted Agent-Net datagrams, reconnect, cross-account denial,
wrong-proof denial and revocation.  No official Cindy endpoint is used; every URL the
driver contacts must be loopback.

Example:

  /path/to/venv/bin/python selfhost/tests/device_preview.py \
    --upstream /path/to/cindy \
    --deps /path/to/node_modules \
    --work /path/on/data3/device-preview-run

`--deps` must provide ws@8.21.1, jose@6.2.3 and esbuild@0.28.1.  They are intentionally
not installed into this repository.
"""
import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_http(url, token=None, deadline=30.0):
    end = time.monotonic() + deadline
    last = None
    while time.monotonic() < end:
        try:
            request = urllib.request.Request(url)
            if token:
                request.add_header("Authorization", "Bearer " + token)
            with urllib.request.urlopen(request, timeout=1.0) as response:
                return response.status
        except urllib.error.HTTPError as error:
            last = error
            if error.code in (401, 404):
                return error.code
        except OSError as error:
            last = error
        time.sleep(0.1)
    raise RuntimeError(f"service did not answer {url}: {last}")


def run_checked(command, **kwargs):
    return subprocess.run(command, check=True, text=True, **kwargs)


def http_json(url, token=None):
    request = urllib.request.Request(url)
    if token:
        request.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(request, timeout=5.0) as response:
        return json.loads(response.read())


class Services:
    def __init__(self, work, logs):
        self.work = work
        self.logs = logs
        self.processes = []

    def start(self, name, command, **kwargs):
        log = (self.logs / f"{name}.log").open("w", encoding="utf-8")
        process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, **kwargs)
        self.processes.append((name, process, log))
        return process

    def stop_named(self, name):
        for index, (running, process, log) in enumerate(self.processes):
            if running != name:
                continue
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(8)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(5)
            log.close()
            del self.processes[index]
            return

    def stop(self):
        for name, process, log in reversed(self.processes):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(8)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(5)
            log.close()
        self.processes.clear()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", type=Path, required=True, help="read-only Cindy v0.1.150 source checkout")
    parser.add_argument("--deps", type=Path, required=True, help="node_modules with ws, jose and esbuild")
    parser.add_argument("--work", type=Path, required=True, help="scratch/evidence directory on local data storage")
    parser.add_argument("--node", default=shutil.which("node") or "node")
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--no-build", action="store_true", help="reuse <work>/dist from an earlier build")
    parser.add_argument("--keep-services", action="store_true", help="leave chat/gateway running for inspection")
    args = parser.parse_args()

    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    logs = work / "logs"
    logs.mkdir(exist_ok=True)
    dist = work / "dist"
    db = work / "chat.sqlite"
    state = work / "gateway-state"

    # A smoke run owns these paths; leaving an old database or relay state would make a
    # second run depend on the first.  Build output and logs are kept for inspection.
    if db.exists():
        db.unlink()
    if state.exists():
        shutil.rmtree(state)

    if not args.no_build:
        build = run_checked([
            args.node, str(REPO / "selfhost" / "device" / "build.mjs"),
            "--upstream", str(args.upstream.resolve()),
            "--deps", str(args.deps.resolve()),
            "--out", str(dist),
        ], cwd=REPO, capture_output=True)
        metadata = json.loads(build.stdout)
        for line in build.stderr.splitlines():
            print("build:", line)
    else:
        metadata = json.loads((dist / "build.json").read_text("utf-8"))

    accounts = []
    for name in ("Alpha Owner", "Beta Owner"):
        result = run_checked([
            args.python, str(REPO / "selfhost" / "chat" / "server.py"),
            "--db", str(db), "init-user", name,
        ], cwd=REPO, capture_output=True)
        created = json.loads(result.stdout)
        accounts.append({"name": name, "actorId": created["actorId"], "token": created["token"]})
    print(f"initialized {len(accounts)} distinct selfhost accounts")

    # A device-bound login session, created through the same `Store.auth.issue` path the
    # email login uses.  It proves the gateway reads the session device from /v1/me rather
    # than trusting whatever device id a caller names.  The address is synthetic and
    # unroutable; nothing is sent to it.
    run_checked([
        args.python, str(REPO / "selfhost" / "chat" / "server.py"),
        "--db", str(db), "bind-email", accounts[0]["actorId"], "alpha-preview@example.invalid",
    ], cwd=REPO, capture_output=True)
    session_probe = (
        "import json, sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "from store import Store, uid\n"
        "from auth import REFRESH_SECONDS\n"
        "store = Store(sys.argv[2])\n"
        "now = int(store.auth.clock())\n"
        "issued = {}\n"
        "for device in sys.argv[4:]:\n"
        "    issued[device] = store.auth.issue(uid(), sys.argv[3], device, now, now + REFRESH_SECONDS,"
        " client='desktop', method='email')['accessToken']\n"
        "print(json.dumps(issued))\n"
    )
    session_devices = ["alpha-owner-pc", "alpha-disc-owner", "alpha-disc-phone"]
    issued_session = run_checked([
        args.python, "-c", session_probe,
        str(REPO / "selfhost" / "chat"), str(db), accounts[0]["actorId"], *session_devices,
    ], cwd=REPO, capture_output=True)
    alpha_sessions = json.loads(issued_session.stdout)
    alpha_session_token = alpha_sessions["alpha-owner-pc"]

    chat_port = free_port()
    gateway_port = free_port()
    services = Services(work, logs)
    try:
        services.start("chat", [
            args.python, str(REPO / "selfhost" / "chat" / "server.py"),
            "--db", str(db), "serve", "--port", str(chat_port),
        ], cwd=REPO)
        wait_http(f"http://127.0.0.1:{chat_port}/v1/me", accounts[0]["token"])

        gateway_config = {
            "chatBaseUrl": f"http://127.0.0.1:{chat_port}",
            "stateDir": str(state),
            "listen": {"host": "127.0.0.1", "port": gateway_port},
            "relay": {"host": "127.0.0.1", "port": 0, "name": "Aindy preview Device Link"},
            "agentNet": {"host": "127.0.0.1", "port": 0, "name": "Aindy preview Agent-Net"},
        }
        gateway_config_path = work / "gateway.config.json"
        gateway_config_path.write_text(json.dumps(gateway_config, indent=2) + "\n", encoding="utf-8")
        os.chmod(gateway_config_path, 0o600)
        services.start("gateway", [
            args.node, str(dist / "gateway.mjs"), "--config", str(gateway_config_path),
        ], cwd=REPO)
        wait_http(f"http://127.0.0.1:{gateway_port}/v1/device/info")

        smoke_config = {
            "gatewayUrl": f"http://127.0.0.1:{gateway_port}",
            "alphaSessionToken": alpha_session_token,
            "alphaSessionDeviceId": "alpha-owner-pc",
            "accounts": [
                {
                    "name": "alpha",
                    "token": accounts[0]["token"],
                    "devices": [
                        {"deviceId": "alpha-owner-pc", "deviceName": "Alpha owner PC", "platform": "linux"},
                        {"deviceId": "alpha-phone", "deviceName": "Alpha phone", "platform": "android"},
                        {"deviceId": "alpha-laptop", "deviceName": "Alpha laptop", "platform": "linux"},
                    ],
                },
                {
                    "name": "beta",
                    "token": accounts[1]["token"],
                    "devices": [
                        {"deviceId": "beta-pc", "deviceName": "Beta PC", "platform": "windows"},
                    ],
                },
            ],
        }
        smoke_config_path = work / "smoke.config.json"
        smoke_config_path.write_text(json.dumps(smoke_config, indent=2) + "\n", encoding="utf-8")
        os.chmod(smoke_config_path, 0o600)
        try:
            smoke = run_checked([
                args.node, str(dist / "smoke.mjs"), "--config", str(smoke_config_path),
            ], cwd=REPO, capture_output=True)
        except subprocess.CalledProcessError as error:
            sys.stderr.write(error.stdout or "")
            sys.stderr.write(error.stderr or "")
            raise
        result = json.loads(smoke.stdout)

        # ── Gateway restart recovery ──────────────────────────────────────
        # Stop only the gateway; the chat service and the on-disk relay state stay.
        # A fresh process must reopen the persisted relays with the same identity and
        # answer the account directory again.
        services.stop_named("gateway")
        services.start("gateway-restart", [
            args.node, str(dist / "gateway.mjs"), "--config", str(gateway_config_path),
        ], cwd=REPO)
        wait_http(f"http://127.0.0.1:{gateway_port}/v1/device/info")
        restarted = http_json(f"http://127.0.0.1:{gateway_port}/v1/device/devices", accounts[0]["token"])
        by_id = {device["deviceId"]: device for device in restarted["devices"]}
        for expected in ("alpha-owner-pc", "alpha-phone"):
            assert by_id[expected]["status"] == "active", f"{expected} did not survive the restart"
        assert "alpha-laptop" not in by_id, "revoked device reappeared after restart"
        relay_info = http_json(restarted["account"]["relay"]["baseUrl"] + "/api/device-link/relay/info")
        assert relay_info["relayId"] == restarted["account"]["relay"]["relayId"]
        agent_info = http_json(restarted["account"]["agentNet"]["baseUrl"] + "/api/agent-net/info")
        assert agent_info["protocolVersion"] == 2

        # ── Fixed v0.1.150 account directory (relay.offers.v1 / relay.join.v1) ──
        # This runs the pinned preference client, directory helpers and join protocol
        # against the restarted gateway and the same selfhost chat service.
        discovery_config = {
            "gatewayUrl": f"http://127.0.0.1:{gateway_port}",
            "chatBaseUrl": f"http://127.0.0.1:{chat_port}",
            "alpha": {
                "accountToken": accounts[0]["token"],
                "ownerToken": alpha_sessions["alpha-disc-owner"],
                "phoneToken": alpha_sessions["alpha-disc-phone"],
                "actorId": accounts[0]["actorId"],
            },
            "beta": {"token": accounts[1]["token"], "actorId": accounts[1]["actorId"]},
        }
        discovery_config_path = work / "discovery.config.json"
        discovery_config_path.write_text(json.dumps(discovery_config, indent=2) + "\n", encoding="utf-8")
        os.chmod(discovery_config_path, 0o600)
        try:
            discovery_run = run_checked([
                args.node, str(dist / "discovery.mjs"), "--config", str(discovery_config_path),
            ], cwd=REPO, capture_output=True)
        except subprocess.CalledProcessError as error:
            sys.stderr.write(error.stdout or "")
            sys.stderr.write(error.stderr or "")
            raise
        discovery = json.loads(discovery_run.stdout)

        # The gateway must not leave account secrets readable by other users.
        state_file = state / "device-state.json"
        assert state_file.is_file(), "gateway did not persist its state"
        assert (state_file.stat().st_mode & 0o077) == 0, "gateway state is not owner-only"
        for account_dir in (state / "accounts").iterdir():
            assert (account_dir.stat().st_mode & 0o077) == 0, f"{account_dir} is not owner-only"

        print(json.dumps({
            "ok": True,
            "upstream": metadata["upstreamCommit"],
            "bundles": metadata["outputs"],
            "accounts": result["accounts"],
            "checks": result["checks"],
            "restartRecovery": True,
            "discovery": discovery,
            "outboundHosts": sorted(set(result["outboundHosts"]) | set(discovery["outboundHosts"])),
            "officialEndpointsContacted": result["officialEndpointsContacted"] and discovery["officialEndpointsContacted"],
            "stateFileMode": oct(state_file.stat().st_mode & 0o777),
            "workDir": str(work),
        }, indent=2, ensure_ascii=False))
        return 0
    finally:
        if not args.keep_services:
            services.stop()
        else:
            print("services left running:", [(name, process.pid) for name, process, _ in services.processes])


if __name__ == "__main__":
    raise SystemExit(main())
