"""Run the pinned, unmodified upstream mobile chat client against a local HTTP server."""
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

from aiohttp.test_utils import TestServer

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "chat"))
from server import build_app
from store import Store

REVISION = "49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815"
CLIENT = "apps/mobile/src/chat/chatServerClient.ts"
CLIENT_BLOB = "11ed96bd97cb4fd939450dd754ae7922e071bccf"
SUBSCRIPTION = "apps/mobile/src/chat/chatServerSubscription.ts"
SUBSCRIPTION_BLOB = "d418f57bd0707777d2199ebf2db19a6b930c5fd0"


def build_client(upstream, workspace, esbuild, *, media=False, invitations=False, direct=False, presentation=False):
    ancestry = subprocess.run(
        ["git", "-C", str(upstream), "merge-base", "--is-ancestor", REVISION, "HEAD"],
        capture_output=True, text=True,
    )
    if ancestry.returncode:
        raise ValueError(
            f"Cannot verify that this checkout descends from Cindy v0.1.150 ({REVISION}). "
            "Use the release or a descendant with the connecting Git history available locally."
        )
    checked = [(CLIENT, CLIENT_BLOB), (SUBSCRIPTION, SUBSCRIPTION_BLOB)]
    invite_share = "apps/mobile/src/chat/chatInviteShare.ts"
    companion = "apps/desktop/src/main/companion-cloud/"
    desktop_reads = {"room":"5e37d2476d46dd2f711ee993182cf964e3e09c68","directRoom":"66153cd2eb932b4b98a0fbe4fc808818f17fb055",
                     "mirror":"3e0b3a489d62098d2c5754c302d9d75781a5f8b0"}
    if direct:
        checked.extend((companion+name+".ts",blob) for name,blob in desktop_reads.items())
    if invitations:
        checked.extend([(invite_share,"bffa3b8ad1e2150ec39bc35f128102d044ca7a10"),
                        ("packages/device-link/src/chatInvitation.ts","f74558ea8b1ac3dbec88d4205f6537a812f02900")])
    upload = "apps/mobile/src/chat/chatServerUpload.ts"
    if media:
        checked.extend([(upload,"3fa96a42946ee0a749551fba4d040379c77a7405"),
                        ("apps/mobile/src/session/attachments.ts","bb7d8a7f4289bcf1d5283185d2cadc583be2f4d9")])
    for path, expected in checked:
        source = (upstream / path).read_bytes().replace(b"\r\n", b"\n")
        blob = hashlib.sha1(f"blob {len(source)}\0".encode() + source).hexdigest()
        if blob != expected:
            raise ValueError(f"{path} differs from the upstream release")
    # Only display, localization, and authorized media cache adapters are replaced.
    # A call to any of them must fail; they are outside this text-only test.
    display = workspace / "display.cjs"
    if presentation:
        # Only the member-page projection is under test here; text and translation are replaced
        # by pass-throughs so the rest of that one function can run unmodified.
        display.write_text("""
const text = value => typeof value === 'string' ? value : value == null ? '' : JSON.stringify(value)
module.exports = { isInitialized: false, t: (key, options) => options && typeof options.name === 'string' ? options.name : String(key),
  mobileMarkdownPreviewText: text, noteChatServerMediaAuthorized: () => {} }
""", encoding="utf-8")
    else:
        display.write_text("""
const unsupported = () => { throw new Error("Unexpected mobile presentation/cache dependency") }
module.exports = { t: unsupported, mobileMarkdownPreviewText: unsupported, noteChatServerMediaAuthorized: unsupported }
""", encoding="utf-8")
    (workspace / "chatServerMediaCache.js").write_bytes(display.read_bytes())
    if media:
        (workspace / "chatServerMediaCache.js").write_text(
            "exports.noteChatServerMediaAuthorized = () => {};\n", encoding="utf-8")
    shared = upstream / "packages/maker-shared/src"
    aliases = {
        "@cindy/maker-shared/*": [(shared / "*").as_posix()],
        "@cindy/maker-shared/teammate-status": [(shared / "teammateStatus.ts").as_posix()],
        "@cindy/maker-shared/bot-template-preset": [(shared / "botTemplatePreset.ts").as_posix()],
        "@cindy/device-link": [(upstream / "packages/device-link/src/chatInvitation.ts").as_posix()],
        "@/i18n/locale": [(upstream / "apps/mobile/src/i18n/locale.ts").as_posix()],
        "@/session/messageMarkdown": [display.as_posix()],
        "i18next": [display.as_posix()],
    }
    # The original package declares kebab-case subpaths that point to camelCase files.
    # Resolve the real public exports instead of inventing mocks for desktop helpers.
    if direct:
        manifest = json.loads((shared.parent / "package.json").read_text(encoding="utf-8"))
        for subpath in ("message-render", "message-source", "internal-citation", "synthetic-trigger"):
            target = manifest["exports"]["./" + subpath]
            aliases["@cindy/maker-shared/" + subpath] = [(shared.parent / target).as_posix()]
    config = workspace / "tsconfig.json"
    if invitations:
        aliases["@/config/env"] = [display.as_posix()]
    if media:
        aliases.update({
            "@/session/*":[(upstream / "apps/mobile/src/session/*").as_posix()],
            "@/i18n":[display.as_posix()],
            "@cindy/device-link":[(upstream / "packages/device-link/src/index.ts").as_posix()],
            "@cindy/device-link-protocol":[(upstream / "packages/device-link-protocol/src/index.ts").as_posix()],
            "@cindy/maker-shared/path-text":[(shared/"pathText.ts").as_posix()]})
    config.write_text(json.dumps({"compilerOptions": {"paths": aliases}}), encoding="utf-8")
    bundle = workspace / "client.cjs"
    targets = [(CLIENT, bundle), (SUBSCRIPTION, workspace / "subscription.cjs")]
    if direct:
        targets.extend((companion+name+".ts",workspace/(name+".cjs")) for name in desktop_reads)
    if invitations:
        targets.append((invite_share, workspace / "share.cjs"))
    if media:
        targets.append((upload, workspace / "upload.cjs"))
    for path, out in targets:
        subprocess.run([
            esbuild, str(upstream / path), "--bundle", "--platform=node", "--target=node22",
            "--format=cjs", "--external:./chatServerMediaCache", f"--tsconfig={config}",
            f"--outfile={out}", "--log-level=warning",
        ], check=True)
    return bundle


