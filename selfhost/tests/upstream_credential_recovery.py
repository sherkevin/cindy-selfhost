"""The pinned auth client keeps its account through a real service restart and re-verification."""
import argparse
import asyncio
from email import policy
from email.parser import BytesParser
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

import aiohttp
from aiosmtpd.smtp import SMTP
from upstream_auth import bundle_auth_client, CHAT, HERE


class CodeMailbox:
    """Every delivered sign-in code waits here until the scenario asks for one."""

    def __init__(self):
        self.codes = asyncio.Queue()

    async def handle_DATA(self, _server, _session, envelope):
        parsed = BytesParser(policy=policy.default).parsebytes(envelope.original_content)
        part = parsed.get_body(preferencelist=("plain",))
        found = re.findall(r"(?<!\d)\d{6}(?!\d)", part.get_content() if part else "")
        if len(set(found)) != 1:
            return "550 Expected one verification code"
        self.codes.put_nowait(found[0])
        return "250 Accepted"


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Service:
    """One real server process over one database; stopping it does not touch the database."""

    def __init__(self, db, port, env):
        self.db, self.port, self.env, self.process = db, port, env, None

    async def start(self):
        self.process = await asyncio.create_subprocess_exec(
            sys.executable, str(CHAT / "server.py"), "--db", str(self.db), "serve", "--port", str(self.port),
            env=self.env, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        await self.wait_ready()

    async def wait_ready(self, timeout=20):
        deadline = time.monotonic() + timeout
        async with aiohttp.ClientSession() as session:
            while time.monotonic() < deadline:
                if self.process.returncode is not None:
                    raise RuntimeError(f"Service exited before listening: {await self.process.stderr.read()!r}")
                try:
                    async with session.get(f"http://127.0.0.1:{self.port}/api/auth/providers") as response:
                        if response.status == 200:
                            return
                except aiohttp.ClientError:
                    pass
                await asyncio.sleep(0.1)
        raise RuntimeError("Service did not answer on its loopback port")

    async def stop(self):
        if self.process and self.process.returncode is None:
            self.process.terminate()
        if self.process:
            await asyncio.wait_for(self.process.wait(), timeout=20)
            self.process = None


async def exercise(args, workspace):
    bundle = workspace / "auth.cjs"
    bundle_auth_client(args.upstream.resolve(), args.esbuild, args.zod, bundle)
    email = f"recovery-{uuid4().hex}@example.invalid"
    db = workspace / "recovery.sqlite"
    subprocess.run([sys.executable, str(CHAT / "server.py"), "--db", str(db), "init-email",
                    email, "Recovery fixture"], check=True, stdout=subprocess.DEVNULL)
    mailbox = CodeMailbox()
    loop = asyncio.get_running_loop()
    listener = await loop.create_server(lambda: SMTP(mailbox, loop=loop), "127.0.0.1", 0)
    async with listener:
        env = {**os.environ,
               "OPEN_CINDY_SMTP_HOST": "127.0.0.1",
               "OPEN_CINDY_SMTP_PORT": str(listener.sockets[0].getsockname()[1]),
               "OPEN_CINDY_SMTP_MODE": "loopback", "OPEN_CINDY_SMTP_FROM": "login@example.invalid",
               "OPEN_CINDY_SMTP_USER": "", "OPEN_CINDY_SMTP_PASSWORD": "",
               "OPEN_CINDY_AUTH_REGION": "global"}
        port = free_port()
        service = Service(db, port, env)
        await service.start()
        try:
            base = f"http://127.0.0.1:{port}"
            process = await asyncio.create_subprocess_exec(
                args.node, str(HERE / "upstream_credential_recovery.mjs"), str(bundle),
                env={**env, "AUTH_TEST_API": base, "AUTH_TEST_CHAT": base, "AUTH_TEST_EMAIL": email},
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            result = None
            try:
                while True:
                    line = await asyncio.wait_for(process.stdout.readline(), timeout=90)
                    if not line:
                        raise RuntimeError(f"Scenario stopped early: {await process.stderr.read()!r}")
                    message = json.loads(line)
                    need = message.get("need")
                    if need == "code":
                        code = await asyncio.wait_for(mailbox.codes.get(), timeout=20)
                        process.stdin.write((code + "\n").encode())
                        await process.stdin.drain()
                    elif need == "restart":
                        await service.stop()
                        await service.start()
                        process.stdin.write(b"ok\n")
                        await process.stdin.drain()
                    else:
                        result = message
                        break
            finally:
                if process.stdin and not process.stdin.is_closing():
                    process.stdin.close()
                if await asyncio.wait_for(process.wait(), timeout=30):
                    raise RuntimeError(f"Scenario returned exit {process.returncode}: {await process.stderr.read()!r}")
            assert result and result["result"] == "PASS", result
            print(json.dumps(result), flush=True)
        finally:
            await service.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", required=True, type=Path)
    parser.add_argument("--node", default="node")
    parser.add_argument("--esbuild", default="esbuild")
    parser.add_argument("--zod", type=Path)
    args = parser.parse_args()
    if not args.node.endswith("node") and not Path(args.node).is_file():
        raise SystemExit("--node must point to a Node executable")
    with tempfile.TemporaryDirectory(prefix="aindy-credential-recovery-") as folder:
        asyncio.run(exercise(args, Path(folder)))
