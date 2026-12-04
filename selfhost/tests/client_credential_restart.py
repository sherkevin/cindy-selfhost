"""A signed-in client reloads its keyring-backed credential after a restart.

The client is the Host's real safeStorage boundary over an isolated GNOME
Keyring, together with the unmodified v0.1.150 auth client. The scenario signs
in through the loopback service, restarts the client process and the service,
renews the stored credential, has the service revoke it, and verifies the same
address again: the account and chat actor must stay the same. It also checks
that an unreadable keyring fails closed instead of falling back to plaintext.

The keyring lives in a private D-Bus session and a fresh XDG_DATA_HOME, so no
developer keyring, profile or real account is read. Run from the repository
root; the script re-executes itself under dbus-run-session when needed.
"""
import argparse
import asyncio
import base64
import hashlib
import json
import os
import platform
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from aiosmtpd.smtp import SMTP

from upstream_auth import BLOBS, CHAT, REVISION
from upstream_credential_recovery import CodeMailbox, Service, free_port

HERE = Path(__file__).resolve().parent
SCENARIO = HERE / "client_credential_restart.mjs"
BUS_MARKER = "D06_CLIENT_CREDENTIAL_PRIVATE_BUS"
KEYRING_SCHEMA = "chrome_libsecret_os_crypt_password_v2"
KEYRING_PASSWORD = "d06-client-credential-fixture"


def in_private_bus():
    return os.environ.get(BUS_MARKER) == "1"


def relaunch_in_private_bus(argv):
    tool = shutil.which("dbus-run-session")
    if not tool:
        raise SystemExit("dbus-run-session is required for the isolated keyring")
    env = {**os.environ, BUS_MARKER: "1"}
    command = [tool, "--", sys.executable, "-B", str(Path(__file__).resolve()), *argv]
    return subprocess.run(command, env=env).returncode


def require_keyring_tools(secret_tool):
    if not shutil.which("gnome-keyring-daemon"):
        raise SystemExit("gnome-keyring-daemon is required for the isolated keyring")
    tool = secret_tool or shutil.which("secret-tool")
    if not tool:
        raise SystemExit("secret-tool is required; install libsecret-tools or pass --secret-tool")
    return tool


def start_keyring(workspace, secret_tool):
    """Create and unlock a fresh login keyring, then provision its OSCrypt secret."""
    data = workspace / "keyring-data"
    env = {**os.environ, "XDG_DATA_HOME": str(data)}
    started = subprocess.run(
        ["gnome-keyring-daemon", "--unlock", "--components=secrets"],
        input=KEYRING_PASSWORD + "\n", text=True, env=env, capture_output=True,
    )
    if started.returncode != 0:
        raise RuntimeError("The isolated keyring did not start: " + started.stderr.strip())
    keyring_secret = secrets.token_urlsafe(32)
    application = "CindyD06-" + secrets.token_hex(4)
    attributes = ["application", application, "xdg:schema", KEYRING_SCHEMA]
    stored = subprocess.run(
        [secret_tool, "store", "--label=Cindy D06 credential recovery", *attributes],
        input=keyring_secret + "\n", text=True, env=env, capture_output=True,
    )
    if stored.returncode != 0:
        raise RuntimeError("The isolated keyring rejected the fixture secret: " + stored.stderr.strip())
    looked_up = subprocess.run(
        [secret_tool, "lookup", *attributes], text=True, env=env, capture_output=True,
    )
    if looked_up.returncode != 0 or looked_up.stdout.strip() != keyring_secret:
        raise RuntimeError("The isolated keyring did not return the fixture secret")
    return env, application, keyring_secret


