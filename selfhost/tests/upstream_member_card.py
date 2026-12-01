"""The pinned mobile client names one member for one group, against a real HTTPS server."""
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
    bundle = build_client(args.upstream.resolve(), folder, args.esbuild, presentation=True)
    db = folder / 'card.sqlite'
    store = Store(db)
    try:
        owner = store.auth.enroll('card-owner@example.invalid', 'Fixture owner')
        person = store.auth.enroll('card-person@example.invalid', 'Fixture person')
        owner_token = store.auth.personal_login(owner['actorId'], str(uuid4()), 'desktop', int(time.time()))
        person_token = store.auth.personal_login(person['actorId'], str(uuid4()), 'mobile', int(time.time()))
        # The account picture an account service would already have stored.
        store.db.execute("INSERT INTO actor_profiles VALUES(?,?,NULL)", (person['actorId'], 'cindy://avatar/preset/lizi'))
        room = store.create_room(owner['actorId'], {'kind': 'group', 'name': 'Card fixture', 'participants': []})['id']
        store.db.execute("INSERT INTO members VALUES(?,?,'member')", (room, person['actorId']))
        store.notify_members_changed(room, [person['actorId']], [owner['actorId']])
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
               'CARD_BASE': str(server.make_url('/v1')),
               'CARD_TOKEN': person_token['accessToken'],
               'CARD_OWNER_TOKEN': owner_token['accessToken'],
               'CARD_SELF': person['actorId'],
               'CARD_GROUP': room}
        proc = await asyncio.create_subprocess_exec(
            args.node, str(HERE / 'upstream_member_card.mjs'), str(bundle),
            env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=120)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        if proc.returncode:
            raise RuntimeError(f'Member card scenario failed: exit {proc.returncode}\n{err.decode()}')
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
    with tempfile.TemporaryDirectory(prefix='aindy-member-card-') as directory:
        asyncio.run(exercise(args, Path(directory)))
