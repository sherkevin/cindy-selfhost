"""The pinned mobile client switches one companion's group grant, and a revoked retry starts nothing."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import ssl
import subprocess
import tempfile
import time
from uuid import uuid4

from aiohttp.test_utils import TestServer
from upstream_mobile import HERE, Store, build_app, build_client


async def exercise(args, folder):
    bundle = build_client(args.upstream.resolve(), folder, args.esbuild)
    db = folder / 'access.sqlite'
    store = Store(db)
    try:
        owner = store.auth.enroll('access-owner@example.invalid', 'Fixture owner')['actorId']
        with store.transaction(True):
            session = store.auth.personal_login(owner, str(uuid4()), 'mobile', int(time.time()))
    finally:
        store.db.close()
    cert, key = folder / 'loopback.pem', folder / 'loopback.key'
    subprocess.run([args.openssl, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                    '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1',
                    '-keyout', str(key), '-out', str(cert)], check=True, capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server = TestServer(build_app(db), host='127.0.0.1')
    await server.start_server(ssl=context)
    try:
        env = {**os.environ, 'NODE_EXTRA_CA_CERTS': str(cert),
               'ACCESS_BASE': str(server.make_url('/v1')),
               'ACCESS_TOKEN': session['accessToken'],
               'ACCESS_OWNER': owner}
        proc = await asyncio.create_subprocess_exec(
            args.node, str(HERE / 'upstream_bot_access.mjs'), str(bundle),
            env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=120)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        if proc.returncode:
            raise RuntimeError(f'Group grant scenario failed: exit {proc.returncode}\n{err.decode()}')
        result = json.loads(out.decode().splitlines()[-1])
        assert result['result'] == 'PASS', result
        print(json.dumps(result), flush=True)
    finally:
        await server.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--upstream', required=True, type=Path)
    parser.add_argument('--node', default='node')
    parser.add_argument('--esbuild', default='esbuild')
    parser.add_argument('--openssl', default='openssl')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='aindy-bot-access-') as directory:
        asyncio.run(exercise(args, Path(directory)))
