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
