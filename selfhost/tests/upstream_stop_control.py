"""The pinned mobile chat client stops a queued and a running companion turn."""
import argparse
import asyncio
import os
from pathlib import Path
import ssl
import subprocess
import tempfile

from aiohttp.test_utils import TestServer
from upstream_mobile import HERE, Store, build_app, build_client


async def exercise(args, workspace):
    bundle = build_client(args.upstream.resolve(), workspace, args.esbuild)
    db = workspace / "stop.sqlite"
    store = Store(db)
    try:
        owner = store.create_user("Stop control owner")
        bot = store.register_bot(owner["actorId"], {"kind": "bot", "name": "Lead", "externalId": "lead"})["id"]
    finally:
        store.db.close()
    cert, key = workspace / "loopback.pem", workspace / "loopback.key"
    subprocess.run([args.openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server = TestServer(build_app(db), host="127.0.0.1")
    await server.start_server(ssl=context)
    try:
        env = {**os.environ, "NODE_EXTRA_CA_CERTS": str(cert),
               "STOP_TEST_BASE": str(server.make_url("/v1")), "STOP_TEST_TOKEN": owner["token"],
               "STOP_TEST_OWNER": owner["actorId"], "STOP_TEST_BOT": bot}
        process = await asyncio.create_subprocess_exec(args.node, str(HERE / "upstream_stop_control.mjs"), str(bundle),
                                                       env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=60)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        if process.returncode:
            raise RuntimeError(f"Native stop scenario failed (exit {process.returncode}): {stderr.decode()!r}")
        print(stdout.decode().strip(), flush=True)
    finally:
        await server.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", required=True, type=Path, help="Cindy v0.1.150 source checkout")
    parser.add_argument("--node", default="node")
    parser.add_argument("--esbuild", default="esbuild")
    parser.add_argument("--openssl", default="openssl")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="aindy-stop-") as folder:
        asyncio.run(exercise(args, Path(folder)))