def verify_release_files(upstream):
    root = upstream / "packages/auth-client"
    ancestors = subprocess.run(
        ["git", "-C", str(upstream), "merge-base", "--is-ancestor", REVISION, "HEAD"],
        capture_output=True,
    )
    if ancestors.returncode != 0:
        raise SystemExit("The upstream worktree does not contain the pinned v0.1.150 release")
    for filename, expected in BLOBS.items():
        body = (root / "src" / filename).read_bytes().replace(b"\r\n", b"\n")
        actual = hashlib.sha1(f"blob {len(body)}\0".encode() + body).hexdigest()
        if actual != expected:
            raise SystemExit(f"The authentication client file {filename} differs from its release")
    release_session = subprocess.run(
        ["git", "-C", str(upstream), "show", f"{REVISION}:packages/auth-client/src/sessionRealm.ts"],
        check=True, capture_output=True,
    ).stdout.replace(b"\r\n", b"\n")
    worktree_session = (root / "src/sessionRealm.ts").read_bytes().replace(b"\r\n", b"\n")
    if release_session != worktree_session:
        raise SystemExit("The session-record schema differs from the pinned release")


def build_client_bundle(upstream, esbuild, zod, out):
    """Bundle the release auth client and the Host's real credential/adoption code."""
    verify_release_files(upstream)
    entry = out.with_name("client-entry.mjs")
    entry.write_text(
        "export { CindyAuthClient, AuthApiError, parseAuthSessionRecord } from "
        f"{json.dumps((upstream / 'packages/auth-client/src/index.ts').as_posix())};\n"
        "export { createCredentialStore, SafeStorageUnavailableError } from "
        f"{json.dumps((upstream / 'apps/host/src/credentials/store.mjs').as_posix())};\n"
        "export { readAdoptedSessionState } from "
        f"{json.dumps((upstream / 'apps/host/src/credentials/session.mjs').as_posix())};\n"
        "export { getOrCreateHostDeviceId, serializeHostSession } from "
        f"{json.dumps((upstream / 'apps/host/src/auth/device-identity.mjs').as_posix())};\n"
        "export { refreshHostSession, hostAccountVaultLock } from "
        f"{json.dumps((upstream / 'apps/host/src/auth/refresh.mjs').as_posix())};\n"
        "export { AUTH_SESSION_KEY } from "
        f"{json.dumps((upstream / 'apps/desktop/src/main/authCredentialKeys.ts').as_posix())};\n",
        encoding="utf-8",
    )
    subprocess.run([
        esbuild, str(entry), "--bundle", "--platform=node", "--format=esm",
        f"--alias:@cindy/auth-client={(upstream / 'packages/auth-client/src/index.ts').as_posix()}",
        f"--alias:zod={Path(zod).resolve().as_posix()}",
        "--alias:@cindy/maker-shared/brand-identity="
        f"{(upstream / 'packages/maker-shared/src/brandIdentity.ts').as_posix()}",
        f"--outfile={out}", "--log-level=warning",
    ], check=True)


def session_ciphertext(profile):
    return profile / "safe-storage" / "cindy_auth_session_v1.enc"


def assert_ciphertext(profile):
    path = session_ciphertext(profile)
    if not path.is_file():
        raise AssertionError("The keyring-backed session record was not written")
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode != 0o600:
        raise AssertionError(f"The session record has mode {mode:o}, expected 600")
    prefix = base64.b64decode(path.read_text(encoding="utf-8"))[:3]
    if prefix != b"v11":
        raise AssertionError("The session record is not the Desktop safeStorage layout")
    return {"mode": "600", "safeStoragePayload": True}


