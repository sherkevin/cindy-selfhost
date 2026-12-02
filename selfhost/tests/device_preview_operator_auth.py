"""Operator authorization-state and recovery smoke for the read-only file CLI.

Extends the N06 operator workflow with the account-authorization lifecycle:
approved devices, an unfinished pairing, invalid controller credentials, missing
controller authorization configuration, an unavailable account service, and
recovery while another approved target stays usable.

Synthetic files, loopback only, temporary account.  The CLI must never treat a
relay member as account-approved when the authoritative account directory cannot
be read.

Run:

  /path/to/venv/bin/python selfhost/tests/device_preview_operator_auth.py \
    --upstream /path/.../cindy \
    --deps /path/.../node_modules \
    --work /path/on/data3/device-operator-auth-run
"""
import argparse
import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from device_preview_workers import PREVIEW, REPO, Worker, assert_loopback, run_checked, wait_http, write_private

OPERATOR_ID = "auth-operator"
PHONE_ID = "auth-phone"
TABLET_ID = "auth-tablet"
PENDING_ID = "auth-pending"
OTHER_ACCOUNT_ID = "auth-second-account"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def cli(work, *args, timeout=180):
    command = [os.environ.get("AINDY_NODE") or shutil.which("node") or "node",
               str(PREVIEW), "file", *args, "--work", str(work), "--json"]
    result = subprocess.run(command, cwd=REPO, text=True, capture_output=True, timeout=timeout)
    payload = None
    if result.stdout.strip():
        try:
            payload = json.loads(result.stdout)
        except ValueError:
            payload = None
    return result.returncode, payload, result


def cli_ok(work, *args, timeout=180):
    code, payload, result = cli(work, *args, timeout=timeout)
    assert code == 0, f"expected CLI success: {payload or result.stderr}"
    assert payload and payload.get("ok") is True, payload
    return payload


def write_evidence(work, name, payload):
    path = work / "evidence" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    return str(path)


def wait_ready(worker, mark):
    fs_ready, _ = worker.wait("file-service-ready", after=mark, timeout=60)
    assert fs_ready["originalRpc"] is True, fs_ready
    worker.wait("worker-ready", after=mark, timeout=60)
    return fs_ready


