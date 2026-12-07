"""Exercise the single-IP Caddy config, original personal login and original mobile chat."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import tempfile
import time
from unittest.mock import patch

from aiohttp import ClientSession, TCPConnector
from aiohttp.test_utils import TestServer
from aiosmtpd.smtp import SMTP

from upstream_auth import FixtureMailbox, bundle_auth_client, deliver_and_wait
from upstream_mobile import Store, build_app, build_client
from auth import REFRESH_SECONDS
from store import uid

HERE = Path(__file__).resolve().parent


async def verify(args, temp):
    root = HERE.parents[1]
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    origin = f"https://127.0.0.1:{port}"
    cert, key = temp / "edge.pem", temp / "edge.key"
    subprocess.run([args.openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    bundle_auth_client(root, args.esbuild, args.zod, temp / "auth.cjs")
    mobile = build_client(root, temp, args.esbuild)
    recipient = "edge-fixture@example.invalid"
    mailbox = FixtureMailbox(recipient)
    loop = asyncio.get_running_loop()
    smtp = await loop.create_server(lambda: SMTP(mailbox, loop=loop), "127.0.0.1", 0)
    async with smtp:
        env = {"OPEN_CINDY_SMTP_HOST": "127.0.0.1", "OPEN_CINDY_SMTP_MODE": "loopback",
               "OPEN_CINDY_SMTP_FROM": "selfhost@example.invalid",
               "OPEN_CINDY_SMTP_USER": "", "OPEN_CINDY_SMTP_PASSWORD": "",
               "OPEN_CINDY_AUTH_REGION": "global", "OPEN_CINDY_SMTP_PORT": str(smtp.sockets[0].getsockname()[1])}
        with patch.dict(os.environ, env):
            db = temp / "state.sqlite"
            store = Store(db)
            try:
                login_actor = store.auth.enroll(recipient, "Edge login tester")["actorId"]
                owner = store.create_user("Group owner")
                now = int(time.time())
                with store.transaction(True):
                    web_session = store.auth.issue(
                        uid(), login_actor, "edge-web", now, now + REFRESH_SECONDS,
                        client="web", method="email",
                    )
            finally:
                store.db.close()
            backend = TestServer(build_app(db), host="127.0.0.1")
            async with backend:
                # TestServer's context enters the real HTTP listener.
                out = temp / "site"
                subprocess.run(["node", str(HERE.parent / "deploy/prepare-edge.mjs"), "--origin", origin,
                                "--out", str(out), "--chat-port", str(backend.port)], check=True)
                child_env = {**os.environ, "CINDY_EDGE_CERT_FILE": cert.as_posix(), "CINDY_EDGE_KEY_FILE": key.as_posix(),
                             "XDG_CONFIG_HOME": str(temp), "XDG_DATA_HOME": str(temp),
                             "APPDATA": str(temp), "LOCALAPPDATA": str(temp)}
                with (temp / "caddy.log").open("wb") as log:
                    subprocess.run([args.caddy, "validate", "--config", "Caddyfile"], cwd=out, env=child_env,
                                   check=True, stdout=log, stderr=log)
                    proxy = await asyncio.create_subprocess_exec(args.caddy, "run", "--config", "Caddyfile",
                                                                 cwd=out, env=child_env, stdout=log, stderr=log)
                    try:
                        ctx = ssl.create_default_context(cafile=str(cert))
                        async with ClientSession(connector=TCPConnector(ssl=ctx)) as client:
                            for _ in range(80):
                                if proxy.returncode is not None:
                                    raise RuntimeError("Caddy exited before accepting requests")
                                try:
                                    async with client.get(origin + "/global/endpoint.json") as response:
                                        assert response.status == 200
                                        manifest = await response.json()
                                    break
                                except OSError:
                                    await asyncio.sleep(0.1)
                            else:
                                raise TimeoutError("No response from the isolated HTTPS listener")
                            assert manifest["authApiBaseUrl"] == origin + "/global/auth"
                            assert manifest["chatApiBaseUrl"] == origin
                            for path in ["/cn/endpoint.json", "/global/auth/selfhost/v1/runner/claim",
                                         "/edge.key", "/mcp", "/chat-invite/example"]:
                                async with client.get(origin + path) as res:
                                    assert res.status == 404, (path, res.status)
                            async with client.get(origin + "/v1/me") as res:
                                assert res.status == 401
                        common = {**os.environ, "NODE_EXTRA_CA_CERTS": str(cert)}
                        resolver = await asyncio.create_subprocess_exec("node", str(HERE / "edge_manifest.mjs"),
                                origin, str(temp), args.esbuild, env=common)
                        if await resolver.wait():
                            raise RuntimeError("Native manifest verification failed")
                        proc = await asyncio.create_subprocess_exec("node", str(HERE / "upstream_auth.mjs"),
                                str(temp / "auth.cjs"), env={**common, "AUTH_TEST_API": manifest["authApiBaseUrl"],
                                "AUTH_TEST_CHAT": origin, "AUTH_TEST_EMAIL": recipient, "AUTH_TEST_QR": "1",
                                "AUTH_TEST_WEB_TOKEN": web_session["accessToken"]}, stdin=asyncio.subprocess.PIPE)
                        await deliver_and_wait(proc, mailbox.delivery)
                        proc = await asyncio.create_subprocess_exec("node", str(HERE / "upstream_mobile.mjs"),
                                str(mobile), env={**common, "MOBILE_TEST_BASE": origin + "/v1",
                                "MOBILE_TEST_TOKEN": owner["token"], "MOBILE_TEST_OWNER": owner["actorId"]})
                        try:
                            if await asyncio.wait_for(proc.wait(), 45):
                                raise RuntimeError("Original mobile HTTP/WSS checks failed")
                        finally:
                            if proc.returncode is None:
                                proc.kill()
                                await proc.wait()
                    finally:
                        if proxy.returncode is None:
                            proxy.terminate()
                        await proxy.wait()
    print(json.dumps({"result": "PASS", "binding": "IPv4 loopback only", "tls": "IP SAN, explicit client trust",
                      "identityRegion": "global", "unservedPathsRejected": 5, "unauthenticatedChat": 401}))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--caddy", default="caddy")
    cli.add_argument("--openssl", default="openssl")
    cli.add_argument("--esbuild", default="esbuild")
    cli.add_argument("--zod", type=Path)
    with tempfile.TemporaryDirectory(prefix="cindy-owned-edge-") as temp_dir:
        asyncio.run(verify(cli.parse_args(), Path(temp_dir)))
