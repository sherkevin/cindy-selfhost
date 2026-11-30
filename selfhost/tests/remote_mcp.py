"""Drive the official HTTPS MCP client and a real browser through an isolated OAuth test."""
import argparse
import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "chat"))
from server import build_app
from store import Store, uid
from supervisor import Supervisor
from keycloak_mcp import identity_server


async def exercise(args, folder):
    cert, key = folder / "tls.pem", folder / "tls.key"
    subprocess.run([args.openssl,"req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                    "-subj","/CN=127.0.0.1","-addext","subjectAltName=IP:127.0.0.1",
                    "-keyout",str(key),"-out",str(cert)],check=True,capture_output=True)
    public = subprocess.check_output([args.openssl,"x509","-in",str(cert),"-pubkey","-noout"])
    der = subprocess.run([args.openssl,"pkey","-pubin","-outform","DER"],input=public,check=True,capture_output=True).stdout
    spki = base64.b64encode(hashlib.sha256(der).digest()).decode()
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert,key)
    path = folder / "chat.sqlite"
    store = Store(path)
    bindings = []
    try:
        admin = Supervisor(store)
        for role in ["manager", "reader"]:
            owner = store.create_user("HTTPS fixture "+role)["actorId"]
            with store.transaction(True):
                actors = [store.register_bot(owner,{"kind":"bot","name":n,"externalId":uid()})["id"]
                          for n in ["Technical lead","Review engineer"]]
                project = admin.create_project(owner,"Isolated "+role,actors)["projectId"]
                _, grant = admin.grant(project,"External "+role,role,1)
            grant_file = folder / role
            grant_file.write_text(grant,encoding="utf-8")
            bindings += [project,str(grant_file)]
    finally:
        store.db.close()
    chat = TestServer(build_app(path),host="127.0.0.1")
    await chat.start_server(ssl=tls)
    try:
        async with identity_server(args,folder,cert,key) as (settings, password):
            await authorize(args,cert,key,spki,chat,bindings,settings,password)
    finally:
        await chat.close()


async def authorize(args,cert,key,spki,chat,bindings,settings,password):
    child = await asyncio.create_subprocess_exec("node",str(ROOT/"supervisor-mcp"/"remote-smoke.mjs"),
        str(cert),str(key),str(chat.make_url("/")),*bindings,stdout=asyncio.subprocess.PIPE,
        env={**os.environ,**settings,"NODE_EXTRA_CA_CERTS":str(cert)})
    try:
        data = await asyncio.wait_for(child.stdout.readline(),timeout=25)
        if not data:
            raise RuntimeError("OAuth client stopped before browser sign-in")
        begin = json.loads(data)
        assert urlsplit(begin["authorize"]).hostname == "127.0.0.1"
        async with async_playwright() as driver:
            browser = await driver.chromium.launch(executable_path=args.chrome,headless=True,
                args=["--ignore-certificate-errors-spki-list="+spki])
            try:
                page = await browser.new_page()
                await page.route("**/*",lambda route: route.continue_()
                                 if urlsplit(route.request.url).hostname == "127.0.0.1" else route.abort())
                await page.goto(begin["authorize"])
                if password:
                    await page.locator('#username').fill('test-manager')
                    await page.locator('#password').fill(password)
                    await page.locator('#kc-login').click()
                    await page.locator('#kc-login, input[name="accept"], button[name="accept"]').first.click()
                else:
                    await page.locator('input[name="login"]').fill(begin["subject"])
                    await page.locator('input[name="password"]').fill("synthetic-loopback-fixture")
                    await page.locator('form button[type="submit"]').click()
                    await page.locator('form input[value="consent"]').wait_for(state="attached")
                    await page.locator('form button[type="submit"]').click()
                await page.get_by_text("Authorization complete",exact=True).wait_for()
            finally:
                await browser.close()
        output = await asyncio.wait_for(child.stdout.read(),timeout=30)
        if await child.wait():
            raise RuntimeError("Remote MCP checks failed")
        results = [json.loads(line) for line in output.splitlines() if line.startswith(b'{"result":')]
        if len(results) != 1 or results[0]["result"] != "PASS":
            raise RuntimeError(f"Missing final OAuth acceptance receipt ({len(output)} bytes)")
        result = results[0]
        print(json.dumps(result))
    finally:
        if child.returncode is None:
            child.kill()
            await child.wait()



if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--openssl",default="openssl")
    parser.add_argument("--chrome",help="An installed Chrome or Chromium executable")
    parser.add_argument("--keycloak",type=Path,help="Optional official 26.8.2 zip for the full identity product test")
    parser.add_argument("--java",default="java",help="Java 21 or newer for Keycloak")
    parser.add_argument("--scratch",type=Path,help="Existing directory for disposable test files")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="cindy-remote-mcp-",dir=args.scratch) as scratch:
        asyncio.run(exercise(args, Path(scratch)))
