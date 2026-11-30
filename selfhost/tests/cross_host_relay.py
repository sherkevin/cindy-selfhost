"""Run the pinned AgentNet relay on Linux and a real client on Windows over SSH."""
import argparse
from contextlib import ExitStack
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import queue
import re
import shlex
import shutil
import socket
import subprocess
import tarfile
import tempfile
import threading
import time
import uuid

COMMIT = "49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815"
PACKAGES = ["agent-net-relay", "agent-net-protocol", "device-link-sharing"]
SSH_OPTIONS = ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=8"]


def build(args, dest):
    git = ["git", "-C", str(args.upstream)]
    subprocess.run([*git, "merge-base", "--is-ancestor", COMMIT, "HEAD"], check=True)
    archive = subprocess.check_output([*git, "archive", "--format=tar", COMMIT,
                                      *["packages/" + name for name in PACKAGES]])
    # Read committed objects even when the caller has edited their working tree.
    with tarfile.open(fileobj=io.BytesIO(archive)) as source:
        for entry in source:
            if not entry.isfile():
                continue
            file = (dest / entry.name).resolve()
            if dest not in file.parents:
                raise ValueError("Invalid archive path")
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(source.extractfile(entry).read())
    modules = args.node_modules.resolve()
    expected = {"ws": "8.21.1", "jose": "6.2.3", "esbuild": "0.28.1"}
    for name, version in expected.items():
        manifest = json.loads((modules / name / "package.json").read_text("utf-8"))
        if manifest["version"] != version:
            raise ValueError(f"Expected {name}@{version}")
    esbuild = modules / "@esbuild" / "win32-x64" / "esbuild.exe"
    entry = Path(__file__).with_suffix(".mjs")
    shutil.copyfile(entry, dest / "driver.mjs")
    pkg = dest / "packages"
    bundle = dest / "fixture.cjs"
    aliases = {"fixture-relay-server": str(pkg / "agent-net-relay/src/server.ts"),
               "ws": str(modules / "ws/index.js"),
               "jose": str(modules / "jose/dist/webapi/index.js")}
    for name in PACKAGES:
        package = json.loads((pkg / name / "package.json").read_text("utf-8"))
        for suffix, target in package["exports"].items():
            aliases[package["name"] + suffix[1:]] = str(pkg / name / target)
    subprocess.run([str(esbuild), "driver.mjs", "--bundle", "--platform=node", "--target=node20",
                    "--format=cjs", "--outfile=fixture.cjs", "--log-level=warning",
                    "--external:bufferutil", "--external:utf-8-validate",
                    *[f"--alias:{name}={target}" for name, target in aliases.items()]],
                   cwd=dest, check=True)
    return bundle


def remote(host, *argv):
    return ["ssh", "-T", *SSH_OPTIONS, host, shlex.join([str(v) for v in argv])]


def stop(process):
    if process.stdin and not process.stdin.closed:
        process.stdin.close()
    if process.poll() is None:
        try:
            process.wait(2)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(5)


class Peer:
    def __init__(self, args, stack):
        self.process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        encoding="utf-8", bufsize=1)
        stack.callback(stop, self.process)
        self.lines = queue.Queue()
        threading.Thread(target=self.read_output, daemon=True).start()

    def read_output(self):
        for line in self.process.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def read(self, event):
        line = self.lines.get(timeout=30)
        if line is None:
            raise RuntimeError(f"Peer exited before {event}")
        fields = json.loads(line)
        if fields["type"] != event:
            raise RuntimeError(f"Expected {event}, got {fields['type']}")
        return fields

    def send(self, event, **fields):
        self.process.stdin.write(json.dumps({**fields, "type": event}) + "\n")
        self.process.stdin.flush()

    def wait(self):
        self.process.stdin.close()
        status = self.process.wait(10)
        if status:
            raise RuntimeError(f"Peer exited with {status}")


