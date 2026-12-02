"""G1-G4 resumable, cancellable, progress-visible device file transfer smoke.

Two approved source devices and two dedicated operator identities run as
separate loopback worker processes.  The operator CLI downloads through the
existing self-hosted Device Link relay using the pinned original FileServiceClient.
Journals and partial files live under each operator receiveDir; the destination
is only created after full hash and source metadata checks.

Run:

  /path/to/venv/bin/python selfhost/tests/device_preview_transfer.py \
    --upstream /path/.../cindy \
    --deps /path/.../node_modules \
    --work /path/on/data3/device-transfer-run \
    --evidence-dir /path/on/data3/.../oss-full-modules-94NL0A9N/device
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
import urllib.request
from pathlib import Path

from device_preview_workers import PREVIEW, REPO, Worker, assert_loopback, run_checked, write_private

SOURCE_A = "transfer-source-a"
SOURCE_B = "transfer-source-b"
OPERATOR_1 = "transfer-operator-1"
OPERATOR_2 = "transfer-operator-2"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write_evidence(evidence_dir, name, payload):
    path = Path(evidence_dir) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    return str(path)


def cli_command(work, controller, *args):
    return [os.environ.get("AINDY_NODE") or shutil.which("node") or "node",
            str(PREVIEW), "file", *args, "--work", str(work), "--controller", controller, "--json"]


def run_cli(work, controller, *args, timeout=180):
    result = subprocess.run(cli_command(work, controller, *args), cwd=REPO, text=True,
                            capture_output=True, timeout=timeout)
    payload = json.loads(result.stdout) if result.stdout.strip() else None
    return result.returncode, payload, result


def cli_ok(work, controller, *args, timeout=180):
    code, payload, result = run_cli(work, controller, *args, timeout=timeout)
    assert code == 0 and payload and payload.get("ok"), payload or result.stderr
    return payload


def start_download(work, controller, *args):
    return subprocess.Popen(cli_command(work, controller, "download", *args),
                            cwd=REPO, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            start_new_session=True)


def kill_download(process):
    try:
        pgid = os.getpgid(process.pid)
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pgid = None
    process.wait(10)
    if pgid is not None:
        for _ in range(100):
            try:
                os.killpg(pgid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.02)


def read_json_file(path):
    return json.loads(Path(path).read_text("utf-8"))


def wait_progress(path, predicate, timeout=30.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            payload = read_json_file(path)
            if predicate(payload):
                return payload
        except (OSError, ValueError):
            pass
        time.sleep(0.02)
    raise AssertionError(f"progress did not reach expected state: {path}")


def wait_ready(worker, mark):
    fs_ready, _ = worker.wait("file-service-ready", after=mark, timeout=60)
    assert fs_ready["originalRpc"] is True
    worker.wait("worker-ready", after=mark, timeout=60)


def source_hashes(paths):
    return {name: sha(path.read_bytes()) for name, path in paths.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", type=Path, required=True)
    parser.add_argument("--deps", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--evidence-dir", default=os.environ.get("AINDY_DEVICE_EVIDENCE_DIR"), required=not os.environ.get("AINDY_DEVICE_EVIDENCE_DIR"))
    parser.add_argument("--node", default=shutil.which("node") or "node")
    parser.add_argument("--python", default=sys.executable)
    args = parser.parse_args()
    os.environ["AINDY_NODE"] = args.node
    evidence_dir = Path(args.evidence_dir)
    evidence_dir.mkdir(parents=True, exist_ok=True)

    work = args.work.resolve()
    if work.exists() and any(work.iterdir()):
        raise SystemExit(f"refusing to delete non-empty --work directory: {work}")
    work.mkdir(parents=True, mode=0o700, exist_ok=True)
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
        assert ":3018" not in stack["chat"]["url"] and ":3019" not in stack["chat"]["url"]
        accounts = json.loads((work / "accounts.json").read_text("utf-8"))
        token_path = work / "alpha.token"
        run_checked([
            args.node, str(PREVIEW), "token", "--work", str(work),
            "--account", "0", "--out", str(token_path),
        ], cwd=REPO, capture_output=True)

        layouts = {
            SOURCE_A: [("notes", "small.txt", b"small transfer source\n"),
                       ("data", "medium.bin", bytes((i * 31 + 7) % 256 for i in range(2_000_000))),
                       ("data", "changing.bin", bytes((i * 13 + 3) % 256 for i in range(2_000_000))),
                       ("data", "stealth.bin", bytes((i * 41 + 9) % 256 for i in range(2_000_000))),
                       ("data", "partial.bin", bytes((i * 43 + 13) % 256 for i in range(2_000_000))),
                       ("data", "cancel.bin", bytes((i * 17 + 5) % 256 for i in range(8_000_000)))],
            SOURCE_B: [("data", "medium2.bin", bytes((i * 37 + 11) % 256 for i in range(3_000_000)))],
        }
        source_paths = {}
        for device_id, entries in layouts.items():
            (files / device_id).mkdir(parents=True)
            for directory, name, content in entries:
                (files / device_id / directory).mkdir(exist_ok=True)
                target = files / device_id / directory / name
                target.write_bytes(content)
                source_paths[f"{device_id}:{directory}/{name}"] = target
        for device_id in (OPERATOR_1, OPERATOR_2):
            (files / device_id / "received").mkdir(parents=True)
        before_sources = source_hashes(source_paths)
        checks["syntheticFixtures"] = True

        (work / "workers").mkdir(mode=0o700)
        for device_id, workdir, receive in (
            (SOURCE_A, files / SOURCE_A, files / SOURCE_A / "received"),
            (SOURCE_B, files / SOURCE_B, files / SOURCE_B / "received"),
            (OPERATOR_1, files / OPERATOR_1, files / OPERATOR_1 / "received"),
            (OPERATOR_2, files / OPERATOR_2, files / OPERATOR_2 / "received"),
        ):
            config_path = work / "workers" / f"{device_id}.json"
            write_private(config_path, {
                "gatewayUrl": stack["gateway"]["url"],
                "tokenFile": str(token_path),
                "deviceId": device_id,
                "deviceName": f"Transfer {device_id}",
                "platform": "linux",
                "stateDir": str(work / "workers" / device_id),
                "fileService": {
                    "workdir": str(workdir),
                    "receiveDir": str(receive),
                    "maxPreviewBytes": 1000,
                    "maxTransferBytes": 16 * 1024 * 1024,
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
        for name in workers:
            run_checked([
                args.node, str(PREVIEW), "approve", "--work", str(work),
                "--device", name, "--account", "0",
            ], cwd=REPO, capture_output=True)
        for name, worker in workers.items():
            wait_ready(worker, marks[name])
        for operator in (OPERATOR_1, OPERATOR_2):
            workers[operator].stop()
            workers[operator].close_log()
            del workers[operator]
        checks["approvedSourcesAndOperators"] = True

        targets = cli_ok(work, OPERATOR_1, "targets")
        ids = {row["deviceId"] for row in targets["targets"]}
        assert {SOURCE_A, SOURCE_B} <= ids, ids
        listing = cli_ok(work, OPERATOR_1, "list", "--to", SOURCE_A, "--path", "data")
        assert any(entry["relPath"] == "data/medium.bin" for entry in listing["entries"])

        # G1: ordinary small-file path.
        progress1 = work / "evidence-g1-progress.json"
        small = cli_ok(work, OPERATOR_1, "download", "--to", SOURCE_A, "--path", "notes/small.txt",
                       "--dest", "g1/small.txt", "--progress-file", str(progress1), "--progress")
        small_dest = files / OPERATOR_1 / "received" / "g1" / "small.txt"
        assert small_dest.read_bytes() == (files / SOURCE_A / "notes" / "small.txt").read_bytes()
        assert small["sourceDevice"] == SOURCE_A
        assert small["receivedBytes"] == small["totalBytes"] == len(small_dest.read_bytes())
        assert small["status"] == "completed" and small["destination"] == "g1/small.txt"
        for key in ("size", "sha256", "chunks", "destination", "source", "integrity"):
            assert key in small, key
        assert small["integrity"]["mode"] in ("local_only", "expected_sha256")
        assert not list((files / OPERATOR_1 / "received" / ".aindy-transfers").glob("*.part"))
        transfers = cli_ok(work, OPERATOR_1, "transfers")
        assert any(t["transferId"] == small["transferId"] and t["status"] == "completed" for t in transfers["transfers"])
        write_evidence(evidence_dir, "g1-small.json", small)
        checks["G1_smallPathProgressDestinationStatus"] = True

        # G2: medium transfer, kill reader, resume same transfer from confirmed offset.
        medium_path = files / SOURCE_A / "data" / "medium.bin"
        medium_sha = sha(medium_path.read_bytes())
        resume_progress = work / "evidence-g2-resume-progress.json"
        download_args = ["--to", SOURCE_A, "--path", "data/medium.bin", "--dest", "g2/medium.bin",
                         "--expect-sha256", medium_sha, "--progress-file", str(resume_progress)]
        proc = start_download(work, OPERATOR_1, *download_args)
        progress = wait_progress(resume_progress, lambda p: p["receivedBytes"] >= max(1, p["totalBytes"] // 10) and p["receivedBytes"] < p["totalBytes"])
        transfer_id = progress["transferId"]
        kill_download(proc)
        killed_progress = read_json_file(resume_progress)
        assert killed_progress["receivedBytes"] > 0
        assert killed_progress["receivedBytes"] < killed_progress["totalBytes"]
        listed = cli_ok(work, OPERATOR_1, "transfers")
        journal_view = next(t for t in listed["transfers"] if t["transferId"] == transfer_id)
        assert journal_view["receivedBytes"] > 0 and journal_view["receivedBytes"] < journal_view["totalBytes"]

        resumed = cli_ok(work, OPERATOR_1, "download", *download_args, "--transfer-id", transfer_id)
        medium_dest = files / OPERATOR_1 / "received" / "g2" / "medium.bin"
        assert medium_dest.read_bytes() == medium_path.read_bytes()
        assert resumed["sha256"] == medium_sha
        assert resumed["transfer"]["resumed"] is True
        assert resumed["transfer"]["resumeOffset"] > 0
        final_progress = read_json_file(resume_progress)
        assert final_progress["status"] == "completed" and final_progress["receivedBytes"] == final_progress["totalBytes"]
        assert not list((files / OPERATOR_1 / "received" / ".aindy-transfers").glob(f"{transfer_id}.part"))
        write_evidence(evidence_dir, "g2-resume.json", {
            "transferId": transfer_id,
            "beforeKill": killed_progress,
            "resumeOffset": resumed["transfer"]["resumeOffset"],
            "final": final_progress,
            "sha256": resumed["sha256"],
            "destination": resumed["destination"],
        })
        checks["G2_resumeAfterReaderKill"] = True

        # G2: default path (no operator-supplied digest) resumes normally and
        # proves the source content fingerprint matches the written file.
        default_progress = work / "evidence-g2-default-progress.json"
        default_dest = files / OPERATOR_1 / "received" / "g2" / "default.bin"
        default_args = ["--to", SOURCE_A, "--path", "data/medium.bin", "--dest", "g2/default.bin",
                        "--progress-file", str(default_progress)]
        proc = start_download(work, OPERATOR_1, *default_args)
        progress = wait_progress(default_progress,
                                 lambda p: p["receivedBytes"] >= max(1, p["totalBytes"] // 10) and p["receivedBytes"] < p["totalBytes"])
        default_id = progress["transferId"]
        kill_download(proc)
        default_resumed = cli_ok(work, OPERATOR_1, "download", *default_args, "--transfer-id", default_id)
        assert default_dest.read_bytes() == medium_path.read_bytes()
        assert default_resumed["sha256"] == medium_sha
        assert default_resumed["transfer"]["resumed"] is True
        assert default_resumed["transfer"]["resumeOffset"] > 0
        assert default_resumed["integrity"]["mode"] == "local_only"
        assert default_resumed["integrity"]["sourceVerified"] is True
        assert default_resumed["integrity"]["sourceSha256"] == medium_sha
        write_evidence(evidence_dir, "g2-default-resume.json", {
            "transferId": default_id,
            "resumeOffset": default_resumed["transfer"]["resumeOffset"],
            "sha256": default_resumed["sha256"],
            "sourceSha256": default_resumed["integrity"]["sourceSha256"],
            "sourceVerified": default_resumed["integrity"]["sourceVerified"],
            "mode": default_resumed["integrity"]["mode"],
        })
        checks["G2_defaultNormalResume"] = True
        checks["G1_defaultSourceVersionProof"] = True

        # G2/G3: source device disconnect keeps a resumable journal, then resumes same transfer.
        offline_progress = work / "evidence-g2-offline-progress.json"
        offline_dest = files / OPERATOR_1 / "received" / "g2" / "offline.bin"
        offline_args = ["--to", SOURCE_A, "--path", "data/medium.bin", "--dest", "g2/offline.bin",
                        "--expect-sha256", medium_sha, "--progress-file", str(offline_progress)]
        proc = start_download(work, OPERATOR_1, *offline_args)
        progress = wait_progress(offline_progress,
                                 lambda p: p["receivedBytes"] >= max(1, p["totalBytes"] // 10) and p["receivedBytes"] < p["totalBytes"])
        offline_id = progress["transferId"]
        source_config = work / "workers" / f"{SOURCE_A}.json"
        workers[SOURCE_A].stop()
        workers[SOURCE_A].close_log()
        out_text, err_text = proc.communicate(timeout=60)
        assert proc.returncode != 0, out_text
        offline_error = json.loads(out_text) if out_text.strip() else None
        assert offline_error and offline_error["code"] in ("CHANNEL_CLOSED", "CHANNEL_ERROR", "TARGET_OFFLINE", "DEVICE_OFFLINE"), offline_error or err_text
        assert not offline_dest.exists()
        assert list((files / OPERATOR_1 / "received" / ".aindy-transfers").glob(f"{offline_id}.part"))

        source_worker = Worker(SOURCE_A, Path(args.node), dist / "worker.mjs", source_config, logs)
        workers[SOURCE_A] = source_worker
        source_mark = source_worker.start().mark()
        resumed_registered, _ = source_worker.wait("registered", after=source_mark, timeout=30)
        assert resumed_registered.get("resumed") is True
        wait_ready(source_worker, source_mark)
        offline_resumed = cli_ok(work, OPERATOR_1, "download", *offline_args, "--transfer-id", offline_id)
        assert offline_dest.read_bytes() == medium_path.read_bytes()
        assert offline_resumed["sha256"] == medium_sha
        assert offline_resumed["transfer"]["resumeOffset"] > 0
        assert not list((files / OPERATOR_1 / "received" / ".aindy-transfers").glob(f"{offline_id}.part"))
        write_evidence(evidence_dir, "g2-source-offline-resume.json", {
            "transferId": offline_id,
            "firstError": offline_error,
            "resumeOffset": offline_resumed["transfer"]["resumeOffset"],
            "sha256": offline_resumed["sha256"],
        })
        checks["G2_sourceOfflineResume"] = True
        checks["G3_recoverableErrorResume"] = True

        # G2: content version change while paused must not splice old fragments.
        changed_path = files / SOURCE_A / "data" / "changing.bin"
        changed_sha_old = sha(changed_path.read_bytes())
        change_progress = work / "evidence-g2-change-progress.json"
        change_dest = files / OPERATOR_1 / "received" / "g2" / "changing.bin"
        change_dest.parent.mkdir(parents=True, exist_ok=True)
        sentinel = b"existing destination must stay through version change\n"
        change_dest.write_bytes(sentinel)
        change_args = ["--to", SOURCE_A, "--path", "data/changing.bin", "--dest", "g2/changing.bin",
                       "--expect-sha256", changed_sha_old, "--progress-file", str(change_progress)]
        proc = start_download(work, OPERATOR_1, *change_args)
        progress = wait_progress(change_progress, lambda p: p["receivedBytes"] >= max(1, p["totalBytes"] // 10) and p["receivedBytes"] < p["totalBytes"])
        change_id = progress["transferId"]
        kill_download(proc)
        with open(changed_path, "ab", buffering=0) as handle:
            handle.write(b"new source version")
        code, changed_payload, _ = run_cli(work, OPERATOR_1, "download", *change_args, "--transfer-id", change_id)
        assert code != 0 and changed_payload["code"] == "SOURCE_CHANGED", changed_payload
        assert change_dest.read_bytes() == sentinel
        assert not list((files / OPERATOR_1 / "received" / ".aindy-transfers").glob(f"{change_id}.part"))
        write_evidence(evidence_dir, "g2-version-change.json", {
            "transferId": change_id,
            "code": changed_payload["code"],
            "guidance": changed_payload.get("guidance"),
            "destinationUnchanged": changed_payload.get("destinationUnchanged"),
            "destination": "g2/changing.bin",
        })
        checks["G2_versionChangeRejectedSafeRestart"] = True
        checks["G2_noOldFragmentSplice"] = True

        # G2: same-size, preserved-mtime source replacement must not be resumed
        # from the old partial, even without an operator-supplied digest.
        stealth_path = files / SOURCE_A / "data" / "stealth.bin"
        stealth_progress = work / "evidence-g2-stealth-progress.json"
        stealth_dest = files / OPERATOR_1 / "received" / "g2" / "stealth.bin"
        stealth_dest.parent.mkdir(parents=True, exist_ok=True)
        stealth_sentinel = b"existing stealth destination must stay\n"
        stealth_dest.write_bytes(stealth_sentinel)
        stealth_args = ["--to", SOURCE_A, "--path", "data/stealth.bin", "--dest", "g2/stealth.bin",
                        "--progress-file", str(stealth_progress)]
        proc = start_download(work, OPERATOR_1, *stealth_args)
        progress = wait_progress(stealth_progress,
                                 lambda p: p["receivedBytes"] >= max(1, p["totalBytes"] // 10) and p["receivedBytes"] < p["totalBytes"])
        stealth_id = progress["transferId"]
        kill_download(proc)
        before = stealth_path.stat()
        replacement = bytes([92]) * before.st_size
        stealth_path.write_bytes(replacement)
        os.utime(stealth_path, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert stealth_path.stat().st_size == before.st_size
        assert stealth_path.stat().st_mtime_ns == before.st_mtime_ns
        code, stealth_payload, _ = run_cli(work, OPERATOR_1, "download", *stealth_args, "--transfer-id", stealth_id)
        assert code != 0 and stealth_payload["code"] == "SOURCE_CHANGED", stealth_payload
        assert stealth_dest.read_bytes() == stealth_sentinel
        assert not list((files / OPERATOR_1 / "received" / ".aindy-transfers").glob(f"{stealth_id}.part"))
        write_evidence(evidence_dir, "g2-preserved-mtime-same-size.json", {
            "transferId": stealth_id,
            "code": stealth_payload["code"],
            "guidance": stealth_payload.get("guidance"),
            "destinationUnchanged": stealth_payload.get("destinationUnchanged"),
            "sourceSize": before.st_size,
            "sourceMtimePreserved": True,
        })
        checks["G2_sameSizePreservedMtimeRejected"] = True
        checks["G2_defaultPathSourceConsistency"] = True

        # G2: a same-length but corrupted partial is detected by its recorded
        # content hash; it is discarded and a fresh transfer can complete.
        partial_path = files / SOURCE_A / "data" / "partial.bin"
        partial_sha = sha(partial_path.read_bytes())
        partial_progress = work / "evidence-g2-partial-progress.json"
        partial_dest = files / OPERATOR_1 / "received" / "g2" / "partial.bin"
        partial_dest.parent.mkdir(parents=True, exist_ok=True)
        partial_sentinel = b"existing partial destination must stay\n"
        partial_dest.write_bytes(partial_sentinel)
        partial_args = ["--to", SOURCE_A, "--path", "data/partial.bin", "--dest", "g2/partial.bin",
                        "--progress-file", str(partial_progress)]
        proc = start_download(work, OPERATOR_1, *partial_args)
        progress = wait_progress(partial_progress,
                                 lambda p: p["receivedBytes"] >= max(1, p["totalBytes"] // 10) and p["receivedBytes"] < p["totalBytes"])
        partial_id = progress["transferId"]
        kill_download(proc)
        part_file = files / OPERATOR_1 / "received" / ".aindy-transfers" / f"{partial_id}.part"
        part_size = part_file.stat().st_size
        assert part_size > 0
        part_file.write_bytes(bytes(part_size))
        code, partial_payload, _ = run_cli(work, OPERATOR_1, "download", *partial_args, "--transfer-id", partial_id)
        assert code != 0 and partial_payload["code"] == "PARTIAL_INVALID", partial_payload
        assert partial_dest.read_bytes() == partial_sentinel
        assert not part_file.exists()
        partial_retry = cli_ok(work, OPERATOR_1, "download", "--to", SOURCE_A, "--path", "data/partial.bin",
                               "--dest", "g2/partial.bin", "--expect-sha256", partial_sha)
        assert partial_dest.read_bytes() == partial_path.read_bytes()
        assert partial_retry["sha256"] == partial_sha
        write_evidence(evidence_dir, "g2-corrupt-partial.json", {
            "transferId": partial_id,
            "code": partial_payload["code"],
            "guidance": partial_payload.get("guidance"),
            "corruptedPartSize": part_size,
            "destinationUnchanged": partial_payload.get("destinationUnchanged"),
            "retrySucceeded": True,
            "retrySha256": partial_retry["sha256"],
        })
        checks["G2_corruptPartialRejected"] = True
        checks["G2_corruptPartialRetry"] = True

        # G3: cancel an active transfer, clean partial, preserve existing destination.
        cancel_source = files / SOURCE_A / "data" / "cancel.bin"
        cancel_sha = sha(cancel_source.read_bytes())
        cancel_progress = work / "evidence-g3-cancel-progress.json"
        cancel_dest = files / OPERATOR_1 / "received" / "g3" / "cancel.bin"
        cancel_dest.parent.mkdir(parents=True, exist_ok=True)
        cancel_sentinel = b"existing cancel destination must stay\n"
        cancel_dest.write_bytes(cancel_sentinel)
        cancel_args = ["--to", SOURCE_A, "--path", "data/cancel.bin", "--dest", "g3/cancel.bin",
                       "--expect-sha256", cancel_sha, "--progress-file", str(cancel_progress)]
        proc = start_download(work, OPERATOR_1, *cancel_args)
        progress = wait_progress(cancel_progress, lambda p: p["receivedBytes"] >= max(1, p["totalBytes"] // 10) and p["receivedBytes"] < p["totalBytes"])
        cancel_id = progress["transferId"]
        shared_config = work / "workers" / "operator-shared-receive.json"
        shared = json.loads((work / "workers" / f"{OPERATOR_2}.json").read_text())
        shared["fileService"]["receiveDir"] = str(files / OPERATOR_1 / "received")
        write_private(shared_config, shared)
        code, active_payload, _ = run_cli(work, OPERATOR_2, "download", *cancel_args,
                                          "--transfer-id", cancel_id, "--config", str(shared_config))
        assert code != 0 and active_payload["code"] == "TRANSFER_ACTIVE", active_payload
        # Another ordinary transfer held by a different operator but the same
        # receiveDir must survive cancelling this transfer.
        other_proc = start_download(work, OPERATOR_2, "--to", SOURCE_A, "--path", "data/cancel.bin",
                                    "--dest", "g3/other.bin", "--expect-sha256", cancel_sha,
                                    "--config", str(shared_config))
        time.sleep(0.2)
        cancelled = cli_ok(work, OPERATOR_1, "cancel", "--transfer-id", cancel_id)
        other_out, other_err = other_proc.communicate(timeout=300)
        assert other_proc.returncode == 0, other_out or other_err
        other_result = json.loads(other_out)
        other_dest = files / OPERATOR_1 / "received" / "g3" / "other.bin"
        assert other_dest.read_bytes() == cancel_source.read_bytes()
        assert other_result["sha256"] == cancel_sha
        out_text, err_text = proc.communicate(timeout=60)
        payload = json.loads(out_text) if out_text.strip() else None
        assert proc.returncode != 0, payload
        assert payload and payload["code"] == "CANCELLED", payload or err_text
        assert cancel_dest.read_bytes() == cancel_sentinel
        assert not list((files / OPERATOR_1 / "received" / ".aindy-transfers").glob(f"{cancel_id}.part"))
        transfer_after = cli_ok(work, OPERATOR_1, "transfers")
        cancelled_view = next(t for t in transfer_after["transfers"] if t["transferId"] == cancel_id)
        assert cancelled_view["status"] == "cancelled"
        # Same destination can be downloaded afresh after cancellation.
        replaced = cli_ok(work, OPERATOR_1, "download", "--to", SOURCE_A, "--path", "data/cancel.bin",
                          "--dest", "g3/cancel.bin", "--expect-sha256", cancel_sha)
        assert cancel_dest.read_bytes() == cancel_source.read_bytes()
        assert replaced["sha256"] == cancel_sha
        write_evidence(evidence_dir, "g3-cancel.json", {
            "transferId": cancel_id,
            "cancelRequest": cancelled,
            "concurrentResumeCode": active_payload["code"],
            "exitCode": proc.returncode,
            "error": payload,
            "destinationPreserved": True,
            "retrySucceeded": True,
            "retrySha256": replaced["sha256"],
            "otherTransferSha256": other_result["sha256"],
        })
        checks["G3_cancelAndPartialCleanup"] = True
        checks["G3_destinationNotOverwritten"] = True
        checks["G3_cancelDoesNotHurtOther"] = True

        # G3: repeated completion with the same transfer id is idempotent.
        duplicate = cli_ok(work, OPERATOR_1, "download", "--to", SOURCE_A, "--path", "notes/small.txt",
                           "--dest", "g1/small.txt", "--transfer-id", small["transferId"])
        assert duplicate["transfer"]["alreadyCompleted"] is True
        assert small_dest.read_bytes() == (files / SOURCE_A / "notes" / "small.txt").read_bytes()
        write_evidence(evidence_dir, "g3-duplicate-complete.json", duplicate)
        checks["G3_duplicateCompletionIdempotent"] = True
        checks["G3_concurrentSameIdLocked"] = True

        # G3: two independent operators transfer different files in parallel.
        medium2_path = files / SOURCE_B / "data" / "medium2.bin"
        medium2_sha = sha(medium2_path.read_bytes())
        p1 = subprocess.Popen(cli_command(work, OPERATOR_1, "download", "--to", SOURCE_A,
                                         "--path", "data/medium.bin", "--dest", "parallel/a.bin",
                                         "--expect-sha256", medium_sha), cwd=REPO, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        p2 = subprocess.Popen(cli_command(work, OPERATOR_2, "download", "--to", SOURCE_B,
                                         "--path", "data/medium2.bin", "--dest", "parallel/b.bin",
                                         "--expect-sha256", medium2_sha), cwd=REPO, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out1, err1 = p1.communicate(timeout=180)
        out2, err2 = p2.communicate(timeout=180)
        assert p1.returncode == 0 and p2.returncode == 0, (out1, err1, out2, err2)
        r1, r2 = json.loads(out1), json.loads(out2)
        da = files / OPERATOR_1 / "received" / "parallel" / "a.bin"
        db = files / OPERATOR_2 / "received" / "parallel" / "b.bin"
        assert da.read_bytes() == medium_path.read_bytes()
        assert db.read_bytes() == medium2_path.read_bytes()
        assert r1["sha256"] == medium_sha and r2["sha256"] == medium2_sha
        assert r1["transferId"] != r2["transferId"]
        write_evidence(evidence_dir, "g3-parallel.json", {"first": r1, "second": r2})
        checks["G3_parallelNoCrossData"] = True

        # G4: original JSON fields remain and synthetic sources were not modified.
        for key in ("size", "sha256", "chunks", "destination", "source", "integrity", "transfer"):
            assert key in small, key
        stable_paths = {name: path for name, path in source_paths.items() if not name.endswith("changing.bin") and not name.endswith("stealth.bin")}
        after_sources = source_hashes(stable_paths)
        assert after_sources == {name: before_sources[name] for name in stable_paths}
        write_evidence(evidence_dir, "g4-json-compat.json", {
            "jsonFields": sorted(small.keys()),
            "smallIntegrity": small["integrity"],
            "sourceHashesUnchanged": after_sources == {name: before_sources[name] for name in stable_paths},
        })
        checks["G4_jsonCompatibility"] = True
        checks["G4_readOnlySourcesUnchanged"] = True

        for worker in workers.values():
            worker.stop()
            worker.close_log()
        down = json.loads(run_checked([
            args.node, str(PREVIEW), "down", "--work", str(work),
        ], cwd=REPO, capture_output=True).stdout)
        stack_up = False
        assert down["stopped"] is True

        summary = {
            "ok": True,
            "upstream": metadata["upstreamCommit"],
            "bundles": metadata["outputs"],
            "accounts": [{"name": item["name"], "actorId": item["actorId"]} for item in accounts],
            "sources": [SOURCE_A, SOURCE_B],
            "operators": [OPERATOR_1, OPERATOR_2],
            "checks": checks,
            "integrity": {
                "smallSha256": small["sha256"],
                "mediumSha256": medium_sha,
                "medium2Sha256": medium2_sha,
                "cancelSha256": cancel_sha,
                "resumeOffset": resumed["transfer"]["resumeOffset"],
                "versionChangeCode": changed_payload["code"],
                "stealthChangeCode": stealth_payload["code"],
                "partialInvalidCode": partial_payload["code"],
                "cancelledCode": payload["code"],
            },
            "endpoints": {"gateway": stack["gateway"]["url"], "chat": stack["chat"]["url"]},
            "outboundPolicy": "loopback only; Linux synthetic files",
            "reusedUpstream": [
                "packages/remote-file-service (Apache-2.0): FileServiceClient and NDJSON schema v4",
                "packages/file-browser-core (Apache-2.0): workdir/path/binary safety",
                "packages/device-link, device-link-protocol, device-link-relay (Apache-2.0): Device Link transport",
                "ws@8.21.1 (MIT), jose@6.2.3 (MIT), ignore@7.0.5 (MIT)",
            ],
            "workDir": str(work),
            "evidenceDir": str(evidence_dir),
            "startedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started_at)),
            "finishedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        (work / "evidence.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        os.chmod(work / "evidence.json", 0o600)
        write_evidence(evidence_dir, "summary.json", summary)
        print(json.dumps(summary, indent=2, ensure_ascii=False))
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
