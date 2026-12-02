"""Operator-facing read-only device file workflow smoke.

Uses the existing self-hosted pairing/approval stack and the pinned v0.1.150
FileServiceClient through the explicit originalRpc bridge.  The operator device
is approved once, then its daemon is stopped and the unified CLI
(`preview.mjs file ...`) runs with the stored Device Link identity.

Synthetic content only, loopback only.  The test covers two independent approved
targets, list/preview/download/verify, expected-SHA versus local-only evidence,
offline and recovery, revocation with another target still usable, a source
being edited during download, and an interrupted transfer leaving an existing
destination unchanged.

Run:

  /path/to/venv/bin/python selfhost/tests/device_preview_operator.py \
    --upstream /path/.../cindy \
    --deps /path/.../node_modules \
    --work /path/on/data3/device-operator-run
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from device_preview_workers import PREVIEW, REPO, Worker, assert_loopback, run_checked, write_private

OPERATOR_ID = "alpha-operator"
PHONE_ID = "alpha-operator-phone"
TABLET_ID = "alpha-operator-tablet"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def cli(work, *args, timeout=180, check=False):
    command = [os.environ.get("AINDY_NODE") or shutil.which("node") or "node",
               str(PREVIEW), "file", *args, "--work", str(work), "--json"]
    result = subprocess.run(command, cwd=REPO, text=True, capture_output=True, timeout=timeout)
    payload = None
    if result.stdout.strip():
        try:
            payload = json.loads(result.stdout)
        except ValueError:
            payload = None
    if check and result.returncode != 0:
        raise AssertionError(f"file CLI failed: {result.stdout}\n{result.stderr}")
    return result.returncode, payload, result


def cli_ok(work, *args, timeout=180):
    code, payload, result = cli(work, *args, timeout=timeout)
    assert code == 0, f"expected CLI success: {payload or result.stderr}"
    assert payload and payload.get("ok") is True, payload
    return payload


def cli_controller(work, command, *args, timeout=180):
    return cli(work, command, "--controller", OPERATOR_ID, *args, timeout=timeout)


def wait_worker_ready(worker, mark):
    fs_ready, _ = worker.wait("file-service-ready", after=mark, timeout=60)
    assert fs_ready["originalRpc"] is True, fs_ready
    ready, _ = worker.wait("worker-ready", after=mark, timeout=60)
    assert ready["files"] is True
    return fs_ready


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
    dist = work / "dist"
    files = work / "files"
    workers = {}
    checks = {}
    stack_up = False
    appender_stop = threading.Event()
    appender = None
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

        operator_dir = files / "operator"
        phone = files / "phone"
        tablet = files / "tablet"
        for directory in (operator_dir, phone, tablet):
            directory.mkdir(parents=True)
        (operator_dir / "received").mkdir()
        (phone / "notes").mkdir()
        (phone / "data").mkdir()
        (tablet / "notes").mkdir()
        (tablet / "data").mkdir()

        readme = b"operator workflow synthetic phone preview\nsecond line\n"
        tablet_note = b"operator workflow synthetic tablet preview\n"
        unicode_text = ("a" * 11) + ("汉" * 2000)
        phone_payload = bytes((index * 29 + 7) % 256 for index in range(200_000))
        tablet_payload = bytes((index * 31 + 9) % 256 for index in range(300_000))
        changing = bytes((index * 11 + 1) % 256 for index in range(6_000_000))
        huge = bytes((index * 23 + 5) % 256 for index in range(12_000_000))
        (phone / "notes" / "readme.txt").write_bytes(readme)
        (phone / "notes" / "unicode.txt").write_text(unicode_text, encoding="utf-8")
        (phone / "data" / "payload.bin").write_bytes(phone_payload)
        (tablet / "notes" / "readme.txt").write_bytes(tablet_note)
        (tablet / "data" / "payload.bin").write_bytes(tablet_payload)
        (tablet / "data" / "changing.bin").write_bytes(changing)
        (tablet / "data" / "huge.bin").write_bytes(huge)
        phone_payload_sha = sha(phone_payload)
        tablet_payload_sha = sha(tablet_payload)
        checks["syntheticFixtures"] = True

        (work / "workers").mkdir(mode=0o700)
        specs = (
            (OPERATOR_ID, operator_dir, operator_dir / "received"),
            (PHONE_ID, phone, phone / "received"),
            (TABLET_ID, tablet, tablet / "received"),
        )
        for device_id, workdir, receive in specs:
            config_path = work / "workers" / f"{device_id}.json"
            write_private(config_path, {
                "gatewayUrl": stack["gateway"]["url"],
                "tokenFile": str(token_path),
                "deviceId": device_id,
                "deviceName": f"Operator {device_id}",
                "platform": "linux",
                "stateDir": str(work / "workers" / device_id),
                "fileService": {
                    "workdir": str(workdir),
                    "receiveDir": str(receive),
                    "maxPreviewBytes": 1000,
                    "maxTransferBytes": 16 * 1024 * 1024,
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
        listed = json.loads(run_checked([
            args.node, str(PREVIEW), "pair", "--work", str(work), "--account", "0",
        ], cwd=REPO, capture_output=True).stdout)["pending"]
        assert {entry["deviceId"] for entry in listed} == set(workers)
        for name in workers:
            run_checked([
                args.node, str(PREVIEW), "approve", "--work", str(work),
                "--device", name, "--account", "0",
            ], cwd=REPO, capture_output=True)
        for name, worker in workers.items():
            wait_worker_ready(worker, marks[name])
        checks["approvedOperatorAndTargets"] = True

        # The operator daemon stops; the CLI reuses its approved Device Link identity.
        workers[OPERATOR_ID].stop()
        workers[OPERATOR_ID].close_log()
        del workers[OPERATOR_ID]

        targets = cli_ok(work, "targets", "--controller", OPERATOR_ID)
        ids = {row["deviceId"] for row in targets["targets"]}
        assert ids == {PHONE_ID, TABLET_ID}, ids
        assert all(row["online"] for row in targets["targets"])
        checks["targetSelection"] = True

        phone_list = cli_ok(work, "list", "--controller", OPERATOR_ID, "--to", PHONE_ID, "--path", ".")
        assert {"notes", "data"} <= {entry["relPath"] for entry in phone_list["entries"]}
        tablet_list = cli_ok(work, "list", "--controller", OPERATOR_ID, "--to", TABLET_ID, "--path", "notes")
        assert any(entry["relPath"] == "notes/readme.txt" for entry in tablet_list["entries"])
        checks["twoTargetsList"] = True

        preview = cli_ok(work, "preview", "--controller", OPERATOR_ID, "--to", PHONE_ID, "--path", "notes/readme.txt")
        assert preview["content"] == readme.decode()
        assert preview["integrity"]["mode"] == "preview_local_hash_only"
        assert preview["integrity"]["localSha256"] == sha(readme)
        unicode_preview = cli_ok(work, "preview", "--controller", OPERATOR_ID, "--to", PHONE_ID, "--path", "notes/unicode.txt")
        assert len(unicode_preview["content"].encode("utf-8")) <= 1000
        assert "�" not in unicode_preview["content"]
        assert unicode_preview["truncated"] is True
        checks["previewAndUnicode"] = True

        phone_download = cli_ok(work, "download", "--controller", OPERATOR_ID, "--to", PHONE_ID,
                                "--path", "data/payload.bin", "--dest", "phone/payload.bin",
                                "--expect-sha256", phone_payload_sha)
        phone_file = operator_dir / "received" / "phone" / "payload.bin"
        assert phone_file.read_bytes() == phone_payload
        assert phone_download["integrity"]["mode"] == "expected_sha256"
        assert phone_download["integrity"]["expectedSha256"] == phone_payload_sha
        assert phone_download["source"]["metadataStableDuringRead"] is True
        assert phone_download["source"]["snapshotGuarantee"] is False
        tablet_download = cli_ok(work, "download", "--controller", OPERATOR_ID, "--to", TABLET_ID,
                                 "--path", "data/payload.bin", "--dest", "tablet/payload.bin")
        tablet_file = operator_dir / "received" / "tablet" / "payload.bin"
        assert tablet_file.read_bytes() == tablet_payload
        assert tablet_download["sha256"] == tablet_payload_sha
        assert tablet_download["integrity"]["mode"] == "local_only"
        checks["twoTargetsDownload"] = True
        checks["expectedShaEvidence"] = True
        checks["localOnlyEvidence"] = True

        verified = cli(work, "verify", "--path", str(phone_file), "--expect-sha256", phone_payload_sha, "--json")
        assert verified[0] == 0 and verified[1]["integrity"]["mode"] == "expected_sha256"
        wrong = cli(work, "verify", "--path", str(phone_file), "--expect-sha256", "0" * 64, "--json")
        assert wrong[0] != 0 and wrong[1]["code"] == "INTEGRITY_MISMATCH"
        local_only = cli(work, "verify", "--path", str(tablet_file), "--json")
        assert local_only[0] == 0 and local_only[1]["integrity"]["mode"] == "local_only"
        checks["verifyEvidenceModes"] = True

        info = cli_ok(work, "info", "--controller", OPERATOR_ID, "--to", PHONE_ID)
        assert info["originalFileService"]["schemaVersion"] == 4
        checks["targetInfo"] = True

        # Offline, then recovery of the same approved target.
        workers[PHONE_ID].stop()
        offline_targets = cli_ok(work, "targets", "--controller", OPERATOR_ID)
        phone_row = next(row for row in offline_targets["targets"] if row["deviceId"] == PHONE_ID)
        assert phone_row["online"] is False
        offline_code, offline_payload, _ = cli_controller(work, "list", "--to", PHONE_ID)
        assert offline_code != 0 and offline_payload["code"] == "TARGET_OFFLINE", offline_payload
        tablet_still = cli_ok(work, "list", "--controller", OPERATOR_ID, "--to", TABLET_ID, "--path", "notes")
        assert any(entry["relPath"] == "notes/readme.txt" for entry in tablet_still["entries"])
        checks["offlineAccurate"] = True
        checks["otherTargetWhileOffline"] = True

        phone_config = work / "workers" / f"{PHONE_ID}.json"
        phone_worker = Worker(PHONE_ID, Path(args.node), dist / "worker.mjs", phone_config, logs)
        workers[PHONE_ID] = phone_worker
        phone_mark = phone_worker.start().mark()
        wait_worker_ready(phone_worker, phone_mark)
        recovered = cli_ok(work, "list", "--controller", OPERATOR_ID, "--to", PHONE_ID, "--path", "notes")
        assert any(entry["relPath"] == "notes/readme.txt" for entry in recovered["entries"])
        checks["offlineRecovery"] = True

        # Revoke phone; tablet must remain usable.
        run_checked([
            args.node, str(PREVIEW), "revoke", "--work", str(work),
            "--device", PHONE_ID, "--account", "0",
        ], cwd=REPO, capture_output=True)
        after_revoke = cli_ok(work, "targets", "--controller", OPERATOR_ID)
        assert PHONE_ID not in {row["deviceId"] for row in after_revoke["targets"]}
        revoked_code, revoked_payload, _ = cli_controller(work, "list", "--to", PHONE_ID)
        assert revoked_code != 0 and revoked_payload["code"] == "TARGET_NOT_AUTHORIZED", revoked_payload
        tablet_after_revoke = cli_ok(work, "download", "--controller", OPERATOR_ID, "--to", TABLET_ID,
                                     "--path", "data/payload.bin", "--dest", "tablet/after-revoke.bin")
        assert (operator_dir / "received" / "tablet" / "after-revoke.bin").read_bytes() == tablet_payload
        checks["revokeThenOtherTarget"] = True

        # Source being edited: fail accurately and do not overwrite an existing destination.
        change_dest = operator_dir / "received" / "changing.bin"
        change_dest.parent.mkdir(parents=True, exist_ok=True)
        change_dest.write_bytes(b"existing destination must stay\n")
        before = sha(change_dest.read_bytes())

        def append_forever():
            with open(tablet / "data" / "changing.bin", "ab", buffering=0) as handle:
                while not appender_stop.is_set():
                    handle.write(b"x")
                    time.sleep(0.005)

        appender = threading.Thread(target=append_forever, daemon=True)
        appender.start()
        time.sleep(0.05)
        change_code, change_payload, _ = cli_controller(work, "download", "--to", TABLET_ID,
                                                        "--path", "data/changing.bin", "--dest", "changing.bin",
                                                        timeout=120)
        appender_stop.set()
        appender.join(5)
        assert change_code != 0, change_payload
        assert change_payload["code"] == "SOURCE_CHANGED", change_payload
        assert change_payload["destinationUnchanged"] is True
        assert sha(change_dest.read_bytes()) == before
        checks["sourceChangedNoFalseSnapshot"] = True
        checks["sourceChangedKeepsDestination"] = True

        # Interrupted transfer: kill the target mid-download; existing destination unchanged.
        interrupted_dest = operator_dir / "received" / "interrupted" / "keep.bin"
        interrupted_dest.parent.mkdir(parents=True, exist_ok=True)
        interrupted_dest.write_bytes(b"interrupted destination stays intact\n")
        interrupted_before = sha(interrupted_dest.read_bytes())
        tablet_mark = workers[TABLET_ID].mark()
        process = subprocess.Popen(
            [args.node, str(PREVIEW), "file", "download", "--controller", OPERATOR_ID,
             "--to", TABLET_ID, "--path", "data/huge.bin", "--dest", "interrupted/keep.bin",
             "--work", str(work), "--json"],
            cwd=REPO, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        # Kill only after the target has accepted the CLI's RPC session, so this is a
        # real mid-transfer interruption rather than an early offline check.
        workers[TABLET_ID].wait(
            "fs-rpc-session-opened", after=tablet_mark, timeout=20,
            match=lambda e: e.get("from") == OPERATOR_ID)
        time.sleep(0.05)
        workers[TABLET_ID].process.kill()
        workers[TABLET_ID].process.wait(5)
        out_text, err_text = process.communicate(timeout=120)
        payload = json.loads(out_text) if out_text.strip() else None
        assert process.returncode != 0, payload
        assert payload and payload.get("destinationUnchanged") is True, payload
        assert sha(interrupted_dest.read_bytes()) == interrupted_before
        assert interrupted_dest.read_bytes() == b"interrupted destination stays intact\n"
        checks["interruptedKeepsDestination"] = True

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
            "targets": [PHONE_ID, TABLET_ID],
            "checks": checks,
            "integrity": {
                "expectedSha256": phone_payload_sha,
                "tabletPayloadSha256": tablet_payload_sha,
                "phoneDownloadMode": phone_download["integrity"]["mode"],
                "tabletDownloadMode": tablet_download["integrity"]["mode"],
                "previewMode": preview["integrity"]["mode"],
                "sourceChangedCode": change_payload["code"],
                "interruptedCode": payload["code"] if payload else None,
                "interruptedKeptDestination": True,
                "caveat": "The original v0.1.150 daemon has no source-signed manifest; local_only means received and written bytes match each other, not source authenticity.",
            },
            "endpoints": {"gateway": stack["gateway"]["url"], "chat": stack["chat"]["url"]},
            "outboundPolicy": "loopback only; Linux synthetic files",
            "workDir": str(work),
            "startedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started_at)),
            "finishedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        (work / "evidence.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
        os.chmod(work / "evidence.json", 0o600)
        print(json.dumps(evidence, indent=2, ensure_ascii=False))
        return 0
    finally:
        appender_stop.set()
        if appender:
            appender.join(5)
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
