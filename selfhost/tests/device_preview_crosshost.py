"""Two approved devices: deployment, both relays, disconnect, restart and revoke.

One self-hosted account, two synthetic device workers (plus a separate operator
identity for the read-only file CLI).  Both devices only connect outward to the
local gateway/relays.  The journey verifies account relay identity vs each
paired device state, Device Link messages and Agent-Net encrypted datagrams in
both directions, one device going offline, worker and service restart with the
same identity, revocation, and another authorized endpoint continuing.

Run:

  /path/to/venv/bin/python selfhost/tests/device_preview_crosshost.py \
    --upstream /path/.../cindy \
    --deps /path/.../node_modules \
    --work /path/on/data3/device-crosshost-run
"""
import argparse
import hashlib
import json
import os
import shutil
import ssl
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from device_preview_workers import PREVIEW, REPO, Worker, assert_loopback, run_checked, write_private

A_ID = "cross-alpha"
B_ID = "cross-beta"
OPERATOR_ID = "cross-operator"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def http_json(url, token=None, cafile=None):
    request = urllib.request.Request(url)
    if token:
        request.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(request, timeout=10, context=ssl.create_default_context(cafile=cafile)) as response:
        return json.loads(response.read())


def file_cli(work, *args, timeout=180):
    result = subprocess.run(
        [os.environ.get("AINDY_NODE") or shutil.which("node") or "node",
         str(PREVIEW), "file", *args, "--work", str(work), "--json"],
        cwd=REPO, text=True, capture_output=True, timeout=timeout,
    )
    payload = json.loads(result.stdout) if result.stdout.strip() else None
    return result.returncode, payload


def file_cli_ok(work, *args, timeout=180):
    code, payload = file_cli(work, *args, timeout=timeout)
    assert code == 0 and payload and payload.get("ok"), payload
    return payload


def write_evidence(work, name, payload):
    path = work / "evidence" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    return str(path)


