"""Scoped file browsing/transfer smoke over the existing self-hosted Device Link.

Starts the isolated preview stack, creates two synthetic device work directories on
data3, and runs two distinct worker processes:

  alpha-file-phone   target with fileService.workdir = files/phone
  alpha-file-laptop  controller with fileService.workdir = files/laptop

The laptop browses and transfers phone files through the actual local Device Link
relay.  The target worker wraps the pinned `@cindy/remote-file-service` daemon, so
workdir containment, symlink realpath checks, ignore rules and binary detection come
from the upstream component.  The test checks list, preview, transfer, SHA-256 on
both sides and rejection of traversal, absolute paths, symlink escape and a revoked
device.  No real user files, credentials or public ports are used.

Run:

  /path/to/venv/bin/python selfhost/tests/device_preview_files.py \
    --upstream /path/.../cindy \
    --deps /path/.../node_modules \
    --work /path/on/data3/device-files-run
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from device_preview_workers import (
    PREVIEW,
    REPO,
    Worker,
    assert_loopback,
    run_checked,
    wait_http,
    write_private,
)

PHONE_ID = "alpha-file-phone"
LAPTOP_ID = "alpha-file-laptop"
PLAIN_ID = "alpha-file-plain"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def wait_event(worker, name, kind, after=0, match=None, timeout=30.0):
    event, _ = worker.wait(kind, after=after, match=match, timeout=timeout)
    return event


def command(worker, payload, wait_kind, wait_id, timeout=30.0):
    mark = worker.mark()
    worker.send(payload)
    return wait_event(worker, worker.name, wait_kind, after=mark,
                      match=lambda e: e.get("id") == wait_id, timeout=timeout)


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
    files = work / "files"
    checks = {}
    started_at = time.time()
    workers = {}
    stack_up = False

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

        # ── Two distinct synthetic work directories ─────────────────────────
        phone = files / "phone"
        laptop = files / "laptop"
        (phone / "notes").mkdir(parents=True)
        (phone / "data").mkdir()
        (phone / "docs").mkdir()
        (laptop / "notes").mkdir(parents=True)
        (laptop / "received").mkdir()

        readme = b"self-hosted device file preview\nline two\nsynthetic only\n"
        laptop_readme = b"this is the laptop workdir, not the phone one\n"
        payload = bytes((index * 37 + 11) % 256 for index in range(200_000))
        binary = b"\x00\x01\x02binary-only\x00synthetic\x00payload" + bytes(range(64))
        outside = b"SYNTHETIC OUTSIDE SECRET - must never leave its sibling directory\n"
        oversized = bytes((index * 19 + 3) % 256 for index in range(1_200_000))
        outside_writes = files / "outside-writes"
        outside_writes.mkdir()
        (outside_writes / "existing.txt").write_bytes(b"SYNTHETIC OUTSIDE WRITE TARGET - unchanged\n")
        (phone / "notes" / "readme.txt").write_bytes(readme)
        (phone / "data" / "payload.bin").write_bytes(payload)
        (phone / "data" / "binary.bin").write_bytes(binary)
        (phone / "data" / "oversized.bin").write_bytes(oversized)
        (laptop / "notes" / "readme.txt").write_bytes(laptop_readme)
        (files / "outside-secret.txt").write_bytes(outside)
        os.symlink("../../outside-secret.txt", phone / "docs" / "escape.txt")
        os.symlink("../../outside-writes", laptop / "received" / "outside-dir")
        os.symlink("../../outside-writes/existing.txt", laptop / "received" / "outside-file")
        checks["syntheticWorkdirs"] = True
        readme_sha = sha(readme)
        payload_sha = sha(payload)

        # ── Distinct worker processes: two file services plus one default-off ─
        (work / "workers").mkdir(mode=0o700)
        worker_specs = (
            (PHONE_ID, "Alpha file phone", phone, phone / "received", True),
            (LAPTOP_ID, "Alpha file laptop", laptop, laptop / "received", True),
            (PLAIN_ID, "Alpha plain device", None, None, False),
        )
        for device_id, name, workdir, receive, has_files in worker_specs:
            config_path = work / "workers" / f"{device_id}.json"
            config = {
                "gatewayUrl": stack["gateway"]["url"],
                "tokenFile": str(token_path),
                "deviceId": device_id,
                "deviceName": name,
                "platform": "linux",
                "stateDir": str(work / "workers" / device_id),
            }
            if has_files:
                config["fileService"] = {
                    "workdir": str(workdir),
                    "receiveDir": str(receive),
                    "maxPreviewBytes": 65536,
                    "maxTransferBytes": 1048576,
                    "chunkBytes": 16384,
                }
            write_private(config_path, config)
            workers[device_id] = Worker(device_id, Path(args.node), dist / "worker.mjs", config_path, logs)

        marks = {name: worker.start().mark() for name, worker in workers.items()}
        for name, worker in workers.items():
            event, _ = worker.wait("pending", after=marks[name], timeout=60)
            assert event["deviceId"] == name
        listed = json.loads(run_checked([
            args.node, str(PREVIEW), "pair", "--work", str(work), "--account", "0",
        ], cwd=REPO, capture_output=True).stdout)["pending"]
        assert {entry["deviceId"] for entry in listed} == {PHONE_ID, LAPTOP_ID, PLAIN_ID}
        for name in (PHONE_ID, LAPTOP_ID, PLAIN_ID):
            run_checked([
                args.node, str(PREVIEW), "approve", "--work", str(work),
                "--device", name, "--account", "0",
            ], cwd=REPO, capture_output=True)
        for name, worker in workers.items():
            if name in (PHONE_ID, LAPTOP_ID):
                fs_ready, _ = worker.wait("file-service-ready", after=marks[name], timeout=45)
                assert fs_ready["schemaVersion"] == 4, fs_ready
                assert fs_ready["methods"] == ["list", "preview", "open", "chunk"]
            ready, _ = worker.wait("worker-ready", after=marks[name], timeout=45)
            assert ready["files"] is (name in (PHONE_ID, LAPTOP_ID))
        checks["twoFileWorkers"] = True
        checks["upstreamFileServiceSchema"] = True
        assert PLAIN_ID not in (PHONE_ID, LAPTOP_ID)
        plain_worker = workers[PLAIN_ID]

        phone_worker = workers[PHONE_ID]
        laptop_worker = workers[LAPTOP_ID]
        assert phone_worker.process.pid != laptop_worker.process.pid
        assert phone.resolve() != laptop.resolve()
        checks["distinctProcesses"] = True
        checks["distinctWorkdirPaths"] = True

        # ── List and preview through the local Device Link relay ────────────
        listing = command(laptop_worker, {
            "type": "fs-list", "to": PHONE_ID, "path": ".", "id": "list-root",
        }, "fs-list-result", "list-root")
        names = {entry["relPath"] for entry in listing["entries"]}
        assert {"notes", "data", "docs"} <= names, names
        data_listing = command(laptop_worker, {
            "type": "fs-list", "to": PHONE_ID, "path": "data", "id": "list-data",
        }, "fs-list-result", "list-data")
        assert {entry["name"] for entry in data_listing["entries"]} >= {"payload.bin", "binary.bin"}

        preview = command(laptop_worker, {
            "type": "fs-preview", "to": PHONE_ID, "path": "notes/readme.txt", "id": "preview-readme",
        }, "fs-preview-result", "preview-readme")
        assert preview["content"] == readme.decode()
        assert preview["sha256"] == readme_sha
        assert preview["verified"] is True
        assert preview["size"] == len(readme)
        checks["listAndPreview"] = True

        binary_error = command(laptop_worker, {
            "type": "fs-preview", "to": PHONE_ID, "path": "data/binary.bin", "id": "preview-binary",
        }, "fs-error", "preview-binary")
        assert binary_error["code"] == "BINARY_FILE", binary_error
        checks["binaryPreviewRejected"] = True

        # ── Chunked transfer with target/controller/disk SHA agreement ──────
        transfer = command(laptop_worker, {
            "type": "fs-transfer", "to": PHONE_ID, "path": "data/payload.bin",
            "dest": "from-phone/payload.bin", "id": "transfer-payload",
        }, "fs-transfer-result", "transfer-payload", timeout=60)
        assert transfer["verified"] is True
        assert transfer["sha256"] == payload_sha, transfer
        assert transfer["size"] == len(payload)
        assert transfer["chunks"] > 10, transfer
        received = laptop / "received" / "from-phone" / "payload.bin"
        assert received.read_bytes() == payload
        assert sha(received.read_bytes()) == payload_sha
        assert received.stat().st_mode & 0o077 == 0
        checks["transferShaIntegrity"] = True

        own_preview = command(laptop_worker, {
            "type": "fs-preview", "to": LAPTOP_ID, "path": "notes/readme.txt", "id": "preview-laptop",
        }, "fs-preview-result", "preview-laptop")
        assert own_preview["content"] == laptop_readme.decode()
        assert own_preview["sha256"] == sha(laptop_readme)
        checks["distinctWorkdirs"] = True

        # ── Containment / symlink rejection ─────────────────────────────────
        traversals = [
            ("preview-traversal", "fs-preview", "../outside-secret.txt", "traversal.txt"),
            ("preview-absolute", "fs-preview", "/etc/passwd", "absolute.txt"),
            ("preview-symlink", "fs-preview", "docs/escape.txt", "symlink.txt"),
            ("transfer-traversal", "fs-transfer", "../outside-secret.txt", "traversal.bin"),
            ("transfer-symlink", "fs-transfer", "docs/escape.txt", "symlink.bin"),
        ]
        for command_id, kind, rel_path, dest in traversals:
            error = command(laptop_worker, {
                "type": kind, "to": PHONE_ID, "path": rel_path, "dest": dest, "id": command_id,
            }, "fs-error", command_id, timeout=30)
            assert error["code"] in ("OPERATION_FAILED", "BAD_REQUEST"), error
            assert "OUTSIDE SECRET" not in json.dumps(error)
        assert not (laptop / "received" / "traversal.bin").exists()
        assert not (laptop / "received" / "symlink.bin").exists()
        checks["traversalRejected"] = True
        checks["absolutePathRejected"] = True
        checks["symlinkEscapeRejected"] = True

        # The controller-side destination must also stay under receiveDir.
        dest_escape = command(laptop_worker, {
            "type": "fs-transfer", "to": PHONE_ID, "path": "notes/readme.txt",
            "dest": "../../dest-escape.bin", "id": "dest-escape",
        }, "fs-error", "dest-escape", timeout=30)
        assert dest_escape["code"] == "BAD_REQUEST", dest_escape
        assert not (files / "dest-escape.bin").exists()
        assert not (work / "dest-escape.bin").exists()
        checks["destinationTraversalRejected"] = True

        # Sender manifest declares a file above maxTransferBytes: reject before chunks.
        oversized = command(laptop_worker, {
            "type": "fs-transfer", "to": PHONE_ID, "path": "data/oversized.bin",
            "dest": "oversized.bin", "id": "transfer-oversized",
        }, "fs-error", "transfer-oversized", timeout=30)
        assert oversized["code"] == "FILE_TOO_LARGE", oversized
        assert not (laptop / "received" / "oversized.bin").exists()
        checks["declaredSizeEnforced"] = True

        # The receive writer must not walk a symlinked parent or replace a symlink.
        outside_file_before = (outside_writes / "existing.txt").read_bytes()
        for command_id, dest, expected_code in (
            ("recv-symlink-parent", "outside-dir/escape.bin", "UNSAFE_DESTINATION"),
            ("recv-symlink-file", "outside-file", "DESTINATION_IS_SYMLINK"),
        ):
            error = command(laptop_worker, {
                "type": "fs-transfer", "to": PHONE_ID, "path": "notes/readme.txt",
                "dest": dest, "id": command_id,
            }, "fs-error", command_id, timeout=30)
            assert error["code"] == expected_code, error
        assert not (outside_writes / "escape.bin").exists()
        assert (outside_writes / "existing.txt").read_bytes() == outside_file_before
        checks["writerRejectsSymlinkParent"] = True
        checks["writerRejectsSymlinkDestination"] = True

        # A worker with no fileService is default-disabled on both the target and
        # the controller side of a request.
        disabled = command(laptop_worker, {
            "type": "fs-list", "to": PLAIN_ID, "path": ".", "id": "default-disabled",
        }, "fs-error", "default-disabled", timeout=20)
        assert disabled["code"] == "FILE_SERVICE_DISABLED", disabled
        plain_mark = plain_worker.mark()
        plain_worker.send({"type": "fs-list", "to": PHONE_ID, "path": ".", "id": "plain-controller"})
        controller_disabled, _ = plain_worker.wait(
            "fs-error", after=plain_mark,
            match=lambda e: e.get("id") == "plain-controller", timeout=20)
        assert controller_disabled["code"] == "FILE_SERVICE_DISABLED", controller_disabled
        with plain_worker.condition:
            assert not any(event.get("type") == "file-service-ready" for event in plain_worker.events)
        checks["defaultDisabledFiles"] = True
        checks["defaultDisabledController"] = True

        # The outside content must not appear in any worker event stream.
        for event_file in logs.glob("*.events.jsonl"):
            text = event_file.read_text("utf-8")
            assert "OUTSIDE SECRET" not in text, event_file
        checks["outsideContentNotLeaked"] = True

        # ── Revocation ──────────────────────────────────────────────────────
        revoke = json.loads(run_checked([
            args.node, str(PREVIEW), "revoke", "--work", str(work),
            "--device", PHONE_ID, "--account", "0",
        ], cwd=REPO, capture_output=True).stdout)
        assert revoke["device"]["status"] == "revoked"
        revoked, _ = phone_worker.wait("revoked", timeout=20)
        assert revoked.get("channel") == "device-link"
        phone_worker.process.wait(10)
        phone_state = json.loads((work / "workers" / PHONE_ID / "worker-state.json").read_text("utf-8"))
        revoked_request = urllib.request.Request(
            phone_state["relay"]["baseUrl"] + "/api/device-link/devices",
            headers={"Authorization": "CindyRelay " + phone_state["relay"]["credential"]},
        )
        try:
            urllib.request.urlopen(revoked_request, timeout=5)
            raise AssertionError("revoked file-service device credential still worked")
        except urllib.error.HTTPError as error:
            assert error.code == 401, error.code
        checks["revokedCredential401"] = True
        after = laptop_worker.mark()
        laptop_worker.send({"type": "fs-list", "to": PHONE_ID, "path": ".", "id": "after-revoke"})
        revoked_error = wait_event(laptop_worker, LAPTOP_ID, "fs-error", after=after,
                                   match=lambda e: e.get("id") == "after-revoke", timeout=20)
        assert revoked_error["code"] == "DEVICE_OFFLINE", revoked_error
        laptop_worker.send({"type": "fs-preview", "to": LAPTOP_ID, "path": "notes/readme.txt", "id": "still-works"})
        still, _ = laptop_worker.wait("fs-preview-result", after=after,
                                      match=lambda e: e.get("id") == "still-works", timeout=20)
        assert still["content"] == laptop_readme.decode()
        checks["revokedDeviceRejected"] = True
        checks["otherDeviceStillWorks"] = True

        # ── Stop and evidence ───────────────────────────────────────────────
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
            "workers": sorted(workers),
            "checks": checks,
            "files": {
                "readmeSha256": readme_sha,
                "payloadSha256": payload_sha,
                "payloadBytes": len(payload),
                "payloadChunks": transfer["chunks"],
                "oversizedBytes": 1_200_000,
                "binarySha256": sha(binary),
                "outsideSha256": sha(outside),
                "receivedSha256": sha(received.read_bytes()),
                "receivedPath": str(received.relative_to(work)),
            },
            "upstreamComponent": {
                "package": "@cindy/remote-file-service",
                "schemaVersion": 4,
                "operations": ["list", "preview", "open", "chunk"],
                "pathSafety": "@cindy/file-browser-core assertInsideWorkdir + realpath",
            },
            "endpoints": {"gateway": stack["gateway"]["url"], "chat": stack["chat"]["url"]},
            "outboundPolicy": "loopback only",
            "workDir": str(work),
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
