"""Original mobile clients in separate processes, durable private chat across server restart."""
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
    bundle = build_client(args.upstream.resolve(), folder, args.esbuild, direct=True)
    db = folder / 'chat.sqlite'
    store = Store(db)
    try:
        owner = store.auth.enroll('continuation-owner@example.invalid', 'Fixture owner')['actorId']
        outsider = store.auth.enroll('continuation-other@example.invalid', 'Fixture outsider')['actorId']
        # Issue real device-bound test sessions using the same authentication service as email login.
        # This is a fixture, not a new claim of SMTP or device-link pairing acceptance.
        with store.transaction(True):
            desktop = store.auth.personal_login(owner, str(uuid4()), 'desktop', int(time.time()))
            mobile = store.auth.personal_login(owner, str(uuid4()), 'mobile', int(time.time()))
            foreign = store.auth.personal_login(outsider, str(uuid4()), 'mobile', int(time.time()))
        assert desktop['accessToken'] != mobile['accessToken']
    finally:
        store.db.close()
    cert, key = folder / 'loopback.pem', folder / 'loopback.key'
    subprocess.run([args.openssl, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                    '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1',
                    '-keyout', str(key), '-out', str(cert)], check=True, capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    results = []
    for stage, session in [('first', desktop), ('second', mobile)]:
        # Close and reconstruct the service against the same database between processes.
        server = TestServer(build_app(db), host='127.0.0.1')
        await server.start_server(ssl=context)
        try:
            env = {**os.environ, 'NODE_EXTRA_CA_CERTS': str(cert),
                   'CONTINUATION_BASE': str(server.make_url('/v1')),
                   'CONTINUATION_TOKEN': session['accessToken'],
                   'CONTINUATION_OTHER': foreign['accessToken'],
                   'CONTINUATION_WORKER': desktop['accessToken'],
                   'CONTINUATION_OWNER': owner}
            proc = await asyncio.create_subprocess_exec(
                args.node, str(HERE / 'upstream_direct_continuation.mjs'), str(bundle), stage,
                str(folder / 'synthetic-transcript.json'), env=env, stdout=asyncio.subprocess.PIPE)
            try:
                out, _ = await asyncio.wait_for(proc.communicate(), timeout=90)
                if proc.returncode:
                    raise RuntimeError(f'Private continuation {stage} failed: exit {proc.returncode}')
                result = json.loads(out.decode().splitlines()[-1])
                assert result['result'] == 'PASS' and result['stage'] == stage
                results.append(result)
                print(json.dumps(result), flush=True)
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
        finally:
            await server.close()
    assert results[0]['timelineMessages'] == 2 and results[1]['timelineMessages'] == 4
    print(json.dumps({'result': 'PASS', 'upstream': 'v0.1.150', 'independentClientProcesses': 2,
                      'deviceBoundSessions': 3, 'serverRestarts': 1,
                      'httpRequests': sum(x['httpRequests'] for x in results),
                      'privateTimeline': 4, 'groupTimeline': 1, 'executions': 2,
                      'scope': 'original mobile and desktop private protocol, real HTTPS/SQLite, synthetic model transcript; no device-link pairing/home ownership, native UI or real model'}), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--upstream', required=True, type=Path)
    parser.add_argument('--node', default='node')
    parser.add_argument('--esbuild', default='esbuild')
    parser.add_argument('--openssl', default='openssl')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='aindy-direct-continuation-') as directory:
        asyncio.run(exercise(args, Path(directory)))