def wait_port_closed(port, deadline=15.0):
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                time.sleep(0.1)
        except OSError:
            return
    raise AssertionError(f"chat port {port} did not close")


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
        raise SystemExit(f"--work must be a new directory; existing data is preserved: {work}")
    work.mkdir(parents=True, mode=0o700)
    logs = work / "logs"
    logs.mkdir(mode=0o700)
    (work / "evidence").mkdir(mode=0o700)
    dist = work / "dist"
    files = work / "files"
    workers = {}
    checks = {}
    stack_up = False
    other_work = work / "second-account-stack"
    other_up = False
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

        up = run_checked([
            args.node, str(PREVIEW), "up", "--work", str(work),
            "--python", args.python, "--accounts", "Alpha Owner",
        ], cwd=REPO, capture_output=True)
        stack = json.loads(up.stdout)
        stack_up = True
        assert stack["loopbackOnly"] is True
        assert_loopback(stack["gateway"]["url"])
        accounts = json.loads((work / "accounts.json").read_text("utf-8"))
        token_path = work / "alpha.token"
        run_checked([
            args.node, str(PREVIEW), "token", "--work", str(work),
            "--account", "0", "--out", str(token_path),
        ], cwd=REPO, capture_output=True)
        valid_token = token_path.read_text("utf-8")
        # Each normal preview has a separate relay port. Reuse the candidate build.
        other_work.mkdir(mode=0o700)
        (other_work / "dist").symlink_to(dist, target_is_directory=True)
        other_stack = json.loads(run_checked([
            args.node, str(PREVIEW), "up", "--work", str(other_work),
            "--python", args.python, "--accounts", "Beta Owner",
        ], cwd=REPO, capture_output=True).stdout)
        other_up = True
        assert other_stack["loopbackOnly"] is True
        assert_loopback(other_stack["gateway"]["url"])
        other_token = other_work / "beta.token"
        run_checked([
            args.node, str(PREVIEW), "token", "--work", str(other_work),
            "--account", "0", "--out", str(other_token),
        ], cwd=REPO, capture_output=True)

        operator_dir = files / "operator"
        phone = files / "phone"
        tablet = files / "tablet"
        pending_dir = files / "pending"
        for directory in (operator_dir, phone, tablet, pending_dir):
            directory.mkdir(parents=True)
        (operator_dir / "received").mkdir()
        (phone / "notes").mkdir()
        (tablet / "notes").mkdir()
        (pending_dir / "notes").mkdir()
        phone_file = b"synthetic phone after authorization\n"
        tablet_file = b"synthetic tablet remains authorized\n"
        pending_file = b"synthetic pending file\n"
        (phone / "notes" / "readme.txt").write_bytes(phone_file)
        (tablet / "notes" / "readme.txt").write_bytes(tablet_file)
        (pending_dir / "notes" / "readme.txt").write_bytes(pending_file)
        checks["syntheticFixtures"] = True

        (work / "workers").mkdir(mode=0o700)
        for device_id, workdir, receive in (
            (OPERATOR_ID, operator_dir, operator_dir / "received"),
            (PHONE_ID, phone, phone / "received"),
            (TABLET_ID, tablet, tablet / "received"),
            (PENDING_ID, pending_dir, pending_dir / "received"),
            (OTHER_ACCOUNT_ID, files / "beta", files / "beta" / "received"),
        ):
            config_path = work / "workers" / f"{device_id}.json"
            write_private(config_path, {
                "gatewayUrl": (other_stack if device_id == OTHER_ACCOUNT_ID else stack)["gateway"]["url"],
                "tokenFile": str(other_token if device_id == OTHER_ACCOUNT_ID else token_path),
                "deviceId": device_id,
                "deviceName": f"Auth {device_id}",
                "platform": "linux",
                "stateDir": str(work / "workers" / device_id),
                "fileService": {
                    "workdir": str(workdir),
                    "receiveDir": str(receive),
                    "maxPreviewBytes": 1000,
                    "maxTransferBytes": 4 * 1024 * 1024,
                    "chunkBytes": 4096,
                    "originalRpc": True,
                    "rpcIdleMs": 10000,
                },
            })
            workers[device_id] = Worker(device_id, Path(args.node), dist / "worker.mjs", config_path, logs)

        marks = {name: worker.start().mark() for name, worker in workers.items()}
        for name, worker in workers.items():
            event, _ = worker.wait("pending", after=marks[name], timeout=60)
            assert event["deviceId"] == name
        for name in (OPERATOR_ID, PHONE_ID, TABLET_ID):
            run_checked([
                args.node, str(PREVIEW), "approve", "--work", str(work),
                "--device", name, "--account", "0",
            ], cwd=REPO, capture_output=True)
        for name in (OPERATOR_ID, PHONE_ID, TABLET_ID):
            wait_ready(workers[name], marks[name])
        checks["approvedDevices"] = True

        # The CLI reuses the operator's stored identity; stop its daemon so the two
        # do not replace each other's Device Link connection.
        workers[OPERATOR_ID].stop()
        workers[OPERATOR_ID].close_log()
        del workers[OPERATOR_ID]

        # Pending worker remains unapproved and must be reported with its real state.
        targets_pending = cli_ok(work, "targets", "--controller", OPERATOR_ID)
        row_by_id = {row["deviceId"]: row for row in targets_pending["targets"]}
        assert row_by_id[PHONE_ID]["authorization"] == "active"
        assert row_by_id[TABLET_ID]["authorization"] == "active"
        assert row_by_id[PENDING_ID]["authorization"] == "pending"
        assert row_by_id[PENDING_ID]["usable"] is False
        assert targets_pending["authorizationSource"] == "account"
        assert targets_pending["relayFallback"] is False
        write_evidence(work, "targets-pending.json", targets_pending)

        code, pending_payload, result = cli(work, "list", "--controller", OPERATOR_ID, "--to", PENDING_ID)
        assert code != 0 and pending_payload["code"] == "TARGET_NOT_AUTHORIZED", pending_payload or result.stderr
        assert pending_payload["authorization"] == "pending"
        assert "approve" in pending_payload["guidance"]
        write_evidence(work, "list-pending-denied.json", pending_payload)
        checks["unfinishedPairingReported"] = True
        checks["unfinishedPairingDenied"] = True

        normal = cli_ok(work, "list", "--controller", OPERATOR_ID, "--to", PHONE_ID, "--path", "notes")
        assert any(entry["relPath"] == "notes/readme.txt" for entry in normal["entries"])
        checks["approvedTargetWorks"] = True

        # Invalid controller token: auth failure must not become relay fallback.
        token_path.write_text("synthetic-invalid-token\n", encoding="utf-8")
        os.chmod(token_path, 0o600)
        code, invalid_payload, _ = cli(work, "targets", "--controller", OPERATOR_ID)
        assert code != 0 and invalid_payload["code"] == "AUTHORIZATION_REJECTED", invalid_payload
        assert invalid_payload["relayFallback"] is False
        assert invalid_payload["guidance"]
        write_evidence(work, "auth-rejected.json", invalid_payload)
        token_path.write_text(valid_token, encoding="utf-8")
        os.chmod(token_path, 0o600)
        assert cli_ok(work, "targets", "--controller", OPERATOR_ID)["authorizationSource"] == "account"
        checks["authRejectedNoRelayFallback"] = True
        checks["authRecovered"] = True

        # A second valid synthetic account has its own relay. Mixing its token with
        # the first account's operator configuration must stop before displaying targets.
        other_config = work / "workers" / "other-account.json"
        mixed = json.loads((work / "workers" / f"{OPERATOR_ID}.json").read_text())
        mixed["gatewayUrl"] = other_stack["gateway"]["url"]
        mixed["tokenFile"] = str(other_token)
        write_private(other_config, mixed)
        code, mismatch, _ = cli(work, "targets", "--controller", OPERATOR_ID, "--config", str(other_config))
        assert code != 0 and mismatch["code"] == "AUTHORIZATION_ACCOUNT_MISMATCH", mismatch
        assert mismatch["relayFallback"] is False and mismatch["guidance"] and "targets" not in mismatch
        write_evidence(work, "account-mismatch.json", mismatch)
        checks["accountMatchesPairedRelay"] = True

        # Missing authorization config: explicit config error, no relay fallback.
        noauth_config = work / "workers" / "operator-no-auth.json"
        write_private(noauth_config, {
            "deviceId": OPERATOR_ID,
            "stateDir": str(work / "workers" / OPERATOR_ID),
        })
        code, config_payload, _ = cli(work, "targets", "--controller", OPERATOR_ID, "--config", str(noauth_config))
        assert code != 0 and config_payload["code"] == "AUTHORIZATION_CONFIG_MISSING", config_payload
        assert config_payload["relayFallback"] is False
        assert config_payload["guidance"]
        write_evidence(work, "auth-config-missing.json", config_payload)
        checks["configMissingExplicit"] = True

        # Approve the pending device before any gateway restart.
        run_checked([
            args.node, str(PREVIEW), "approve", "--work", str(work),
            "--device", PENDING_ID, "--account", "0",
        ], cwd=REPO, capture_output=True)
        wait_ready(workers[PENDING_ID], marks[PENDING_ID])
        pending_ok = cli_ok(work, "list", "--controller", OPERATOR_ID, "--to", PENDING_ID, "--path", "notes")
        assert any(entry["relPath"] == "notes/readme.txt" for entry in pending_ok["entries"])
        write_evidence(work, "pending-approved.json", pending_ok)
        checks["pendingApprovalRecovered"] = True

        # Account service unavailable: stop chat only; gateway/relay stay up.
        chat_port = stack["chat"]["port"] if "port" in stack["chat"] else int(stack["chat"]["url"].rsplit(":", 1)[1])
        os.kill(stack["chat"]["pid"], signal.SIGTERM)
        wait_port_closed(chat_port)
        code, unavailable_payload, _ = cli(work, "targets", "--controller", OPERATOR_ID)
        assert code != 0 and unavailable_payload["code"] == "ACCOUNT_SERVICE_UNAVAILABLE", unavailable_payload
        assert unavailable_payload["relayFallback"] is False
        assert unavailable_payload["guidance"]
        write_evidence(work, "account-service-unavailable-targets.json", unavailable_payload)
        code, unavailable_list, _ = cli(work, "list", "--controller", OPERATOR_ID, "--to", TABLET_ID)
        assert code != 0 and unavailable_list["code"] == "ACCOUNT_SERVICE_UNAVAILABLE", unavailable_list
        write_evidence(work, "account-service-unavailable-list.json", unavailable_list)
        checks["accountUnavailableNoRelayFallback"] = True

        # Restart the stack through the public preview command and wait for recovery.
        restarted = json.loads(run_checked([
            args.node, str(PREVIEW), "up", "--work", str(work), "--python", args.python,
        ], cwd=REPO, capture_output=True).stdout)
        stack = restarted
        deadline = time.monotonic() + 60
        recovered = None
        while time.monotonic() < deadline:
            code, payload, _ = cli(work, "targets", "--controller", OPERATOR_ID)
            if code == 0 and payload:
                rows = {row["deviceId"]: row for row in payload["targets"]}
                if rows.get(PHONE_ID, {}).get("usable") and rows.get(TABLET_ID, {}).get("usable"):
                    recovered = payload
                    break
            time.sleep(0.25)
        assert recovered, "approved targets did not recover after stack restart"
        write_evidence(work, "account-service-recovered.json", recovered)
        checks["accountServiceRecovered"] = True

        tablet_list = cli_ok(work, "list", "--controller", OPERATOR_ID, "--to", TABLET_ID, "--path", "notes")
        assert any(entry["relPath"] == "notes/readme.txt" for entry in tablet_list["entries"])
        tablet_download = cli_ok(work, "download", "--controller", OPERATOR_ID, "--to", TABLET_ID,
                                 "--path", "notes/readme.txt", "--dest", "tablet/readme.txt")
        assert (operator_dir / "received" / "tablet" / "readme.txt").read_bytes() == tablet_file
        assert tablet_download["sha256"] == sha(tablet_file)
        checks["otherApprovedTargetAfterRecovery"] = True

        for worker in workers.values():
            worker.stop()
            worker.close_log()
        down = json.loads(run_checked([
            args.node, str(PREVIEW), "down", "--work", str(work),
        ], cwd=REPO, capture_output=True).stdout)
        stack_up = False
        assert down["stopped"] is True

        evidence = {
            "ok": True,
            "upstream": metadata["upstreamCommit"],
            "bundles": metadata["outputs"],
            "accounts": [{"name": item["name"], "actorId": item["actorId"]} for item in accounts],
            "operator": OPERATOR_ID,
            "devices": {
                "approved": [PHONE_ID, TABLET_ID],
                "pending": PENDING_ID,
            },
            "checks": checks,
            "authorizationSources": {
                "accountRequired": True,
                "relayFallback": False,
                "targetsSource": "account",
            },
            "errorCodes": {
                "pending": pending_payload["code"],
                "rejected": invalid_payload["code"],
                "configMissing": config_payload["code"],
                "accountUnavailableTargets": unavailable_payload["code"],
                "accountUnavailableList": unavailable_list["code"],
            },
            "recovery": {
                "pendingApproved": True,
                "accountServiceRestartedVia": "preview.mjs up",
                "tabletUsableAfterRecovery": True,
            },
            "integrity": {
                "tabletFileSha256": sha(tablet_file),
                "downloadMode": tablet_download["integrity"]["mode"],
            },
            "endpoints": {"gateway": stack["gateway"]["url"], "chat": stack["chat"]["url"]},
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
        for stack_dir, started in ((work, stack_up), (other_work, other_up)):
            if not started:
                continue
            try:
                run_checked([args.node, str(PREVIEW), "down", "--work", str(stack_dir)],
                            cwd=REPO, capture_output=True)
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
