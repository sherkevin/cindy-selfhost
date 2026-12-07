#!/usr/bin/env python3
"""Partial, independent D02-01 data-layer probe for candidate bf8d9686.

This is NOT the P0 acceptance and does not exercise HTTP or the original Web UI.
It loads the candidate's own store/profiles modules and drives the functions the
create/profile/role/archive routes call.  A tiny import-time aiohttp stub is
generated in a temporary directory only because Store imports media.py; the stub
has no HTTP behavior and no aiohttp-dependent code path is claimed as tested.
"""
import argparse
import base64
import json
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(os.environ.get(
    'D02_REPO_ROOT',
    '/media/data3/dengkw/projects/cindy-selfhost-work/pi-v28/D02/qa'))
OUT = pathlib.Path(__file__).with_suffix('.json')
STUB = pathlib.Path(tempfile.mkdtemp(prefix='d02-qa-aiohttp-stub-'))
(STUB / 'aiohttp').mkdir()
(STUB / 'aiohttp/__init__.py').write_text('from . import web  # noqa: F401\n')
(STUB / 'aiohttp/web.py').write_text('''\
class _Any:
    def __getattr__(self, name): return _Any()
    def __call__(self, *args, **kwargs): return _Any()
def json_response(*args, **kwargs): raise RuntimeError('stub: no HTTP response')
class RouteTableDef:
    def get(self, *a, **k): return lambda fn: fn
    def post(self, *a, **k): return lambda fn: fn
    def patch(self, *a, **k): return lambda fn: fn
    def delete(self, *a, **k): return lambda fn: fn
class StreamResponse: pass
class Response: pass
class Application:
    def __init__(self, *a, **k): pass
def middleware(fn): return fn
''')
sys.path.insert(0, str(STUB))
sys.path.insert(0, str(ROOT / 'selfhost/chat'))
os.environ.pop('OPEN_CINDY_AVATAR_ORIGIN', None)

import profiles  # noqa: E402
from store import ApiError, Store  # noqa: E402

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')
PNG_DATA = 'data:image/png;base64,' + base64.b64encode(PNG).decode()