MAKE_DIR = """import os,pathlib,sys
base = pathlib.Path(sys.argv[1]).resolve(strict=True)
assert base.is_dir() and base != pathlib.Path('/')
dest = base / sys.argv[2]
dest.mkdir(mode=0o700)
print(dest)
"""
CLEANUP = """import pathlib,re,shutil,sys
base = pathlib.Path(sys.argv[1]).resolve(strict=True)
folder = pathlib.Path(sys.argv[2])
assert re.fullmatch(r'relay-check-[0-9a-f]{32}', folder.name)
assert folder.parent == base and folder.resolve(strict=True) == folder and not folder.is_symlink()
shutil.rmtree(folder)
assert not folder.exists()
"""
CHECK_BUNDLE = """import hashlib,pathlib,sys
assert hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest() == sys.argv[2]
"""


def run(args, dest):
    bundle = build(args, dest)
    digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.@-]*", args.ssh_host):
        raise ValueError("Pass one configured SSH host alias")
    parent = PurePosixPath(args.remote_project_dir)
    if not parent.is_absolute() or parent == PurePosixPath("/") or ".." in parent.parts:
        raise ValueError("Pass an absolute existing project directory")
    key = "relay-check-" + uuid.uuid4().hex
    host = args.ssh_host
    # Use one remote command per SSH connection. No installations or connections
    # to third-party application services are needed on the Linux host.
    folder = PurePosixPath(subprocess.check_output(remote(host, "python3", "-c", MAKE_DIR, parent, key),
                                                   text=True, timeout=15).strip())
    if not folder.is_absolute() or folder.name != key:
        raise RuntimeError("Unexpected remote scratch directory")
    try:
        target = folder / "fixture.cjs"
        with bundle.open("rb") as source:
            subprocess.run(remote(host, "tee", target), stdin=source, stdout=subprocess.DEVNULL,
                           check=True, timeout=90)
        subprocess.run(remote(host, "python3", "-c", CHECK_BUNDLE, target, digest), check=True, timeout=15)
        with ExitStack() as processes:
            owner = Peer(remote(host, "node", target, "linux", folder / "state"), processes)
            ready = owner.read("ready")
            remote_port = int(ready["port"])
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                local_port = listener.getsockname()[1]
            forwarding = f"127.0.0.1:{local_port}:127.0.0.1:{remote_port}"
            tunnel = subprocess.Popen(["ssh", "-T", "-N", *SSH_OPTIONS, "-o", "ExitOnForwardFailure=yes",
                                       "-L", forwarding, host], stdin=subprocess.DEVNULL)
            processes.callback(stop, tunnel)
            for _ in range(80):
                if tunnel.poll() is not None:
                    raise RuntimeError("SSH forward failed")
                try:
                    with socket.create_connection(("127.0.0.1", local_port), timeout=0.25):
                        break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("SSH forward did not start")
            member = Peer(["node", str(bundle), "windows"], processes)
            enrollment = {name: ready[name] for name in ("rootPublicKey", "joinCode", "networkId", "secret")}
            member.send("begin", base=f"http://127.0.0.1:{local_port}", **enrollment)
            approval = member.read("approve")
            owner.send("approve", request=approval["request"])
            owner.read("approved")
            member.send("approved")
            linux = owner.read("owner-received")
            windows = member.read("member-received")
            assert linux["correlationId"] == windows["correlationId"]
            assert linux["encryptedBytesSent"] == windows["encryptedBytesReceived"]
            assert windows["encryptedBytesSent"] == linux["encryptedBytesReceived"]
            member.wait()
            owner.send("finish")
            owner.wait()
    finally:
        subprocess.run(remote(host, "python3", "-c", CLEANUP, parent, folder), check=True, timeout=20)
    print(json.dumps({"upstream": COMMIT, "bundleSha256": digest, "linux": linux, "windows": windows,
                      "relay": "loopback WebSocket over SSH", "remoteFixtureRemoved": True}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", required=True, type=Path)
    parser.add_argument("--node-modules", required=True, type=Path)
    parser.add_argument("--ssh-host", required=True)
    parser.add_argument("--remote-project-dir", required=True)
    parser.add_argument("--local-scratch", required=True, type=Path)
    args = parser.parse_args()
    args.local_scratch.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(prefix="relay-check-", dir=args.local_scratch) as scratch:
        run(args, Path(scratch).resolve())
