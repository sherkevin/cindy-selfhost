"""Two independent original auth clients, two real SMTP deliveries and isolated chat rooms."""
import argparse
import asyncio
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
from unittest.mock import patch
from uuid import uuid4

from aiohttp.test_utils import TestServer
from aiosmtpd.smtp import SMTP
from upstream_auth import bundle_auth_client, FixtureMailbox, HERE, CHAT


class DualMailbox:
    def __init__(self, recipients):
        self.mailboxes = {address: FixtureMailbox(address) for address in recipients}

    async def handle_DATA(self, server, session, envelope):
        if len(envelope.rcpt_tos) != 1 or envelope.rcpt_tos[0] not in self.mailboxes:
            return '550 Unknown fixture recipient'
        return await self.mailboxes[envelope.rcpt_tos[0]].handle_DATA(server, session, envelope)


async def exercise(args, workspace):
    bundle = workspace / 'auth.cjs'
    bundle_auth_client(args.upstream.resolve(), args.esbuild, args.zod, bundle)
    cert, key = workspace / 'loopback.pem', workspace / 'loopback.key'
    subprocess.run([args.openssl, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                    '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1',
                    '-keyout', str(key), '-out', str(cert)], check=True, capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    recipients = [f'fixture-{uuid4().hex}@example.invalid' for _ in range(2)]
    mailbox = DualMailbox(recipients)
    loop = asyncio.get_running_loop()
    listener = await loop.create_server(lambda: SMTP(mailbox, loop=loop), '127.0.0.1', 0)
    async with listener:
        smtp_env = {'OPEN_CINDY_SMTP_HOST': '127.0.0.1',
                    'OPEN_CINDY_SMTP_PORT': str(listener.sockets[0].getsockname()[1]),
                    'OPEN_CINDY_SMTP_MODE': 'loopback', 'OPEN_CINDY_SMTP_FROM': 'login@example.invalid',
                    'OPEN_CINDY_SMTP_USER': '', 'OPEN_CINDY_SMTP_PASSWORD': '',
                    'OPEN_CINDY_AUTH_REGION': 'global', 'OPEN_CINDY_EMAIL_SIGNUP': '0'}
        with patch.dict(os.environ, smtp_env):
            sys.path.insert(0, str(CHAT))
            from server import build_app
            db = workspace / 'auth.sqlite'
            for i, address in enumerate(recipients):
                subprocess.run([sys.executable, str(CHAT / 'server.py'), '--db', str(db), 'init-email',
                                address, f'Isolated fixture {i}'], check=True, stdout=subprocess.DEVNULL)
            server = TestServer(build_app(db), host='127.0.0.1')
            await server.start_server(ssl=context)
            try:
                env = {**os.environ, 'AUTH_TEST_API': str(server.make_url('/')),
                       'AUTH_TEST_EMAIL_A': recipients[0], 'AUTH_TEST_EMAIL_B': recipients[1],
                       'NODE_EXTRA_CA_CERTS': str(cert)}
                proc = await asyncio.create_subprocess_exec('node', str(HERE / 'upstream_auth_isolation.mjs'),
                                                           str(bundle), env=env, stdin=asyncio.subprocess.PIPE)
                finished = asyncio.create_task(proc.wait())
                try:
                    for address in recipients:
                        delivery = mailbox.mailboxes[address].delivery
                        done, _ = await asyncio.wait([finished, delivery], timeout=25,
                                                     return_when=asyncio.FIRST_COMPLETED)
                        if finished in done or delivery not in done:
                            raise RuntimeError('Fixture client exited or SMTP delivery timed out')
                        proc.stdin.write((delivery.result() + '\n').encode())
                        await proc.stdin.drain()
                    proc.stdin.close()
                    if await asyncio.wait_for(finished, timeout=45):
                        raise RuntimeError('Original dual-client authentication test failed')
                finally:
                    if proc.returncode is None:
                        proc.kill()
                    await proc.wait()
            finally:
                await server.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--upstream', required=True, type=Path)
    parser.add_argument('--esbuild', default='esbuild')
    parser.add_argument('--openssl', default='openssl')
    parser.add_argument('--zod', type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='aindy-auth-isolation-') as work:
        asyncio.run(exercise(args, Path(work)))
