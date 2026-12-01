"""Unmodified upstream mobile client, two synthetic accounts, real HTTPS/WSS sync."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import ssl
import subprocess
import tempfile

from aiohttp.test_utils import TestServer
from upstream_mobile import HERE, Store, build_app, build_client

async def exercise(args, folder):
    bundle = build_client(args.upstream.resolve(), folder, args.esbuild)
    db = folder / "chat.sqlite"
    store = Store(db)
    try:
        accounts = [store.create_user(n) for n in ("Sync owner", "Sync guest")]
    finally:
        store.db.close()
    cert, key = folder / "loopback.pem", folder / "loopback.key"
    subprocess.run([args.openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    server = TestServer(build_app(db, share_config=(secrets.token_bytes(32), {"global":"https://127.0.0.1"})), host="127.0.0.1")
    await server.start_server(ssl=tls)
    try:
        env = {**os.environ, "NODE_EXTRA_CA_CERTS": str(cert),
               "AINDY_SYNC_BASE": str(server.make_url("/v1")), "AINDY_SYNC_FIXTURES": json.dumps(accounts)}
        proc = await asyncio.create_subprocess_exec(args.node, str(HERE / {"sync":"upstream_sync.mjs","members":"upstream_members.mjs","lifecycle":"upstream_lifecycle.mjs"}[args.scenario]), str(bundle), env=env)
        try:
            if await asyncio.wait_for(proc.wait(), timeout=90):
                raise RuntimeError(f"Native client sync failed (exit {proc.returncode})")
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
    finally:
        await server.close()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", required=True, type=Path)
    parser.add_argument("--scenario", choices=("sync","members","lifecycle"), default="sync")
    parser.add_argument("--node", default="node")
    parser.add_argument("--esbuild", default="esbuild")
    parser.add_argument("--openssl", default="openssl")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="aindy-sync-") as directory:
        asyncio.run(exercise(args, Path(directory)))