def expect_error(code, fn):
    try:
        fn()
    except ApiError as error:
        assert error.code == code, (error.code, code)
        return
    raise AssertionError('expected ' + code)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=pathlib.Path, default=OUT)
    args = parser.parse_args()
    root = pathlib.Path(tempfile.mkdtemp(prefix='d02-qa-store-'))
    store = Store(str(root / 'chat.sqlite'))
    owner = store.create_user('QA Owner')['actorId']
    other = store.create_user('Other Owner')['actorId']

    # creation / rename / avatar / same-actor duplicate import
    first = store.register_bot(owner, {'kind': 'bot', 'externalId': 'b01-directory', 'name': 'B01 Partner'})
    assert first['kind'] == 'bot' and first['name'] == 'B01 Partner' and first['avatar'] is None
    updated = profiles.update(store, owner, first['id'], {
        'name': 'B01 Partner Renamed', 'avatar': PNG_DATA, 'avatarSource': None})
    assert updated['id'] == first['id']
    assert updated['name'] == 'B01 Partner Renamed'
    assert updated['avatar'] == PNG_DATA
    again = store.register_bot(owner, {'kind': 'bot', 'externalId': 'b01-directory', 'name': 'ignored'})
    assert again['id'] == first['id'], 'same external id must reuse the same actor'
    assert again['name'] == 'B01 Partner Renamed', 'duplicate import must not rename the actor'

    # preset avatar accepted; markup/oversize/invalid MIME rejected
    profiles.update(store, owner, first['id'], {
        'name': 'B01 Partner Renamed', 'avatar': 'cindy://avatar/preset/dog', 'avatarSource': None})
    expect_error('UNSUPPORTED_AVATAR', lambda: profiles.update(store, owner, first['id'], {
        'name': 'x', 'avatar': 'data:image/svg+xml;base64,PHN2Zz4=', 'avatarSource': None}))
    expect_error('UNSUPPORTED_AVATAR', lambda: profiles.update(store, owner, first['id'], {
        'name': 'x', 'avatar': 'data:image/png;base64,' + 'A' * 300001, 'avatarSource': None}))
    expect_error('UNSUPPORTED_AVATAR', lambda: profiles.update(store, owner, first['id'], {
        'name': 'x', 'avatar': '<img src=x onerror=alert(1)>', 'avatarSource': None}))
    assert profiles.accepts_avatar('data:image/png;base64,' + 'A' * 290000, allow_data=True)
    assert not profiles.accepts_avatar('data:image/png;base64,' + 'A' * 300001, allow_data=True)

    # role change inside a real group membership
    room = store.create_room(owner, {'kind': 'group', 'operationId': 'room-1',
                                     'name': 'B01 Project Room', 'participants': [first['id']]})['id']
    role_before = {m['id']: m['role'] for m in store.members(room)}[first['id']]
    store.change_member(room, owner, owner, 'owner', {
        'operationId': 'role-1', 'actorId': first['id'], 'action': 'role', 'role': 'admin'})
    role_after = {m['id']: m['role'] for m in store.members(room)}[first['id']]
    assert role_before == 'member' and role_after == 'admin', (role_before, role_after)

    # archive / restore keeps actor id, name, avatar and group membership
    before = store.actor_view(store.actor(first['id']))
    store.set_home(owner, first['id'], {'homeDeviceId': None,
                                        'expectedHomeDeviceId': before['homeDeviceId'],
                                        'disabled': True})
    archived = store.actor_view(store.actor(first['id']))
    assert archived['id'] == first['id'] and archived['disabled'] is True
    assert archived['name'] == before['name'] and archived['avatar'] == before['avatar']
    store.set_home(owner, first['id'], {'homeDeviceId': None,
                                        'expectedHomeDeviceId': before['homeDeviceId'],
                                        'disabled': False})
    restored = store.actor_view(store.actor(first['id']))
    assert restored['id'] == first['id'] and restored['disabled'] is False
    assert restored['name'] == before['name'] and restored['avatar'] == before['avatar']
    membership = {m['id']: m['role'] for m in store.members(room)}[first['id']]
    assert membership == 'admin'

    # another account cannot own/read/update it; its own listing has no bots
    expect_error('ACTOR_NOT_OWNED', lambda: store.owned_bot(other, first['id']))
    other_rows = [store.actor_view(row) for row in store.db.execute(
        'SELECT * FROM actors WHERE owner=?', (other,))]
    other_bots = [row for row in other_rows if row['kind'] == 'bot']
    assert other_bots == [], other_bots
    expect_error('ACTOR_NOT_OWNED', lambda: profiles.update(store, other, first['id'], {
        'name': 'Hijacked', 'avatar': None, 'avatarSource': None}))

    result = {
        'candidate': 'bf8d9686de575d5aacdab22b366040b83f6f317a',
        'created': {'id': first['id'], 'name': 'B01 Partner'},
        'renamedAvatar': {'id': updated['id'], 'name': updated['name'],
                          'avatarPrefix': updated['avatar'][:30]},
        'duplicateImportSameActor': again['id'] == first['id'],
        'role': {'before': role_before, 'after': role_after},
        'archiveRestore': {'sameId': restored['id'] == first['id'],
                           'disabledAfterArchive': archived['disabled'],
                           'statusAfterRestore': 'active',
                           'namePreserved': restored['name'] == before['name'],
                           'avatarPreserved': restored['avatar'] == before['avatar'],
                           'membershipPreserved': membership == 'admin'},
        'avatarRejections': ['svg', 'oversize', 'markup'],
        'secondAccount': {'listedBots': len(other_bots), 'update': 'ACTOR_NOT_OWNED'},
        'note': 'Partial data-layer probe; no HTTP or original-Web UI is claimed.',
    }
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
