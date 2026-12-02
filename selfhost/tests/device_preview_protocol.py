"""Original remote-file-service protocol interop over the self-hosted Device Link.

Runs the pinned v0.1.150 public `FileServiceClient` in one worker process and the
pinned `runFileService` daemon inside another worker, bridging only the NDJSON byte
stream over Device Link push frames.  The bridge keeps the existing fixed workdir,
read-only method allowlist, chunk/cumulative caps and safe local writer.

Synthetic fixtures only; loopback relays, one temporary account, no real files or
credentials.  The test records the compatibility boundary between the original
protocol and the worker's op-level `aindy.fs.v1` bridge.

Run:

  /path/to/venv/bin/python selfhost/tests/device_preview_protocol.py \
    --upstream /path/.../cindy \
    --deps /path/.../node_modules \
    --work /path/on/data3/device-protocol-run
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
import urllib.request
from pathlib import Path

from device_preview_workers import PREVIEW, REPO, Worker, assert_loopback, run_checked, write_private

PHONE_ID = "alpha-rpc-phone"
LAPTOP_ID = "alpha-rpc-laptop"
PLAIN_ID = "alpha-rpc-optin-off"
DEAD_ID = "alpha-rpc-dead"
EXTRA_ID = "alpha-rpc-extra"


def sha(data):
    return hashlib.sha256(data).hexdigest()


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
    workers = {}
    checks = {}
    stack_up = False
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

        phone = files / "phone"
        laptop = files / "laptop"
        (phone / "notes").mkdir(parents=True)
        (phone / "data").mkdir()
        (phone / "docs").mkdir()
        (laptop / "notes").mkdir(parents=True)
        (laptop / "received").mkdir()
        readme = b"original FileServiceClient preview over Device Link\nsecond line\n"
        laptop_readme = b"laptop-only synthetic content\n"
        payload = bytes((index * 29 + 7) % 256 for index in range(200_000))
        live_large = bytes((index * 17 + 5) % 256 for index in range(900_000))
        oversized = bytes((index * 13 + 3) % 256 for index in range(1_200_000))
        binary = b"\x00\x01synthetic-binary\x00payload" + bytes(range(48))
        unicode_text = ("a" * 11) + ("汉" * 2000)
        outside = b"SYNTHETIC OUTSIDE SECRET - original protocol must not read it\n"
        (phone / "notes" / "unicode.txt").write_text(unicode_text, encoding="utf-8")
        (phone / "data" / "live-large.bin").write_bytes(live_large)
        (phone / "data" / "oversized.bin").write_bytes(oversized)
        (phone / "notes" / "readme.txt").write_bytes(readme)
        (phone / "data" / "payload.bin").write_bytes(payload)
        (phone / "data" / "binary.bin").write_bytes(binary)
        (laptop / "notes" / "readme.txt").write_bytes(laptop_readme)
        (files / "outside-secret.txt").write_bytes(outside)
        (files / "optin").mkdir()
        (files / "optin" / "note.txt").write_bytes(b"opt-in-off custom file service still works\n")
        (files / "dead").mkdir()
        (files / "dead" / "note.txt").write_bytes(b"dead target\n")
        (files / "extra").mkdir()
        (files / "extra" / "note.txt").write_bytes(b"extra controller\n")
        os.symlink("../../outside-secret.txt", phone / "docs" / "escape.txt")
        checks["syntheticFixtures"] = True
        readme_sha = sha(readme)
        payload_sha = sha(payload)
        live_large_sha = sha(live_large)
        oversized_sha = sha(oversized)

        (work / "workers").mkdir(mode=0o700)
        specs = (
            (PHONE_ID, "Alpha RPC phone", phone, phone / "received", True),
            (LAPTOP_ID, "Alpha RPC laptop", laptop, laptop / "received", True),
            (PLAIN_ID, "Alpha RPC opt-in off", files / "optin", files / "optin" / "received", True),
            (DEAD_ID, "Alpha RPC dead", files / "dead", files / "dead" / "received", True),
            (EXTRA_ID, "Alpha RPC extra controller", files / "extra", files / "extra" / "received", True),
        )
        for device_id, name, workdir, receive, has_files in specs:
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
                    "maxPreviewBytes": 1000,
                    "maxTransferBytes": 1048576,
                    "chunkBytes": 16384,
                    "rpcIdleMs": 8000,
                }
                if device_id != PLAIN_ID:
                    config["fileService"]["originalRpc"] = True
            write_private(config_path, config)
            workers[device_id] = Worker(device_id, Path(args.node), dist / "worker.mjs", config_path, logs)

        marks = {name: worker.start().mark() for name, worker in workers.items()}
        for name, worker in workers.items():
            event, _ = worker.wait("pending", after=marks[name], timeout=60)
            assert event["deviceId"] == name
        listed = json.loads(run_checked([
            args.node, str(PREVIEW), "pair", "--work", str(work), "--account", "0",
        ], cwd=REPO, capture_output=True).stdout)["pending"]
        assert {entry["deviceId"] for entry in listed} == {PHONE_ID, LAPTOP_ID, PLAIN_ID, DEAD_ID, EXTRA_ID}
        for name in (PHONE_ID, LAPTOP_ID, PLAIN_ID, DEAD_ID, EXTRA_ID):
            run_checked([
                args.node, str(PREVIEW), "approve", "--work", str(work),
                "--device", name, "--account", "0",
            ], cwd=REPO, capture_output=True)
        for name, worker in workers.items():
            ready, _ = worker.wait("file-service-ready", after=marks[name], timeout=45)
            assert ready["originalRpc"] is (name != PLAIN_ID), ready
            worker.wait("worker-ready", after=marks[name], timeout=45)
        checks["originalRpcEnabled"] = True
        checks["originalRpcExplicitOptIn"] = True

        laptop_worker = workers[LAPTOP_ID]
        phone_worker = workers[PHONE_ID]

        def run_rpc(call_id, calls, to=PHONE_ID, timeout=60):
            mark = laptop_worker.mark()
            laptop_worker.send({"type": "fs-rpc-call", "to": to, "id": call_id, "calls": calls})
            return laptop_worker.wait("fs-rpc-result", after=mark,
                                      match=lambda e: e.get("id") == call_id, timeout=timeout)[0]

        results = run_rpc("rpc-main", [
            {"method": "listDir", "params": {"workdir": "/peer-supplied-must-not-be-used", "relPath": ""}},
            {"method": "stat", "params": {"workdir": "/etc", "relPath": "notes/readme.txt"}},
            {"method": "readFile", "params": {"workdir": "/etc", "relPath": "notes/readme.txt"}},
            {"method": "readFile", "params": {"workdir": "/etc", "relPath": "notes/unicode.txt"}},
            {"method": "readFile", "params": {"workdir": "/etc", "relPath": "data/binary.bin"}},
            {"method": "readFile", "params": {"workdir": "/etc", "relPath": "../outside-secret.txt"}},
            {"method": "readFile", "params": {"workdir": "/etc", "relPath": "docs/escape.txt"}},
            {"method": "writeFile", "params": {"workdir": "/etc", "relPath": "notes/written.txt", "content": "must not write"}},
            {"method": "readFileChunk", "params": {"workdir": "/etc", "relPath": "data/payload.bin", "offset": 0, "length": 20000}},
            {"method": "readFileChunk", "params": {"workdir": "/etc", "relPath": "data/oversized.bin", "offset": 0, "length": 16384}},
        ])["results"]
        by_method = {}
        for entry in results:
            by_method.setdefault(entry["method"], []).append(entry)
        assert results[0]["method"] == "handshake" and results[0]["ok"] is True
        list_result = by_method["listDir"][0]
        assert list_result["ok"] is True, list_result
        names = {entry["relPath"] for entry in list_result["result"]["entries"]}
        assert {"notes", "data", "docs"} <= names, names
        stat_result = by_method["stat"][0]
        assert stat_result["ok"] is True and stat_result["result"]["size"] == len(readme)
        preview = by_method["readFile"][0]
        assert preview["ok"] is True, preview
        assert preview["result"]["content"] == readme.decode()
        assert sha(preview["result"]["content"].encode()) == readme_sha
        unicode_preview = by_method["readFile"][1]
        assert unicode_preview["ok"] is True, unicode_preview
        unicode_content = unicode_preview["result"]["content"]
        assert len(unicode_content.encode("utf-8")) <= 1000
        assert "\ufffd" not in unicode_content
        assert unicode_preview["result"]["truncated"] is True
        binary_error = by_method["readFile"][2]
        assert binary_error["ok"] is False and binary_error["code"] == "BINARY_FILE", binary_error
        traversal_error = by_method["readFile"][3]
        assert traversal_error["ok"] is False and traversal_error["code"] == "OPERATION_FAILED", traversal_error
        symlink_error = by_method["readFile"][4]
        assert symlink_error["ok"] is False and symlink_error["code"] == "OPERATION_FAILED", symlink_error
        write_error = by_method["writeFile"][0]
        assert write_error["ok"] is False and write_error["code"] == "UNKNOWN_METHOD", write_error
        assert not (phone / "notes" / "written.txt").exists()
        chunk_error = by_method["readFileChunk"][0]
        assert chunk_error["ok"] is False and chunk_error["code"] == "BAD_REQUEST", chunk_error
        oversized_error = by_method["readFileChunk"][1]
        assert oversized_error["ok"] is False and oversized_error["code"] == "OPERATION_FAILED", oversized_error
        checks["originalListPreview"] = True
        checks["originalWorkdirScoped"] = True
        checks["originalBinaryRejected"] = True
        checks["originalTraversalRejected"] = True
        checks["originalSymlinkRejected"] = True
        checks["originalWriteDisabled"] = True
        checks["originalChunkCap"] = True
        checks["originalUnicodePreviewByteLimit"] = True
        checks["originalWholeFileSizeCap"] = True

        mark = laptop_worker.mark()
        laptop_worker.send({
            "type": "fs-rpc-download", "to": PHONE_ID, "id": "rpc-download",
            "path": "data/payload.bin", "dest": "from-original/payload.bin",
            "expectSha256": payload_sha,
        })
        download, _ = laptop_worker.wait("fs-rpc-download-result", after=mark,
                                          match=lambda e: e.get("id") == "rpc-download", timeout=90)
        assert download["sha256"] == payload_sha and download["size"] == len(payload), download
        assert download["chunks"] > 10, download
        received = laptop / "received" / "from-original" / "payload.bin"
        assert received.read_bytes() == payload
        assert sha(received.read_bytes()) == payload_sha
        assert received.stat().st_mode & 0o077 == 0
        checks["originalBinaryDownloadIntegrity"] = True

        own = run_rpc("rpc-own", [
            {"method": "readFile", "params": {"workdir": "/ignored", "relPath": "notes/readme.txt"}},
        ], to=LAPTOP_ID)["results"]
        own_preview = [entry for entry in own if entry["method"] == "readFile"][0]
        assert own_preview["ok"] is True and own_preview["result"]["content"] == laptop_readme.decode()
        checks["originalSeparateWorkdirs"] = True

        # A fileService worker with originalRpc omitted keeps the custom path and
        # has no original RPC bridge.
        mark = laptop_worker.mark()
        laptop_worker.send({"type": "fs-list", "to": PLAIN_ID, "path": ".", "id": "optin-custom"})
        custom, _ = laptop_worker.wait("fs-list-result", after=mark,
                                       match=lambda e: e.get("id") == "optin-custom", timeout=20)
        assert any(entry["name"] == "note.txt" for entry in custom["entries"])
        mark = laptop_worker.mark()
        laptop_worker.send({
            "type": "fs-rpc-call", "to": PLAIN_ID, "id": "rpc-default-off",
            "calls": [{"method": "listDir", "params": {"workdir": "/ignored", "relPath": ""}}],
        })
        default_off, _ = laptop_worker.wait("fs-rpc-error", after=mark,
                                            match=lambda e: e.get("id") == "rpc-default-off", timeout=20)
        assert default_off["code"] in ("FILE_SERVICE_DISABLED", "CHANNEL_ERROR"), default_off
        checks["originalRpcDefaultOff"] = True
        checks["existingFileServiceUnchanged"] = True

        # Abandoned original RPC sessions are reclaimed by the target idle TTL,
        # and a later call still works.
        phone_mark = phone_worker.mark()
        laptop_mark = laptop_worker.mark()
        laptop_worker.send({"type": "fs-rpc-abandon", "to": PHONE_ID, "id": "rpc-abandon"})
        abandoned, _ = laptop_worker.wait("fs-rpc-abandoned", after=laptop_mark,
                                          match=lambda e: e.get("id") == "rpc-abandon", timeout=10)
        session_id = abandoned["session"]
        closed_target, _ = phone_worker.wait(
            "fs-rpc-session-closed", after=phone_mark,
            match=lambda e: e.get("session") == session_id and e.get("reason") == "IDLE_TIMEOUT",
            timeout=15)
        assert closed_target["session"] == session_id
        laptop_worker.wait("fs-rpc-stream-closed", after=laptop_mark,
                           match=lambda e: e.get("session") == session_id, timeout=15)
        after_idle = run_rpc("rpc-after-idle", [
            {"method": "listDir", "params": {"workdir": "/ignored", "relPath": "notes"}},
        ])["results"]
        assert after_idle[0]["method"] == "handshake" and after_idle[1]["ok"] is True
        checks["originalIdleCleanup"] = True
        checks["originalSessionAfterIdle"] = True

        # One offline target must not cancel a live transfer to another target.
        dead_worker = workers[DEAD_ID]
        dead_worker.process.kill()
        dead_worker.process.wait(5)
        for _ in range(50):
            devices = json.loads(urllib.request.urlopen(
                urllib.request.Request(
                    stack["gateway"]["url"] + "/v1/device/devices",
                    headers={"Authorization": "Bearer " + accounts[0]["token"]},
                ), timeout=3).read())["devices"]
            if not any(device["deviceId"] == DEAD_ID and device["relay"].get("online") for device in devices):
                break
            time.sleep(0.1)
        mark = laptop_worker.mark()
        laptop_worker.send({
            "type": "fs-rpc-call", "to": DEAD_ID, "id": "rpc-dead",
            "calls": [{"method": "listDir", "params": {"workdir": "/ignored", "relPath": ""}} for _ in range(10)],
        })
        laptop_worker.send({
            "type": "fs-rpc-download", "to": PHONE_ID, "id": "rpc-live-large",
            "path": "data/live-large.bin", "dest": "from-original/live-large.bin",
            "expectSha256": live_large_sha,
        })
        dead_error, _ = laptop_worker.wait("fs-rpc-error", after=mark,
                                           match=lambda e: e.get("id") == "rpc-dead", timeout=30)
        live_result, _ = laptop_worker.wait("fs-rpc-download-result", after=mark,
                                            match=lambda e: e.get("id") == "rpc-live-large", timeout=90)
        assert live_result["sha256"] == live_large_sha
        assert live_result["size"] == len(live_large)
        live_path = laptop / "received" / "from-original" / "live-large.bin"
        assert live_path.read_bytes() == live_large
        checks["originalOfflineTargetIsolated"] = True

        # Abandoned session also closes when its controller device goes offline,
        # before the idle TTL expires.
        extra_worker = workers[EXTRA_ID]
        phone_mark = phone_worker.mark()
        extra_mark = extra_worker.mark()
        extra_worker.send({"type": "fs-rpc-abandon", "to": PHONE_ID, "id": "rpc-peer-abandon"})
        abandoned_peer, _ = extra_worker.wait("fs-rpc-abandoned", after=extra_mark,
                                              match=lambda e: e.get("id") == "rpc-peer-abandon", timeout=10)
        peer_session = abandoned_peer["session"]
        phone_worker.wait("fs-rpc-session-opened", after=phone_mark,
                          match=lambda e: e.get("session") == peer_session, timeout=10)
        extra_worker.process.kill()
        extra_worker.process.wait(5)
        peer_closed, _ = phone_worker.wait(
            "fs-rpc-session-closed", after=phone_mark,
            match=lambda e: e.get("session") == peer_session and e.get("reason") == "PEER_OFFLINE",
            timeout=15)
        assert peer_closed["session"] == peer_session
        checks["originalPeerDisconnectCleanup"] = True

        # Revocation must break the original client's transport, not just the custom path.
        revoke = json.loads(run_checked([
            args.node, str(PREVIEW), "revoke", "--work", str(work),
            "--device", PHONE_ID, "--account", "0",
        ], cwd=REPO, capture_output=True).stdout)
        assert revoke["device"]["status"] == "revoked"
        phone_worker.wait("revoked", timeout=20)
        phone_worker.process.wait(10)
        mark = laptop_worker.mark()
        laptop_worker.send({
            "type": "fs-rpc-call", "to": PHONE_ID, "id": "rpc-after-revoke",
            "calls": [{"method": "listDir", "params": {"workdir": "/ignored", "relPath": ""}}],
        })
        failed, _ = laptop_worker.wait("fs-rpc-error", after=mark,
                                        match=lambda e: e.get("id") == "rpc-after-revoke", timeout=30)
        assert failed["code"] in ("DEVICE_OFFLINE", "CHANNEL_ERROR", "OPERATION_FAILED", "CHANNEL_CLOSED"), failed
        checks["originalRevocation"] = True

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
            "originalProtocol": {
                "client": "@cindy/remote-file-service/client FileServiceClient",
                "daemon": "@cindy/remote-file-service runFileService",
                "schemaVersion": 4,
                "transport": "NDJSON byte stream over Device Link push frames",
                "methodsExercised": ["handshake", "listDir", "stat", "readFile", "readFileChunk"],
                "writeAttempt": "UNKNOWN_METHOD (bridge allowlist)",
                "workdir": "target-fixed; peer workdir ignored",
                "sizeCaps": "chunk 16384; cumulative/manifest 1048576",
                "fileSha256": payload_sha,
                "downloadedChunks": download["chunks"],
                "liveLargeSha256": live_large_sha,
                "oversizedBytes": len(oversized),
                "offlineTarget": DEAD_ID,
                "idleTtlMs": 8000,
            },
            "compatibilityBoundary": {
                "customProtocol": "aindy.fs.v1 op-level invoke/invoke-result with sender manifest",
                "originalProtocol": "NDJSON FileServiceClient over aindy.fs.rpc.ctl/out push channels",
                "notAvailable": ["writeFile", "createFile", "createFolder", "renameEntry", "deleteEntry", "searchStart", "watchStart", "listAllFiles", "whole-file SHA in daemon"],
                "notes": "original daemon has no whole-file hash; controller computed SHA and compared to synthetic fixture",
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
