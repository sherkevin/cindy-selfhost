"""Exercise the Cindy v0.1.150 authentication client over TLS, with a local SMTP mailbox."""
import argparse
import asyncio
from email import policy
from email.parser import BytesParser
import hashlib
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import tempfile
from unittest.mock import patch
from uuid import uuid4

from aiohttp.test_utils import TestServer
from aiosmtpd.smtp import SMTP

HERE = Path(__file__).resolve().parent
CHAT = HERE.parent / "chat"
REVISION = "49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815"
BLOBS = {
    "client.ts": "6f6668db501d5b8cfdb125d9aef837d78ef6869c",
    "types.ts": "af0da65a03c2766bc6e0c842f1f49e0c7d5183ea",
    "emailLoginDiscovery.ts": "4147a4c394d5eed283ff47235cbccc445c8d07d2",
    "qrLoginPayload.ts": "a85c224603fd82e228d2e0d81cba12bd95a47446",
    "email.ts": "02b85450f4377c655a799be2ffb1b1924b469057",
}


def bundle_auth_client(upstream, esbuild, zod, bundle):
    root = upstream / "packages/auth-client"
    subprocess.run(["git", "-C", str(upstream), "merge-base", "--is-ancestor", REVISION, "HEAD"], check=True)
    for filename, expected in BLOBS.items():
        body = (root / "src" / filename).read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha1(f"blob {len(body)}\0".encode() + body).hexdigest() != expected:
            raise ValueError(f"The authentication client file {filename} differs from its release")
    package = zod or root / "node_modules/zod"
    if not (package / "package.json").is_file():
        raise ValueError("Install zod@4.3.6 and supply its directory using --zod if outside the upstream workspace")
    if json.loads((package / "package.json").read_text(encoding="utf-8"))["version"] != "4.3.6":
        raise ValueError("The upstream auth-client lockfile specifies zod@4.3.6")
    entry = bundle.with_name("auth-entry.mjs")
    desktop_qr = root / "src/desktopQrLoginPayload.ts"
    lines = [
        f"export {{ CindyAuthClient, AuthApiError }} from {json.dumps((root / 'src/client.ts').as_posix())};\n",
        f"export {{ encodeQrLoginUrl, decodeQrLoginUrl }} from {json.dumps((root / 'src/qrLoginPayload.ts').as_posix())};\n",
        f"export {{ discoverEmailLogin }} from {json.dumps((root / 'src/emailLoginDiscovery.ts').as_posix())};\n",
    ]
    desktop_qr_client = root / "src/desktopQrLogin.ts"
    if desktop_qr.is_file():
        lines.append(
            f"export {{ encodeDesktopQrLoginUrl, decodeDesktopQrLoginUrl }} from {json.dumps(desktop_qr.as_posix())};\n"
        )
    if desktop_qr_client.is_file():
        lines.append(
            f"export {{ DesktopQrLoginClient }} from {json.dumps(desktop_qr_client.as_posix())};\n"
        )
    entry.write_text("".join(lines), encoding="utf-8")
    subprocess.run([esbuild, str(entry), "--bundle", "--platform=node",
                    "--format=cjs", f"--alias:zod={package.resolve()}", f"--outfile={bundle}",
                    "--log-level=warning"], check=True)


class FixtureMailbox:
    def __init__(self, address):
        self.address = address
        self.delivery = asyncio.get_running_loop().create_future()

    async def handle_DATA(self, _server, _session, envelope):
        if envelope.rcpt_tos != [self.address] or self.delivery.done():
            return "550 Unknown recipient or duplicate fixture delivery"
        parsed = BytesParser(policy=policy.default).parsebytes(envelope.original_content)
        part = parsed.get_body(preferencelist=("plain",))
        codes = re.findall(r"(?<!\d)\d{6}(?!\d)", part.get_content() if part else "")
        if len(set(codes)) != 1:
            return "550 Expected one verification code"
        self.delivery.set_result(codes[0])
        return "250 Accepted"


async def deliver_and_wait(proc, delivery):
    finished = asyncio.create_task(proc.wait())
    try:
        ready, _ = await asyncio.wait([finished, delivery], timeout=15, return_when=asyncio.FIRST_COMPLETED)
        if finished in ready:
            raise RuntimeError(f"Upstream auth client exited before SMTP delivery (exit {proc.returncode})")
        if delivery not in ready:
            raise TimeoutError("No verification email arrived at the loopback fixture within 15 seconds")
        proc.stdin.write((delivery.result() + "\n").encode())
        await proc.stdin.drain()
        proc.stdin.close()
        if await asyncio.wait_for(finished, timeout=20):
            raise RuntimeError(f"Upstream auth client returned exit {proc.returncode}")
    finally:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()


async def exercise(args, workspace):
    bundle = workspace / "auth.cjs"
    bundle_auth_client(args.upstream.resolve(), args.esbuild, args.zod, bundle)
    cert, key = workspace / "loopback.pem", workspace / "loopback.key"
    subprocess.run([args.openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)

    recipient = f"fixture-{uuid4().hex}@example.invalid"
    mailbox = FixtureMailbox(recipient)
    loop = asyncio.get_running_loop()
    listener = await loop.create_server(lambda: SMTP(mailbox, loop=loop), "127.0.0.1", 0)
    async with listener:
        smtp_env = {"OPEN_CINDY_SMTP_HOST": "127.0.0.1",
                    "OPEN_CINDY_SMTP_PORT": str(listener.sockets[0].getsockname()[1]),
                    "OPEN_CINDY_SMTP_MODE": "loopback", "OPEN_CINDY_SMTP_FROM": "login@example.invalid",
                    "OPEN_CINDY_SMTP_USER": "", "OPEN_CINDY_SMTP_PASSWORD": "",
                    "OPEN_CINDY_AUTH_REGION": "global"}
        with patch.dict(os.environ, smtp_env):
            sys.path.insert(0, str(CHAT))
            from server import build_app
            db = workspace / "auth.sqlite"
            subprocess.run([sys.executable, str(CHAT / "server.py"), "--db", str(db), "init-email",
                            recipient, "Isolated login fixture"], check=True, stdout=subprocess.DEVNULL)
            server = TestServer(build_app(db), host="127.0.0.1")
            await server.start_server(ssl=context)
            try:
                env = {**os.environ, "AUTH_TEST_API": str(server.make_url("/")),
                       "AUTH_TEST_CHAT": str(server.make_url("/")), "AUTH_TEST_EMAIL": recipient,
                       "NODE_EXTRA_CA_CERTS": str(cert)}
                proc = await asyncio.create_subprocess_exec(
                    "node", str(HERE / "upstream_auth.mjs"), str(bundle), env=env,
                    stdin=asyncio.subprocess.PIPE)
                await deliver_and_wait(proc, mailbox.delivery)
            finally:
                await server.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", required=True, type=Path)
    parser.add_argument("--esbuild", default="esbuild")
    parser.add_argument("--openssl", default="openssl")
    parser.add_argument("--zod", type=Path, help="Path to the zod@4.3.6 package directory")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="cindy-upstream-auth-") as work:
        asyncio.run(exercise(args, Path(work)))
