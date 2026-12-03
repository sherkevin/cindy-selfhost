import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { groupAction } from './selfhost-web-groups.mjs';
import { sessionRow } from './selfhost-web-inbox.mjs';
import { readProfileSettings, writeSidebarSettings } from './profile-settings.mjs';
import { getSessionListActivityAt } from '@cindy/maker-shared/session-activity';
import { taskSnoozeUntil } from '@cindy/maker-shared/live-task-priority';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createSelfhostWeb } from './selfhost-web.mjs';

const member = {
  id: 'user-fixture',
  passportId: 'passport-fixture',
  kind: 'personal',
  role: 'owner',
  displayName: 'Web tester',
  email: 'test@example.test',
  avatarUrl: null,
  orgId: null,
  orgName: null,
};
function mockService() {
  let seq = 0,
    access = '',
    refresh = '',
    canUse = false;
  const network = [];
  function pair() {
    access = 'access-private-' + ++seq;
    refresh = 'refresh-private-' + seq;
    canUse = true;
    return { accessToken: access, refreshToken: refresh, membership: member };
  }
  const reply = (body, status = 200) => Response.json(body, { status });
  async function transport(input, opts) {
    const u = new URL(input),
      p = u.pathname;
    assert.equal(u.origin, 'https://chat.example.test');
    assert.equal(opts.redirect, 'error');
    const body = opts.body ? JSON.parse(opts.body) : {};
    const bearer = new Headers(opts.headers).get('authorization');
    network.push(p);
    if (p === '/api/auth/providers')
      return reply({
        email: true,
        phone: false,
        social: [],
        region: 'global',
        attribution: 'email',
      });
    if (p === '/api/auth/discovery')
      return reply({ methods: [{ type: 'email_code' }] });
    if (p === '/api/auth/email/request-code') return reply({ status: 'sent' });
    if (p === '/api/auth/email/verify-code') {
      if (body.code !== '123456')
        return reply({ error: { code: 'INVALID_CODE' } }, 401);
      return reply({ status: 'ok', ...pair() });
    }
    if (p === '/api/auth/refresh') {
      if (!refresh || body.refreshToken !== refresh)
        return reply({ error: { code: 'INVALID_REFRESH_TOKEN' } }, 401);
      return reply(pair());
    }
    if (!canUse || bearer !== 'Bearer ' + access)
      return reply({ error: { code: 'INVALID_TOKEN' } }, 401);
    if (p === '/api/me')
      return reply({
        membership: member,
        passportId: member.passportId,
        identities: [member],
      });
    if (p === '/api/auth/logout') {
      canUse = false;
      refresh = '';
      return reply({ status: 'ok' });
    }
    if (p === '/v1/conversations') return reply([]);
    throw new Error('Unexpected private fixture request');
  }
  return {
    bridge: createSelfhostWeb('https://chat.example.test', 'global', transport),
    expire: () => {
      canUse = false;
    },
    revoke: () => {
      canUse = false;
      refresh = '';
    },
    network,
  };
}
async function login(bridge, caller = 'browser-a') {
  const ui = await bridge.run(caller, 'loginState', []);
  assert.equal(ui.state.providers.email, true);
  const challenge = await bridge.run(caller, 'login', [
    { type: 'discover', email: member.email },
  ]);
  assert.equal(challenge.state.step, 'verification-code');
  const action = {
    type: 'verify-code',
    identifier: member.email,
    kind: 'email',
    code: '123456',
  };
  assert.equal(
    (await bridge.run(caller, 'login', [{ ...action, code: 'invalid' }]))
      .success,
    false,
  );
  const signed = await bridge.run(caller, 'login', [action]);
  assert.equal(signed.state.membership.id, member.id);
  assert.doesNotMatch(
    JSON.stringify(signed),
    /private-|accessToken|refreshToken/,
  );
}
test('only an explicit HTTPS origin enables the Web transport', () => {
  assert.equal(createSelfhostWeb(''), null);
  for (const url of [
    'http://example.test',
    'https://u:p@example.test',
    'https://example.test/a',
    'https://example.test/?q=1',
  ]) {
    assert.throws(() => createSelfhostWeb(url));
  }
});
test('a paired caller sees only their own verified account; expiry rotates and revocation signs out', async () => {
  const { bridge, expire, revoke, network } = mockService();
  await login(bridge);
  const guest = await bridge.run('browser-b', 'state', []);
  assert.equal(guest.canEnterApp, false);
  await assert.rejects(
    bridge.run('browser-b', 'groups', []),
    (err) => err.status === 401,
  );
  expire();
  assert.equal((await bridge.run('browser-a', 'state', [])).user.id, member.id);
  assert.equal(network.filter((p) => p === '/api/auth/refresh').length, 1);
  expire();
  assert.deepEqual(await bridge.run('browser-a', 'groups', []), {
    ok: true,
    groups: [],
  });
  revoke();
  assert.equal((await bridge.run('browser-a', 'state', [])).canEnterApp, false);
  assert.equal(
    bridge.watch(
      'browser-a',
      '00000000-0000-0000-0000-000000000001',
      '0',
      () => {},
      () => {},
    ),
    null,
  );
});
test('logout also revokes when the short-lived access credential has expired', async () => {
  const { bridge, expire, network } = mockService();
  await login(bridge);
  expire();
  await bridge.run('browser-a', 'logout', []);
  assert.equal((await bridge.run('browser-a', 'state', [])).canEnterApp, false);
  await assert.rejects(
    bridge.run('browser-a', 'groups', []),
    (err) => err.status === 401,
  );
  assert.equal(network.filter((p) => p === '/api/auth/logout').length, 2);
});