async def exercise(upstream, workspace, esbuild, openssl, *, direct=False):
    bundle = build_client(upstream, workspace, esbuild,direct=direct)
    db = workspace / "fixture.sqlite"
    store = Store(db)
    try:
        owner = store.create_user("Mobile test owner")
        outsider = store.create_user("Separate test account") if direct else None
    finally:
        store.db.close()
    cert, key = workspace / "localhost.pem", workspace / "localhost.key"
    subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server = TestServer(build_app(db), host="127.0.0.1")
    await server.start_server(ssl=context)
    try:
        env = {**os.environ, "MOBILE_TEST_BASE": str(server.make_url("/v1")),
               "NODE_EXTRA_CA_CERTS": str(cert),
               "MOBILE_TEST_TOKEN": owner["token"], "MOBILE_TEST_OWNER": owner["actorId"]}
        if direct:
            env["MOBILE_TEST_OTHER"] = outsider["token"]
        proc = await asyncio.create_subprocess_exec("node", str(HERE / ("upstream_direct.mjs" if direct else "upstream_mobile.mjs")),
                                                  str(bundle),env=env)
        try:
            result = await asyncio.wait_for(proc.wait(), timeout=45)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        if result:
            raise RuntimeError(f"Upstream mobile HTTP integration failed (Node exit {result})")
    finally:
        await server.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", required=True, type=Path, help="Cindy v0.1.150 source checkout")
    parser.add_argument("--direct",action="store_true",help="Exercise a separate private conversation and desktop transcript")
    parser.add_argument("--esbuild", default="esbuild", help="Path to the esbuild executable")
    parser.add_argument("--openssl", default="openssl", help="OpenSSL CLI used for a one-day loopback test certificate")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="cindy-mobile-wire-") as work:
        asyncio.run(exercise(args.upstream.resolve(), Path(work), args.esbuild, args.openssl,direct=args.direct))
