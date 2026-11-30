import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';

const { createChatServerClient } = createRequire(import.meta.url)(process.argv[2]);
const { subscribeChatServer } = createRequire(import.meta.url)(join(dirname(process.argv[2]), 'subscription.cjs'));
const base = new URL(process.env.MOBILE_TEST_BASE);
assert.equal(base.hostname, '127.0.0.1');
const credentials = process.env.MOBILE_TEST_TOKEN;
const requests = [];

// This is the mobile client's ChatRequest boundary. Node fetch sends each request
// to the real service. The app normally supplies its credentials through apiFetch.
async function request(path, method = 'GET', body, actorId, signal) {
  const headers = { Authorization: `Bearer ${credentials}` };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (actorId) headers['X-Chat-Actor'] = actorId;
  const res = await fetch(base.href + path, {
    method, headers, signal, body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json();
  requests.push([method, path, res.status]);
  if (!res.ok) {
    throw Object.assign(new Error(`${method} ${path} returned ${res.status}: ${data.error?.code}`), { status: res.status });
  }
  return data;
}

const writer = createChatServerClient(request);
const reader = createChatServerClient(request);
assert.equal(await writer.me(), process.env.MOBILE_TEST_OWNER);
assert.deepEqual(await reader.list(), []);

// Seed through the service's real write endpoints; room creation is not claimed
// as an upstream mobile method under test.
const bot = await request('/actors', 'POST', {
  operationId: randomUUID(), externalId: randomUUID(), name: 'Reviewer', kind: 'bot',
});
const room = await request('/conversations', 'POST', {
  operationId: randomUUID(), kind: 'group', name: 'Mobile wire fixture', participants: [bot.id],
});
const rooms = await reader.list();
assert.equal(rooms.length, 1);
assert.equal(rooms[0].id, room.id);
assert.equal(rooms[0].name, 'Mobile wire fixture');

const scope = `conversation:${room.id}`;
const snapshot = await request(`/conversations/${room.id}/snapshot`);
const subscriptionReady = Promise.withResolvers();
const messageEvent = Promise.withResolvers();
const reactionEvent = Promise.withResolvers();
const subscribe = subscribeChatServer({
  baseUrl: base.origin,
  token: async () => credentials,
  current: () => true,
  socket: url => new WebSocket(url),
  ready: async actorId => {
    assert.equal(actorId, process.env.MOBILE_TEST_OWNER);
    return { scope, cursor: snapshot.cursor };
  },
  available: () => subscriptionReady.resolve(),
  unavailable: () => subscriptionReady.reject(new Error('Mobile subscription lost before ready')),
  receive: frame => {
    const event = frame.changes.find(item => item.type === 'message.created');
    if (event) messageEvent.resolve({ scope: frame.scope, cursor: frame.cursor, event });
    const reaction = frame.changes.find(item => item.type === 'reaction.changed');
    if (reaction) reactionEvent.resolve(reaction);
  },
  changed: () => { throw new Error('Unexpected legacy reload'); },
});
function bounded(promise, phase) {
  const deadline = AbortSignal.timeout(5000);
  return Promise.race([promise, new Promise((_, reject) => deadline.addEventListener(
    'abort', () => reject(new Error(`No live mobile ${phase} within 5 seconds`)), { once: true }))]);
}
await bounded(subscriptionReady.promise, 'subscription');

const input = {
  clientId: randomUUID(), text: 'Please review the fixture.',
  mentions: { all: false, botIds: [bot.id] },
};
const posted = await writer.send(room.id, input);
const received = await bounded(messageEvent.promise, 'message event');
assert.equal(received.scope, scope);
assert.equal(received.event.entityId, posted.id);
assert(BigInt(received.cursor) > BigInt(snapshot.cursor));
assert.deepEqual(posted.mentions, [bot.id]);
assert.equal(posted.authorId, process.env.MOBILE_TEST_OWNER);
assert.deepEqual(posted.content, [{ type: 'text', text: input.text }]);
const replay = await writer.send(room.id, input);
assert.equal(replay.id, posted.id);
const messages = await reader.history(room.id);
assert.deepEqual(messages.messages.map(msg => msg.id), [posted.id]);
assert.equal(messages.before, null);
const detail = await reader.message(room.id, posted.id);
assert.deepEqual(detail, posted);
await writer.react(room.id, posted.id, '👍', true, randomUUID());
assert.equal((await bounded(reactionEvent.promise, 'reaction event')).entityId, posted.id);
assert.deepEqual((await reader.message(room.id, posted.id)).reactions, [{ emoji: '👍', count: 1, me: true }]);
await writer.react(room.id, posted.id, '👍', false, randomUUID());
assert.deepEqual((await reader.message(room.id, posted.id)).reactions, []);
subscribe();

console.log(JSON.stringify({
  upstream: 'makecindy/cindy v0.1.150', commit: '49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815',
  result: 'PASS', clientMethods: ['me','list','send','history','message','react'],
  checks: ['identity','room discovery','targeted mention','idempotent write','second-client history','message detail','WSS authenticated actor','WSS live message event','reaction add/remove','WSS reaction event'],
  httpStatusCodes: requests.map(([, ,status]) => status),
}));