test('D07-03 projects thread unread and root previews from server reads', async () => {
  const room = { id: '11111111-1111-4111-8111-111111111111', name: 'Topics', revision: 1,
    created_at: '2026-12-03T00:00:00.000Z', updated_at: '2026-12-03T00:00:00.000Z' };
  const root = { id: 'root', seq: '1', authorId: 'other', author: { name: 'Other', kind: 'human' },
    content: [{ type: 'text', text: 'Root topic' }], createdAt: '2026-12-03T00:00:01.000Z', threadRootId: null, replyCount: 1, mentions: [] };
  const reply = { id: 'reply', seq: '2', authorId: 'other', author: { name: 'Other', kind: 'human' },
    content: [{ type: 'text', text: 'New reply' }], createdAt: '2026-12-03T00:00:02.000Z', threadRootId: 'root', mentions: [] };
  const { groups } = await groupAction('groups', [], member, async url => {
    if (url.endsWith('/snapshot')) return { room, members: [member], messages: [root, reply],
      reads: [{ thread_key: 'main', read_seq: '1' }, { thread_key: 'root', read_seq: '0', following: true }] };
    if (url.endsWith('/plans')) return [];
    return [room];
  });
  const group = groups[0];
  assert.equal(group.threads.length, 1);
  assert.deepEqual(group.threads[0].unread, { count: 1, mentioned: false, latest: 2 });
  assert.equal(group.threads[0].following, true);
  assert.equal(group.threads[0].lastReply.text, 'New reply');
  const rootView = group.messages.find(message => message.id === 'root');
  assert.equal(rootView.threadUnread.count, 1);
  assert.equal(rootView.threadPreview.replies[0].text, 'New reply');
  assert.equal(group.serverUnread.count, 1);
});

test('D07 latest progress reorders tasks without treating a background update as new input', () => {
  const room = { id: '11111111-1111-4111-8111-111111111111' };
  const row = (id, createdAt, updatedAt) => sessionRow({ room, plan: { id, createdAt, updatedAt } });
  const older = row('first', 1000, 5000);
  const newer = row('second', 3000, 4000);
  assert.ok(getSessionListActivityAt(older) > getSessionListActivityAt(newer));
  const snoozed = { ...older, snoozedAt: new Date(2500).toISOString(), snoozedUntil: new Date(9000).toISOString() };
  assert.equal(taskSnoozeUntil(snoozed), 9000);
});