async def run_phase(args, bundle, phase, env, mailbox, timing):
    process = await asyncio.create_subprocess_exec(
        args.node, str(SCENARIO), str(bundle), phase,
        env={**os.environ, **env}, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    result = None
    deadline = time.monotonic() + 120
    try:
        while result is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"The {phase} phase did not finish")
            line = await asyncio.wait_for(process.stdout.readline(), timeout=remaining)
            if not line:
                raise RuntimeError(f"The {phase} phase stopped early")
            message = json.loads(line)
            if message.get("need") == "code":
                if phase == "login":
                    timing["code_requested_at"] = time.monotonic()
                code = await asyncio.wait_for(mailbox.codes.get(), timeout=20)
                process.stdin.write((code + "\n").encode())
                await process.stdin.drain()
            elif "result" in message:
                result = message
    finally:
        if process.stdin and not process.stdin.is_closing():
            process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), timeout=30)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
        if process.returncode != 0:
            detail = (await process.stderr.read()).decode(errors="replace").strip()
            raise RuntimeError(f"The {phase} phase failed ({process.returncode}): {detail}")
    if result is None:
        raise RuntimeError(f"The {phase} phase returned no result")
    return result


def revoke_sessions(db, actor):
    command = [sys.executable, str(CHAT / "server.py"), "--db", str(db), "revoke-sessions", actor]
    for attempt in range(10):
        done = subprocess.run(command, capture_output=True, text=True)
        if done.returncode == 0:
            return json.loads(done.stdout)
        if "locked" not in done.stderr.lower() or attempt == 9:
            raise RuntimeError("Could not revoke the fixture's sessions: " + done.stderr.strip())
        time.sleep(0.5)


