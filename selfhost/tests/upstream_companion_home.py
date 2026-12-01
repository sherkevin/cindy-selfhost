"""The pinned desktop client registers which computer runs each companion, against this server."""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import time

from aiohttp.test_utils import TestServer

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "chat"))
from server import build_app
from store import Store

REVISION = "49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815"
# The three files the desktop registration is built from, as published in v0.1.150.
SOURCES = {
    "apps/desktop/src/main/companion-cloud/homes.ts": "65bac6778c840bf4614b5a960dc42551115d39f9",
    "apps/desktop/src/main/companion-cloud/types.ts": "2b47a91da3e535c97f3fe1fc52731e0559b9e476",
    "apps/desktop/src/shared/companionCloud.ts": "69cf311d583eb2adbf749a020ee88f6fe6e51ee2",
}
ENTRY = "apps/desktop/src/main/companion-cloud/homes.ts"


def build_homes(upstream, workspace, esbuild):
    ancestry = subprocess.run(
        ["git", "-C", str(upstream), "merge-base", "--is-ancestor", REVISION, "HEAD"],
        capture_output=True, text=True,
    )
    if ancestry.returncode:
        raise ValueError(
            f"Cannot verify that this checkout descends from Cindy v0.1.150 ({REVISION}). "
            "Use the release or a descendant with the connecting Git history available locally."
        )
    for path, expected in SOURCES.items():
        source = (upstream / path).read_bytes().replace(b"\r\n", b"\n")
        blob = hashlib.sha1(f"blob {len(source)}\0".encode() + source).hexdigest()
        if blob != expected:
            raise ValueError(f"{path} differs from the upstream release")
    config = workspace / "tsconfig.json"
    config.write_text(json.dumps({"compilerOptions": {}}), encoding="utf-8")
    bundle = workspace / "homes.cjs"
    subprocess.run([
        esbuild, str(upstream / ENTRY), "--bundle", "--platform=node", "--target=node20",
        "--format=cjs", f"--tsconfig={config}", f"--outfile={bundle}", "--log-level=warning",
    ], check=True)
    return bundle


async def exercise(args, folder):
    bundle = build_homes(args.upstream.resolve(), folder, args.esbuild)
    db = folder / "homes.sqlite"
    store = Store(db)
    try:
        owner = store.auth.enroll("homes-owner@example.invalid", "Fixture owner")
        laptop = store.auth.personal_login(owner["actorId"], "laptop-a", "desktop", int(time.time()))
        desktop = store.auth.personal_login(owner["actorId"], "desktop-b", "desktop", int(time.time()))
    finally:
        store.db.close()
    cert, key = folder / "loopback.pem", folder / "loopback.key"
    subprocess.run([args.openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server = TestServer(build_app(db), host="127.0.0.1")
    await server.start_server(ssl=context)
    try:
        env = {**os.environ, "NODE_EXTRA_CA_CERTS": str(cert),
               "HOME_BASE": str(server.make_url("/v1")),
               "HOME_TOKEN_A": laptop["accessToken"],
               "HOME_TOKEN_B": desktop["accessToken"]}
        proc = await asyncio.create_subprocess_exec(
            args.node, str(HERE / "upstream_companion_home.mjs"), str(bundle),
            env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=120)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        if proc.returncode:
            raise RuntimeError(f"Companion home scenario failed: exit {proc.returncode}\n{err.decode()}")
        result = json.loads(out.decode().splitlines()[-1])
        assert result["result"] == "PASS", result
        print(json.dumps(result), flush=True)
    finally:
        await server.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", required=True, type=Path)
    parser.add_argument("--node", default="node")
    parser.add_argument("--esbuild", default="esbuild")
    parser.add_argument("--openssl", default="openssl")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="aindy-companion-home-") as directory:
        asyncio.run(exercise(args, Path(directory)))
