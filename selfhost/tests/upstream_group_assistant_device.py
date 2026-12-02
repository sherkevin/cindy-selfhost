"""Exercise §9 device binding with the pinned, unmodified mobile client."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import ssl
import subprocess
import tempfile
import time

from aiohttp.test_utils import TestServer
from upstream_mobile import HERE, Store, build_app, build_client


async def exercise(args, folder):
    # The deployment declares both the group Cindy and its per-member computer choice.
    os.environ["AINDY_GROUP_ASSISTANT"] = "1"
    os.environ["AINDY_GROUP_ASSISTANT_DEVICE"] = "1"
    bundle = build_client(args.upstream.resolve(), folder, args.esbuild, presentation=True)
    db = folder / "chat.sqlite"
    store = Store(db)
    try:
        owner = store.create_user("Device owner")
        guest = store.create_user("Device guest")
        for account in (owner, guest):
            # A signed-in account has an email identity; `create_user` makes only the chat actor.
            store.auth.enroll(account["actorId"] + "@example.test", actor=account["actorId"])

        def session(account, device):
            stamp = int(time.time())
            return store.auth.issue(secrets.token_hex(16), account["actorId"], device,
                                    stamp, stamp + 3600)["accessToken"]
        owner["devices"] = {"a": session(owner, "device-a"), "b": session(owner, "device-b")}
    finally:
        store.db.close()
    cert, key = folder / "loopback.pem", folder / "loopback.key"
    subprocess.run([args.openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    server = TestServer(build_app(db, share_config=(secrets.token_bytes(32), {"global": "https://127.0.0.1"})),
                        host="127.0.0.1")
    await server.start_server(ssl=tls)
    try:
        env = {**os.environ, "NODE_EXTRA_CA_CERTS": str(cert), "AINDY_MODE_BASE": str(server.make_url("/v1")),
               "AINDY_MODE_FIXTURES": json.dumps([owner, guest])}
        proc = await asyncio.create_subprocess_exec(args.node, str(HERE / "upstream_group_assistant_device.mjs"), str(bundle), env=env)
        try:
            if await asyncio.wait_for(proc.wait(), timeout=180):
                raise RuntimeError(f"Native group assistant device failed (exit {proc.returncode})")
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
    finally:
        await server.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", required=True, type=Path)
    parser.add_argument("--node", default="node")
    parser.add_argument("--esbuild", default="esbuild")
    parser.add_argument("--openssl", default="openssl")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="aindy-assistant-device-") as directory:
        asyncio.run(exercise(args, Path(directory)))
