/**
 * S05 / D07-04 relay acceptance: the real self-hosted sharing handler.
 *
 * Drives `createAgentNetSharing.handle` (the exact authority the self-hosted
 * Agent-Net relay serves) with an in-memory durable store and three synthetic
 * accounts. It covers every route needed by the four-state matrix: create,
 * private read, invite, join, read/collaborate permissions, invitation
 * revocation/expiry, member removal, and share closure.
 *
 * Run with:
 *
 *   node --import tsx selfhost/tests/shared_task_relay_acceptance.mjs
 */
import assert from 'node:assert/strict';
import { emptySharingState } from '../../packages/device-link-sharing/src/repositories.ts';
import { createAgentNetSharing } from '../../packages/agent-net-relay/src/sharing.ts';

function fixture() {
  let state = emptySharingState();
  let revision = 0;
  const storage = {
    read: () => structuredClone(state),
    revision: () => revision,
    transaction: async (work) => {
      const draft = structuredClone(state);
      const result = await work(draft);
      state = draft;
      revision++;
      return result;
    },
  };
  const actors = {
    owner: { accountId: 'owner-account', deviceId: 'owner-device', networkId: 'private:unit' },
    guest: { accountId: 'guest-account', deviceId: 'guest-device', networkId: 'private:unit' },
    outsider: { accountId: 'outsider-account', deviceId: 'outsider-device', networkId: 'private:unit' },
  };
  const auth = (req) => {
    const match = /^Bearer (.+)$/.exec(req.headers?.authorization ?? '');
    const actor = match && actors[match[1]];
    if (!actor) throw Object.assign(new Error('UNAUTHORIZED'), { code: 'UNAUTHORIZED', statusCode: 401 });
    return actor;
  };
  const requests = [];
  const host = {
    storage,
    member: async (req) => {
      const actor = auth(req);
      return { networkId: actor.networkId, deviceId: actor.deviceId, subject: actor.accountId };
    },
    hostStatus: async () => ({ online: true, capabilities: ['provider-share-v1'] }),
    changed: () => undefined,
    requests: () => requests,
    saveRequest: async (request) => { requests.push(request); },
    grant: () => { throw new Error('no grants in this fixture'); },
    remember: async () => undefined,
    rootPublicKey: () => 'root-public-key',
    now: () => Date.now(),
  };
  const sharing = createAgentNetSharing({
    authenticate: async (req) => auth(req),
    providers: { hostCapability: 'provider-share-v1', identityCards: {
      verify: async () => { throw new Error('provider cards are outside this acceptance'); },
      inspect: async () => { throw new Error('provider cards are outside this acceptance'); },
    } },
  }, host);
  async function call(token, method, path, body) {
    const bytes = body === undefined ? Buffer.alloc(0) : Buffer.from(JSON.stringify(body));
    const req = { method, url: '/api/agent-net/sharing' + path,
      headers: { authorization: 'Bearer ' + token, ...(body === undefined ? {} : { 'content-type': 'application/json' }) } };
    try {
      return { status: 200, body: await sharing.handle(req, bytes) };
    } catch (error) {
      return { status: error.statusCode ?? 500, code: error.code, message: error.message };
    }
  }
  return { call };
}

const { call } = fixture();
const created = await call('owner', 'POST', '/shared-tasks', { sessionId: 'relay-session', title: 'Relay task' });
assert.equal(created.status, 200);
const taskId = created.body.sharedTaskId;
assert.equal((await call('outsider', 'GET', '/shared-tasks/' + taskId)).status, 404);

const invite = await call('owner', 'POST', '/shared-tasks/' + taskId + '/invites', { permission: 'read', expiresInMs: 60_000 });
assert.equal(invite.status, 200);
assert.equal(invite.body.permission, 'read');
assert.equal(typeof invite.body.expiresAt, 'number');
const joined = await call('guest', 'POST', '/shared-tasks/join', { invitation: invite.body.invitation, displayName: 'Relay guest' });
assert.equal(joined.status, 200);
assert.equal(joined.body.permission, 'read');
const memberId = joined.body.memberId;
assert.equal((await call('guest', 'GET', '/shared-tasks/' + taskId)).body.guests[0].permission, 'read');
assert.equal((await call('owner', 'GET', '/shared-tasks/' + taskId)).body.guests[0].permission, 'read');
assert.equal((await call('guest', 'POST', '/shared-tasks/' + taskId + '/members/' + memberId + '/permission', { permission: 'collaborate' })).status, 403);
assert.equal((await call('owner', 'POST', '/shared-tasks/' + taskId + '/members/' + memberId + '/permission', { permission: 'collaborate' })).body.permission, 'collaborate');
assert.equal((await call('guest', 'GET', '/shared-tasks/' + taskId)).body.guests[0].permission, 'collaborate');

const revokedInvite = await call('owner', 'POST', '/shared-tasks/' + taskId + '/invites', { permission: 'read' });
assert.equal((await call('owner', 'POST', '/shared-tasks/' + taskId + '/invites/revoke', { invitation: revokedInvite.body.invitation })).body.revoked, true);
assert.equal((await call('outsider', 'POST', '/shared-tasks/join', { invitation: revokedInvite.body.invitation, displayName: 'Revoked' })).status, 404);

const expiring = await call('owner', 'POST', '/shared-tasks/' + taskId + '/invites', { permission: 'read', expiresInMs: 1 });
await new Promise((resolve) => setTimeout(resolve, 5));
const late = await call('outsider', 'POST', '/shared-tasks/join', { invitation: expiring.body.invitation, displayName: 'Late' });
assert.equal(late.status, 410);
assert.equal(late.code, 'SHARED_TASK_INVITATION_EXPIRED');

assert.equal((await call('owner', 'POST', '/shared-tasks/' + taskId + '/members/' + memberId + '/remove', {})).status, 200);
assert.equal((await call('guest', 'GET', '/shared-tasks/' + taskId)).status, 404);
assert.equal((await call('guest', 'POST', '/shared-tasks/join', { invitation: invite.body.invitation, displayName: 'Guest again' })).status, 403);

const closeInvite = await call('owner', 'POST', '/shared-tasks/' + taskId + '/invites', { permission: 'collaborate' });
const closeJoin = await call('guest', 'POST', '/shared-tasks/join', { invitation: closeInvite.body.invitation, displayName: 'Close guest' });
assert.equal(closeJoin.status, 200);
assert.equal((await call('owner', 'POST', '/shared-tasks/' + taskId + '/close', {})).body.status, 'closed');
assert.equal((await call('guest', 'GET', '/shared-tasks/' + taskId)).status, 404);
assert.equal((await call('outsider', 'POST', '/shared-tasks/join', { invitation: closeInvite.body.invitation, displayName: 'Late close' })).status, 404);
console.log(JSON.stringify({ passed: 1, taskId, routes: ['create', 'invite', 'join', 'read', 'setPermission', 'revoke', 'expire', 'remove', 'close'] }, null, 2));
