#!/usr/bin/env python3
"""Private local controller for hot-adding a real preview partner.

The listener is a filesystem Unix socket inside the preview profile's 0700
directory, created with 0600 permissions. The controller verifies the profile
directory ownership/mode, relocates into the verified profile, and binds a
short relative socket name. On Linux it also checks SO_PEERCRED so only a
process with the same uid can submit a request. It inherits the operator
gateway environment and spends it only on a short-lived
``preview-release.py add-partner`` child; the browser and the loopback HTTP UI
server never receive the gateway values.
"""
import argparse
import json
import os
from pathlib import Path
import signal
import socket
import stat
import struct
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "selfhost" / "deploy" / "preview-release.py"
MAX_REQUEST = 8192
CONNECTION_TIMEOUT = 10


def send(connection, value):
    try:
        connection.sendall((json.dumps(value, ensure_ascii=False) + "\n").encode("utf-8"))
    except OSError:
        pass


def same_uid(connection):
    if not hasattr(socket, "SO_PEERCRED"):
        return False
    try:
        raw = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                    struct.calcsize("3i"))
        _pid, uid, _gid = struct.unpack("3i", raw)
        return uid == os.getuid()
    except OSError:
        return False


def handle(connection, home, python):
    connection.settimeout(CONNECTION_TIMEOUT)
    if not same_uid(connection):
        send(connection, {"ok": False, "error": "unauthorized"})
        return
    buffer = b""
    while b"\n" not in buffer and len(buffer) <= MAX_REQUEST:
        chunk = connection.recv(4096)
        if not chunk:
            break
        buffer += chunk
    if len(buffer) > MAX_REQUEST:
        send(connection, {"ok": False, "error": "request too large"})
        return
    try:
        request = json.loads(buffer.decode("utf-8").strip())
    except (ValueError, UnicodeError):
        send(connection, {"ok": False, "error": "invalid request"})
        return
    if (not isinstance(request, dict)
            or request.get("action") != "add-partner"
            or not isinstance(request.get("name"), str)
            or not 0 < len(request["name"].strip()) <= 100):
        send(connection, {"ok": False, "error": "unsupported request"})
        return
    result = subprocess.run(
        [python, str(LAUNCHER), "add-partner",
         "--data-dir", str(home), "--name", request["name"].strip(), "--json"],
        cwd=str(home), capture_output=True, text=True, timeout=180,
        env=os.environ.copy(),
    )
    try:
        payload = json.loads(result.stdout.strip())
    except ValueError:
        payload = {"ok": False, "error": "partner command failed"}
    if result.returncode != 0 and payload.get("ok") is not False:
        payload = {"ok": False, "error": "partner command failed"}
    if payload.get("ok") is False:
        detail = (result.stderr or result.stdout).strip().splitlines()
        print("hot-add command failed: " + (detail[-1] if detail else
                                            f"exit {result.returncode}"), flush=True)
    send(connection, payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--socket", required=True)
    parser.add_argument("--python", required=True)
    args = parser.parse_args()
    if not hasattr(socket, "AF_UNIX") or not sys.platform.startswith("linux"):
        raise SystemExit("hot-add controller requires a Linux Unix socket")
    home = args.home.resolve()
    if not home.is_dir():
        raise SystemExit("preview profile is not a directory")
    profile = home.stat()
    if profile.st_uid != os.getuid() or profile.st_mode & 0o077:
        raise SystemExit("preview profile must be owned by this user with mode 0700")
    socket_name = Path(args.socket)
    if socket_name.is_absolute() or ".." in socket_name.parts:
        raise SystemExit("socket path must be a short relative path")
    os.umask(0o077)
    os.chdir(home)
    socket_path = Path(socket_name)
    socket_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if socket_path.exists() or socket_path.is_symlink():
        existing = socket_path.lstat()
        if not stat.S_ISSOCK(existing.st_mode) or existing.st_uid != os.getuid():
            raise SystemExit("refusing to replace an unexpected socket path")
        socket_path.unlink()
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(socket_name))
    os.chmod(socket_path, 0o600)
    server.listen(4)
    print(f"cindy hot-add controller listening on {socket_name} (mode 0600, same-uid only)",
          flush=True)

    def cleanup(_signum=None, _frame=None):
        try:
            server.close()
        finally:
            try:
                socket_path.unlink()
            except FileNotFoundError:
                pass
            os._exit(0)

    for signal_name in ("SIGTERM", "SIGINT"):
        signal.signal(getattr(signal, signal_name), cleanup)
    try:
        while True:
            connection, _ = server.accept()
            with connection:
                try:
                    handle(connection, home, args.python)
                except (OSError, ValueError, subprocess.SubprocessError):
                    send(connection, {"ok": False, "error": "partner command failed"})
    finally:
        cleanup()


if __name__ == "__main__":
    main()
