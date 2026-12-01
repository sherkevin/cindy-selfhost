"""The pinned mobile chat client loads and acts on group plans over the real service."""
import argparse
import asyncio
import os
from pathlib import Path
import ssl
import subprocess

from aiohttp.test_utils import TestServer
from upstream_mobile import HERE, Store, build_app, build_client


async def exercise(args):
    workspace = args.workspace.resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    bundle = build_client(args.upstream.resolve(), workspace, args.esbuild, presentation=True)
    db = workspace / "plans.sqlite"
    store = Store(db)
    try:
        owner = store.create_user("Plan owner")
        bot_a = store.register_bot(owner["actorId"],
                                   {"kind": "bot", "name": "Builder", "externalId": "build"})["id"]
        bot_b = store.register_bot(owner["actorId"],
                                   {"kind": "bot", "name": "Reviewer", "externalId": "review"})["id"]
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
               "PLAN_TEST_BASE": str(server.make_url("/v1")), "PLAN_TEST_TOKEN": owner["token"],
               "PLAN_TEST_OWNER": owner["actorId"], "PLAN_TEST_BOT_A": bot_a,
               "PLAN_TEST_BOT_B": bot_b}
        process = await asyncio.create_subprocess_exec(
            args.node, str(HERE / "upstream_plans.mjs"), str(bundle),
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=90)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        if process.returncode:
            raise RuntimeError(f"Native plan scenario failed (exit {process.returncode}): {stderr.decode()!r}")
        print(stdout.decode().strip(), flush=True)
    finally:
        await server.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", required=True, type=Path, help="Cindy v0.1.150 source checkout")
    parser.add_argument("--workspace", required=True, type=Path,
                        help="Writable directory for the bundle, database and certificate")
    parser.add_argument("--node", default="node")
    parser.add_argument("--esbuild", default="esbuild")
    parser.add_argument("--openssl", default="openssl")
    asyncio.run(exercise(parser.parse_args()))