def wait_ready(worker, mark):
    fs_ready, _ = worker.wait("file-service-ready", after=mark, timeout=60)
    assert fs_ready["originalRpc"] is True
    worker.wait("worker-ready", after=mark, timeout=60)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", type=Path, required=True)
    parser.add_argument("--deps", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--node", default=shutil.which("node") or "node")
    parser.add_argument("--python", default=sys.executable)
    args = parser.parse_args()
    os.environ["AINDY_NODE"] = args.node

    work = args.work.resolve()
    if work.exists():
        parser.error("--work must be a new directory; existing data is preserved")
    work.mkdir(parents=True, mode=0o700)
    os.umask(0o077)
    logs = work / "logs"
    logs.mkdir(mode=0o700)
    (work / "evidence").mkdir(mode=0o700)
    dist = work / "dist"
    files = work / "files"
    workers = {}
    checks = {}
    stack_up = False
    proxy = None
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

        cert = work / "test.crt"
        run_checked(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                     "-subj", "/CN=Aindy test proxy", "-addext", "subjectAltName=IP:127.0.0.1",
                     "-keyout", str(work / "test.key"), "-out", str(cert)], capture_output=True)
        os.environ["NODE_EXTRA_CA_CERTS"] = str(cert)
        proxy = subprocess.Popen([args.node, str(REPO / "selfhost/tests/device_preview_tls_proxy.mjs"), str(work)],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        origins = json.loads(proxy.stdout.readline())
        write_private(work / "relay-endpoints.json", {key: origins[key] for key in ("relay", "agentNet")})

        up = run_checked([
            args.node, str(PREVIEW), "up", "--work", str(work),
            "--python", args.python, "--accounts", "Alpha Owner",
        ], cwd=REPO, capture_output=True)
        stack = json.loads(up.stdout)
        stack_up = True
        assert stack["loopbackOnly"] is True
        assert_loopback(stack["gateway"]["url"])
        accounts = json.loads((work / "accounts.json").read_text("utf-8"))
        token = accounts[0]["token"]
        # Create synthetic device-scoped sessions through the same local store issuer
        # used by email login. Mail delivery and user sign-in are separate tests.
        run_checked([args.python, str(REPO / "selfhost/chat/server.py"), "--db", str(work / "preview.sqlite"),
                     "bind-email", accounts[0]["actorId"], "owner@example.invalid"], capture_output=True)
        sys.path.insert(0, str(REPO / "selfhost" / "chat"))
        from store import Store, uid
        from auth import REFRESH_SECONDS

        store = Store(str(work / "preview.sqlite"))
        try:
            now = int(store.auth.clock())
            for device_id in (A_ID, B_ID, OPERATOR_ID):
                access = store.auth.issue(uid(), accounts[0]["actorId"], device_id, now, now + REFRESH_SECONDS,
                                          client="desktop", method="email")["accessToken"]
                (work / f"{device_id}.token").write_text(access, encoding="utf-8")
        finally:
            store.db.close()
        checks["distinctDeviceLoginSessions"] = True

        for name in (A_ID, B_ID, OPERATOR_ID):
            (files / name / "notes").mkdir(parents=True)
            (files / name / "received").mkdir()
        readme_a = b"cross-host alpha visible file\n"
        readme_b = b"cross-host beta visible file\n"
        (files / A_ID / "notes" / "readme.txt").write_bytes(readme_a)
        (files / B_ID / "notes" / "readme.txt").write_bytes(readme_b)
        readme_a_sha = sha(readme_a)
        checks["syntheticFixtures"] = True

        (work / "workers").mkdir(mode=0o700)
        for device_id in (A_ID, B_ID, OPERATOR_ID):
            config_path = work / "workers" / f"{device_id}.json"
            write_private(config_path, {
                "gatewayUrl": origins["gateway"],
                "tokenFile": str(work / f"{device_id}.token"),
                "deviceId": device_id,
                "deviceName": f"Cross {device_id}",
                "platform": "linux",
                "stateDir": str(work / "workers" / device_id),
                "fileService": {
                    "workdir": str(files / device_id),
                    "receiveDir": str(files / device_id / "received"),
                    "maxPreviewBytes": 1000,
                    "maxTransferBytes": 4 * 1024 * 1024,
                    "chunkBytes": 4096,
                    "originalRpc": True,
                    "rpcIdleMs": 10000,
                },
            })
            workers[device_id] = Worker(device_id, Path(args.node), dist / "worker.mjs", config_path, logs)

        marks = {name: worker.mark() for name, worker in workers.items()}
        for worker in workers.values():
            worker.start()
        for name, worker in workers.items():
            event, _ = worker.wait("pending", after=marks[name], timeout=60)
            assert event["deviceId"] == name
        for name in workers:
            run_checked([
                args.node, str(PREVIEW), "approve", "--work", str(work),
                "--device", name, "--account", "0",
            ], cwd=REPO, capture_output=True)
        for name, worker in workers.items():
            wait_ready(worker, marks[name])
        checks["twoApprovedDevices"] = True

        # Account relay identity must match each paired device state and the operator CLI.
        account = http_json(origins["gateway"] + "/v1/device/account", token, str(cert))["account"]
        assert account["relay"]["baseUrl"] == origins["relay"]
        assert account["agentNet"]["baseUrl"] == origins["agentNet"]
        identity_rows = []
        for device_id in (A_ID, B_ID, OPERATOR_ID):
            state = json.loads((work / "workers" / device_id / "worker-state.json").read_text("utf-8"))
            same = (state["relay"]["relayId"] == account["relay"]["relayId"]
                    and state["relay"]["ownerPublicKey"] == account["relay"]["ownerPublicKey"])
            assert same, device_id
            assert state["relay"]["baseUrl"] == origins["relay"]
            for key in ("networkId", "rootPublicKey", "baseUrl"):
                assert state["agentNet"][key] == account["agentNet"][key], device_id
            identity_rows.append({
                "deviceId": device_id,
                "relayId": state["relay"]["relayId"],
                "ownerPublicKey": state["relay"]["ownerPublicKey"],
                "baseUrl": state["relay"]["baseUrl"],
                "agentNet": {key: state["agentNet"][key] for key in ("networkId", "rootPublicKey", "baseUrl")},
                "matchesAccount": True,
            })
        checks["accountRelayIdentityMatchesPairedDevices"] = True

        workers[OPERATOR_ID].stop()
        workers[OPERATOR_ID].close_log()
        del workers[OPERATOR_ID]
        identity_cli = file_cli_ok(work, "identity", "--controller", OPERATOR_ID)
        assert identity_cli["matches"] is True and identity_cli["authorization"] == "active"
        assert identity_cli["paired"]["agentNet"] == identity_cli["account"]["agentNet"]
        write_evidence(work, "identity.json", {"account": account, "devices": identity_rows, "operatorCli": identity_cli})
        checks["operatorIdentityCrossCheck"] = True

        a = workers[A_ID]
        b = workers[B_ID]

        # Both relays, both directions.
        mark = b.mark()
        a.send({"type": "send", "to": B_ID, "text": "device-link A to B", "id": "dl-a-b"})
        event, _ = b.wait("received", after=mark, match=lambda e: e.get("id") == "dl-a-b", timeout=20)
        assert event["from"] == A_ID and event["text"] == "device-link A to B"
        mark = a.mark()
        b.send({"type": "send", "to": A_ID, "text": "device-link B to A", "id": "dl-b-a"})
        event, _ = a.wait("received", after=mark, match=lambda e: e.get("id") == "dl-b-a", timeout=20)
        assert event["from"] == B_ID

        mark = b.mark()
        a.send({"type": "send-agent", "to": B_ID, "text": "agent A to B", "id": "an-a-b"})
        event, _ = b.wait("agent-received", after=mark, match=lambda e: e.get("id") == "an-a-b", timeout=20)
        assert event["from"] == A_ID and event["text"] == "agent A to B"
        mark = a.mark()
        b.send({"type": "send-agent", "to": A_ID, "text": "agent B to A", "id": "an-b-a"})
        event, _ = a.wait("agent-received", after=mark, match=lambda e: e.get("id") == "an-b-a", timeout=20)
        assert event["from"] == B_ID
        checks["deviceLinkBothDirections"] = True
        checks["agentNetBothDirections"] = True

        # Disconnect B, verify accurate result, then restart the same identity.
        b.stop()
        b.close_log()
        mark = a.mark()
        a.send({"type": "send", "to": B_ID, "text": "while offline", "id": "dl-offline"})
        error, _ = a.wait("relay-error", after=mark, match=lambda e: e.get("id") == "dl-offline", timeout=20)
        assert error["code"] == "DEVICE_OFFLINE"
        targets = file_cli_ok(work, "targets", "--controller", OPERATOR_ID)
        row = next(row for row in targets["targets"] if row["deviceId"] == B_ID)
        assert row["authorization"] == "active" and row["usable"] is False and row["online"] is False
        still_a = file_cli_ok(work, "list", "--controller", OPERATOR_ID, "--to", A_ID, "--path", "notes")
        assert any(entry["relPath"] == "notes/readme.txt" for entry in still_a["entries"])
        write_evidence(work, "offline-targets.json", targets)
        checks["disconnectAccurate"] = True
        checks["otherEndpointWhileOffline"] = True

        b_config = work / "workers" / f"{B_ID}.json"
        b = Worker(B_ID, Path(args.node), dist / "worker.mjs", b_config, logs)
        workers[B_ID] = b
        roadblock = work / "pause-agent-net"
        roadblock.touch()
        b_mark = b.mark()
        b.start()
        resumed, _ = b.wait("registered", after=b_mark, timeout=30)
        assert resumed.get("resumed") is True
        b.wait("agent-error", after=b_mark, match=lambda event: event.get("code") == "CONNECT_FAILED", timeout=30)
        wait_ready(b, b_mark)
        b.send({"type": "status"})
        event, _ = b.wait("status", after=b_mark, timeout=15)
        assert event["relay"] is True and event["agentNet"] is False
        roadblock.unlink()
        b.wait("ready", after=b_mark, match=lambda event: event.get("channel") == "agent-net", timeout=45)
        mark = a.mark()
        b.send({"type": "send-agent", "to": A_ID, "text": "late agent link", "id": "an-late"})
        event, _ = a.wait("agent-received", after=mark, match=lambda e: e.get("id") == "an-late", timeout=20)
        assert event["from"] == B_ID and event["text"] == "late agent link"
        checks["lateAgentNetStartupRecovery"] = True
        state_after_restart = json.loads((work / "workers" / B_ID / "worker-state.json").read_text("utf-8"))
        assert state_after_restart["relay"]["relayId"] == account["relay"]["relayId"]
        mark = b.mark()
        a.send({"type": "send", "to": B_ID, "text": "after worker restart", "id": "dl-restart"})
        event, _ = b.wait("received", after=mark, match=lambda e: e.get("id") == "dl-restart", timeout=20)
        assert event["text"] == "after worker restart"
        checks["workerRestartIdentityRetained"] = True

        # Service restart: each worker reconnects its two channels independently.
        marks = {name: worker.mark() for name, worker in workers.items()}
        run_checked([args.node, str(PREVIEW), "down", "--work", str(work)], cwd=REPO, capture_output=True)
        stack_up = False
        a.wait("closed", after=marks[A_ID], match=lambda event: event.get("channel") == "agent-net", timeout=30)
        a.send({"type": "status"})
        event, _ = a.wait("status", after=marks[A_ID], timeout=15)
        assert event["agentNet"] is False
        a.send({"type": "send-agent", "to": B_ID, "text": "stack stopped", "id": "an-stopped"})
        event, _ = a.wait("error", after=marks[A_ID], match=lambda e: e.get("id") == "an-stopped", timeout=15)
        assert event["code"] == "AGENT_NOT_CONNECTED"
        checks["agentNetDisconnectAccurate"] = True
        restarted = json.loads(run_checked([
            args.node, str(PREVIEW), "up", "--work", str(work), "--python", args.python,
        ], cwd=REPO, capture_output=True).stdout)
        stack_up = True
        stack = restarted
        for name, worker in workers.items():
            for channel in ("device-link", "agent-net"):
                worker.wait("ready", after=marks[name], match=lambda event: event.get("channel") == channel, timeout=60)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            code, payload = file_cli(work, "targets", "--controller", OPERATOR_ID)
            if code == 0 and payload:
                rows = {row["deviceId"]: row for row in payload["targets"]}
                if rows.get(A_ID, {}).get("usable") and rows.get(B_ID, {}).get("usable"):
                    break
            time.sleep(0.25)
        else:
            raise AssertionError("devices did not recover after stack restart")
        mark = b.mark()
        a.send({"type": "send", "to": B_ID, "text": "after stack restart", "id": "dl-stack"})
        event, _ = b.wait("received", after=mark, match=lambda e: e.get("id") == "dl-stack", timeout=20)
        assert event["text"] == "after stack restart"
        mark = b.mark()
        a.send({"type": "send-agent", "to": B_ID, "text": "agent after stack restart", "id": "an-stack"})
        event, _ = b.wait("agent-received", after=mark, match=lambda e: e.get("id") == "an-stack", timeout=20)
        assert event["from"] == A_ID
        mark = a.mark()
        b.send({"type": "send", "to": A_ID, "text": "back after stack restart", "id": "dl-stack-back"})
        event, _ = a.wait("received", after=mark, match=lambda e: e.get("id") == "dl-stack-back", timeout=20)
        assert event["from"] == B_ID and event["text"] == "back after stack restart"
        mark = a.mark()
        b.send({"type": "send-agent", "to": A_ID, "text": "agent back after restart", "id": "an-stack-back"})
        event, _ = a.wait("agent-received", after=mark, match=lambda e: e.get("id") == "an-stack-back", timeout=20)
        assert event["from"] == B_ID and event["text"] == "agent back after restart"
        assert file_cli_ok(work, "identity", "--controller", B_ID)["paired"]["agentNet"] == identity_cli["paired"]["agentNet"]
        checks["stackRestartRecovery"] = True
        checks["bothRelaysAfterRestart"] = True

        # Revoke B; the operator's read-only workflow continues with A.
        revocation = run_checked([
            args.node, str(PREVIEW), "revoke", "--work", str(work),
            "--device", B_ID, "--account", "0",
        ], cwd=REPO, capture_output=True)
        revoked = json.loads(revocation.stdout)
        assert revoked["device"]["status"] == "revoked" and revoked["relayRevoked"] and revoked["agentRevoked"]
        event, _ = b.wait("revoked", timeout=20)
        assert event["code"] == 4410
        b.process.wait(10)
        code, result = file_cli(work, "identity", "--controller", B_ID)
        assert code != 0 and result["code"] == "CONTROLLER_NOT_AUTHORIZED", result
        checks["revokedIdentityRejected"] = True
        after_revoke = file_cli_ok(work, "targets", "--controller", OPERATOR_ID)
        assert B_ID not in {row["deviceId"] for row in after_revoke["targets"]}
        download = file_cli_ok(work, "download", "--controller", OPERATOR_ID,
                               "--to", A_ID, "--path", "notes/readme.txt", "--dest", "cross/readme.txt",
                               "--expect-sha256", readme_a_sha)
        received = files / OPERATOR_ID / "received" / "cross" / "readme.txt"
        assert received.read_bytes() == readme_a
        assert download["integrity"]["mode"] == "expected_sha256"
        write_evidence(work, "after-revoke-targets.json", after_revoke)
        checks["revokeRemovesDevice"] = True
        checks["otherAuthorizedEndpointContinues"] = True

        for worker in workers.values():
            worker.stop()
            worker.close_log()
        down = json.loads(run_checked([
            args.node, str(PREVIEW), "down", "--work", str(work),
        ], cwd=REPO, capture_output=True).stdout)
        stack_up = False
        assert down["stopped"] is True

        proxy.stdin.close()
        proxy_counts = json.loads(proxy.stdout.readline())
        assert proxy.wait(10) == 0 and all(proxy_counts[key] > 0 for key in origins)
        checks["threeTlsProxyRoutesUsed"] = True
        evidence = {
            "ok": True,
            "upstream": metadata["upstreamCommit"],
            "bundles": metadata["outputs"],
            "accounts": [{"name": item["name"], "actorId": item["actorId"]} for item in accounts],
            "devices": [A_ID, B_ID],
            "operator": OPERATOR_ID,
            "checks": checks,
            "identity": {
                "actorId": account["actorId"],
                "relayId": account["relay"]["relayId"],
                "ownerPublicKey": account["relay"]["ownerPublicKey"],
                "pairedDevices": identity_rows,
            },
            "business": {
                "deviceLink": ["dl-a-b", "dl-b-a", "dl-restart", "dl-stack", "dl-stack-back"],
                "agentNet": ["an-a-b", "an-b-a", "an-late", "an-stack", "an-stack-back"],
                "fileSha256": readme_a_sha,
            },
            "endpoints": origins,
            "tlsProxyConnections": proxy_counts,
            "outboundPolicy": "loopback only; Linux synthetic files",
            "workDir": str(work),
            "evidenceDir": str(work / "evidence"),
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
        if proxy and proxy.poll() is None:
            proxy.terminate()
            proxy.wait(10)
        if stack_up:
            try:
                run_checked([args.node, str(PREVIEW), "down", "--work", str(work)],
                            cwd=REPO, capture_output=True)
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