test('D07 only a task’s own new note wakes it, not another room message', async () => {
  const room = { id: '11111111-1111-4111-8111-111111111111' };
  const iso = ms => new Date(ms).toISOString();
  const messages = [{ id: 'note', seq: 1, createdAt: iso(6000) }, { id: 'other', seq: 2, createdAt: iso(8000) }];
  const { groups } = await groupAction('groups', [], member, async url => {
    if (url.endsWith('/snapshot')) return { room, messages };
    if (url.endsWith('/plans')) return [{ id: 'first', created_at: iso(1000), updated_at: iso(7000), note_message_ids: ['note'] }];
    return [room];
  });
  const row = sessionRow({ room, plan: groups[0].plans[0] });
  const snoozed = { ...row, snoozedUntil: iso(9000) };
  assert.equal(taskSnoozeUntil({ ...snoozed, snoozedAt: iso(2500) }), 0);
  assert.equal(taskSnoozeUntil({ ...snoozed, snoozedAt: iso(6500) }), 9000);
});

test('D07-03 thread result carries the pre-open read position and following state', async () => {
  const room = { id: '11111111-1111-4111-8111-111111111111', members: [member] };
  const root = { id: 'root', seq: '1', authorId: 'other', author: { name: 'Other', kind: 'human' },
    content: [{ type: 'text', text: 'Root' }], createdAt: '2026-12-03T00:00:01.000Z', threadRootId: null, replyCount: 1 };
  const reply = { id: 'reply', seq: '2', authorId: 'other', author: { name: 'Other', kind: 'human' },
    content: [{ type: 'text', text: 'Reply' }], createdAt: '2026-12-03T00:00:02.000Z', threadRootId: 'root' };
  const reads = [{ thread_key: 'root', read_seq: '1', following: true }];
  const readCalls = [];
  const result = await groupAction('thread', [{ groupId: room.id, rootId: 'root', markRead: true }], member, async (url, method, body) => {
    if (url.endsWith('/snapshot')) return { room, members: [member], messages: [root, reply], reads };
    if (url.includes('/messages?')) return [reply];
    if (url.endsWith('/read')) { readCalls.push(body); return { readSeq: '2' }; }
    throw new Error(url);
  });
  assert.equal(result.ok, true);
  assert.equal(result.readBefore, 1);
  assert.equal(result.following, true);
  assert.equal(readCalls[0].readSeq, 2);
  assert.equal(readCalls[0].threadRootId, 'root');
});

test('D07 paired Host only updates the signed-in owner’s hidden lists and keeps Host pins', async t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'd07-sidebar-'));
  const previous = process.env.CINDY_HOST_DATA_DIR;
  process.env.CINDY_HOST_DATA_DIR = dir;
  t.after(() => {
    if (previous === undefined) delete process.env.CINDY_HOST_DATA_DIR;
    else process.env.CINDY_HOST_DATA_DIR = previous;
    fs.rmSync(dir, { recursive: true, force: true });
  });
  const input = { dataDir: dir, ownerId: member.id };
  const initial = { pinnedOrder: ['pin'], hiddenProjectKeys: ['project'], hiddenMainViewGhostIds: ['main'] };
  writeSidebarSettings(input, initial);
  const { bridge } = mockService();
  await login(bridge);
  const run = (action, args = []) => bridge.run('browser-a', action, args);
  assert.deepEqual((await run('state')).sidebar, initial);
  await assert.rejects(run('sidebarSet', [{ ownerId: 'other', hiddenProjectKeys: [] }]), /account changed/i);
  await run('sidebarSet', [{ ownerId: member.id, hiddenProjectKeys: ['new'], pinnedOrder: [] }]);
  assert.deepEqual(readProfileSettings(input).sidebar, { ...initial, hiddenProjectKeys: ['new'] });
});
