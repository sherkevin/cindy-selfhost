"""Exercise the unmodified mobile invite methods and their public HTTPS landing page."""
import argparse
import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import secrets
import ssl
import subprocess
import tempfile
from urllib.parse import urlsplit

from aiohttp.test_utils import TestServer, unused_port
from playwright.async_api import async_playwright
from upstream_mobile import HERE, Store, build_app, build_client


async def exercise(args,folder):
    bundle = build_client(args.upstream.resolve(),folder,args.esbuild,invitations=True)
    db = folder/"chat.sqlite"
    store = Store(db)
    try:
        accounts = [store.create_user(n) for n in ("Synthetic group owner","Guest A","Guest B")]
    finally:
        store.db.close()
    cert,key = folder/"loopback.pem",folder/"loopback.key"
    subprocess.run([args.openssl,"req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                    "-subj","/CN=127.0.0.1","-addext","subjectAltName=IP:127.0.0.1","-keyout",str(key),"-out",str(cert)],
                   check=True,capture_output=True)
    pub = subprocess.check_output([args.openssl,"x509","-in",str(cert),"-pubkey","-noout"])
    der = subprocess.run([args.openssl,"pkey","-pubin","-outform","DER"],input=pub,capture_output=True,check=True).stdout
    spki = base64.b64encode(hashlib.sha256(der).digest()).decode()
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert,key)
    port = unused_port()
    base = f"https://127.0.0.1:{port}"
    server = TestServer(build_app(db,share_config=(secrets.token_bytes(32),{"global":base})),host="127.0.0.1",port=port)
    await server.start_server(ssl=tls)
    try:
        proc = await asyncio.create_subprocess_exec("node",str(HERE/"upstream_invites.mjs"),str(bundle),str(folder/"share.cjs"),base,
            env={**os.environ,"NODE_EXTRA_CA_CERTS":str(cert),"CINDY_INVITE_TEST_ACCOUNTS":json.dumps(accounts)},
            stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE)
        try:
            ready = await asyncio.wait_for(proc.stdout.readline(),timeout=20)
            if not ready: raise RuntimeError("Mobile client stopped before invitation page")
            page_url = json.loads(ready)["openPage"]
            assert page_url.startswith(base+"/chat-invite/")
            async with async_playwright() as p:
                browser = await p.chromium.launch(executable_path=args.chrome,headless=True,
                    args=["--ignore-certificate-errors-spki-list="+spki])
                try:
                    page = await browser.new_page()
                    await page.route("**/*",lambda route: route.continue_() if urlsplit(route.request.url).netloc == urlsplit(base).netloc else route.abort())
                    res = await page.goto(page_url)
                    assert res.status == 200 and await page.title() == "Invitation fixture"
                    assert await page.get_by_text("Synthetic group owner invited you",exact=False).is_visible()
                    await page.wait_for_selector("button:enabled")
                    assert await page.locator("button").count() == 1
                    assert await page.locator("button").inner_text() == "Open Cindy"
                    assert "://chat-invite/" not in await page.content()
                finally:
                    await browser.close()
            proc.stdin.write(b"browser-ready\n")
            await proc.stdin.drain()
            output = await asyncio.wait_for(proc.stdout.read(),timeout=20)
            if await proc.wait(): raise RuntimeError("Mobile invitation test failed")
            result = json.loads(output)
            assert result["result"] == "PASS"
            result["browserPage"] = "group summary, one enabled native launch button"
            print(json.dumps(result))
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
    finally:
        await server.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream",required=True,type=Path)
    parser.add_argument("--openssl",default="openssl")
    parser.add_argument("--esbuild",default="esbuild")
    parser.add_argument("--chrome")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="cindy-invite-") as directory:
        asyncio.run(exercise(args,Path(directory)))