async def exercise(args, workspace):
    bundle = workspace / "client.mjs"
    build_client_bundle(args.upstream.resolve(), args.esbuild, args.zod, bundle)
    email = f"client-credential-{uuid4().hex}@example.invalid"
    db = workspace / "client.sqlite"
    enrolled = subprocess.run(
        [sys.executable, str(CHAT / "server.py"), "--db", str(db), "init-email", email, "Credential fixture"],
        check=True, capture_output=True, text=True,
    )
    actor = json.loads(enrolled.stdout)["actorId"]
    mailbox = CodeMailbox()
    loop = asyncio.get_running_loop()
    listener = await loop.create_server(lambda: SMTP(mailbox, loop=loop), "127.0.0.1", 0)
    async with listener:
        server_env = {
            **os.environ,
            "OPEN_CINDY_SMTP_HOST": "127.0.0.1",
            "OPEN_CINDY_SMTP_PORT": str(listener.sockets[0].getsockname()[1]),
            "OPEN_CINDY_SMTP_MODE": "loopback",
            "OPEN_CINDY_SMTP_FROM": "login@example.invalid",
            "OPEN_CINDY_SMTP_USER": "",
            "OPEN_CINDY_SMTP_PASSWORD": "",
            "OPEN_CINDY_AUTH_REGION": "global",
        }
        port = free_port()
        service = Service(db, port, server_env)
        await service.start()
        try:
            base = f"http://127.0.0.1:{port}"
            profile = workspace / "profile"
            client_env = {
                "AUTH_TEST_API": base,
                "AUTH_TEST_CHAT": base,
                "AUTH_TEST_EMAIL": email,
                "AUTH_TEST_PROFILE": str(profile),
                "CINDY_HOST_KEYRING_APPLICATION": args.keyring_application,
            }
            phases = []
            timing = {}

            async def phase(name, **extra):
                result = await run_phase(args, bundle, name, {**client_env, **extra}, mailbox, timing)
                phases.append({"phase": name,
                               **{key: value for key, value in result.items() if key != "accountTag"}})
                return result

            signed_in = await phase("login")
            ciphertext = assert_ciphertext(profile)

            await service.stop()
            await service.start()
            reloaded = await phase("reload", AUTH_TEST_ACCOUNT_TAG=signed_in["accountTag"])
            revoked = revoke_sessions(db, actor)
            if revoked.get("sessionsRevoked", 0) < 1:
                raise AssertionError("The fixture sign-in was not revoked")

            elapsed = time.monotonic() - timing["code_requested_at"]
            await asyncio.sleep(max(0.0, args.code_cooldown - elapsed))
            reverified = await phase("lapsed", AUTH_TEST_ACCOUNT_TAG=signed_in["accountTag"])
            final = await phase("final", AUTH_TEST_ACCOUNT_TAG=signed_in["accountTag"])
            unavailable = await phase(
                "unavailable",
                AUTH_TEST_MISSING_KEYRING_APPLICATION=args.keyring_application + "-missing",
            )

            if reloaded.get("adopted") is not True or reloaded.get("rotated") is not True:
                raise AssertionError("The restarted client did not adopt and renew the stored session")
            if reverified.get("sameAccount") is not True:
                raise AssertionError("Re-verification did not keep the account")
            if final.get("sameAccount") is not True:
                raise AssertionError("The re-verified session did not survive another client restart")
            if unavailable.get("failClosed") is not True:
                raise AssertionError("An unreadable keyring did not fail closed")
            if not (workspace / "keyring-data").is_dir():
                raise AssertionError("The keyring data was not isolated in the workspace")

            evidence = {
                "observedDate": time.strftime("%Y-%m-%d", time.localtime()),
                "scope": "A signed-in Host client over an isolated GNOME Keyring in a private D-Bus "
                         "session, restarted as a new process against the real loopback service; "
                         "the Electron GUI, macOS/Windows credential stores and lost-mailbox "
                         "recovery were not exercised",
                "client": "unmodified @cindy/auth-client v0.1.150 and the Host safeStorage "
                          "credential store/adoption/refresh path",
                "environment": {
                    "os": platform.system(),
                    "python": platform.python_version(),
                    "node": subprocess.run([args.node, "--version"], capture_output=True, text=True).stdout.strip(),
                    "keyring": "GNOME Keyring Secret Service, fresh login collection in a private D-Bus session",
                    "credentialFormat": "Desktop safeStorage v11 ciphertext, mode 600",
                },
                "phases": phases,
                "checks": {
                    "ciphertext": ciphertext,
                    "clientRestartReloadsCredential": True,
                    "serviceRestartKeepsSession": True,
                    "refreshRotates": True,
                    "revokedSignInIsDefinitive401": True,
                    "reverificationKeepsAccount": True,
                    "chatActorStable": True,
                    "missingKeyringFailsClosed": True,
                },
                "result": "PASS",
                "notCovered": [
                    "Electron desktop GUI and its safeStorage call",
                    "macOS Keychain and Windows DPAPI credential stores",
                    "account recovery after losing the mailbox (second address or recovery key)",
                    "organization SSO and account switching",
                ],
            }
            if args.evidence:
                Path(args.evidence).write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(evidence), flush=True)
            return evidence
        finally:
            await service.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", required=True, type=Path,
                        help="checkout containing the pinned v0.1.150 client sources")
    parser.add_argument("--node", default="node")
    parser.add_argument("--esbuild", required=True)
    parser.add_argument("--zod", required=True, type=Path)
    parser.add_argument("--secret-tool", default=None,
                        help="libsecret secret-tool executable (defaults to PATH)")
    parser.add_argument("--code-cooldown", type=float, default=62.0,
                        help="seconds to wait for the service's one-code-per-minute limit")
    parser.add_argument("--evidence", type=Path,
                        help="write the machine-readable result to this path")
    args = parser.parse_args()
    args.upstream = args.upstream.resolve()
    if not args.node.endswith("node") and not Path(args.node).is_file():
        raise SystemExit("--node must point to a Node executable")
    if not in_private_bus():
        raise SystemExit(relaunch_in_private_bus(sys.argv[1:]))
    secret_tool = require_keyring_tools(args.secret_tool)
    if secret_tool:
        os.environ["PATH"] = str(Path(secret_tool).resolve().parent) + os.pathsep + os.environ.get("PATH", "")
    with tempfile.TemporaryDirectory(prefix="aindy-client-credential-") as folder:
        workspace = Path(folder)
        _keyring_env, application, _secret = start_keyring(workspace, secret_tool)
        args.keyring_application = application
        asyncio.run(exercise(args, workspace))


if __name__ == "__main__":
    main()
