// The unmodified v0.1.150 mobile chat client stops one of my companion's turns
// through its own stop path: it names the run it saw and the server ends only that run.
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {createRequire} from 'node:module';
const {createChatServerClient} = createRequire(import.meta.url)(process.argv[2]);
const base = new URL(process.env.STOP_TEST_BASE);
assert.equal(base.hostname, '127.0.0.1');
const token = process.env.STOP_TEST_TOKEN, owner = process.env.STOP_TEST_OWNER, bot = process.env.STOP_TEST_BOT;
const wire = [];
async function request(path, method = 'GET', body, actorId, signal) {
  const headers = {Authorization: `Bearer ${token}`};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (actorId) headers['X-Chat-Actor'] = actorId;
  const response = await fetch(base.href + path, {
    method, headers, signal, body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json();
  wire.push([method, path, response.status]);
  if (!response.ok) {
    throw Object.assign(new Error(`${method} ${path} returned ${response.status}: ${data.error?.code}`), {
      status: response.status, code: data.error?.code,
    });
  }
  return data;
}
const executions = async room => request(`/conversations/${room}/executions`);
const controls = () => wire.filter(([, path]) => path.includes('/control'));

assert.equal((await request('/me')).actor.id, owner);
const room = (await request('/conversations', 'POST', {
  operationId: randomUUID(), kind: 'group', name: 'Stop fixture', participants: [bot],
})).id;
async function mention(text) {
  return request(`/conversations/${room}/messages`, 'POST', {
    operationId: randomUUID(), content: [{type: 'text', text}], mentions: [bot],
  });
}
async function settle(work, fields) {
  return request(`/conversations/${room}/executions/${work}`, 'POST',
    {operationId: randomUUID(), executorId: 'worker-1', epoch: 1, ...fields}, bot);
}

const client = createChatServerClient(request);

// A queued turn: the client names the run that would have started (epoch + 1).
await mention('First request');
const queued = (await executions(room))[0];
assert.equal(queued.status, 'queued');
await client.stop(room, 'stop-queued');
assert.deepEqual(controls().at(-1), ['POST', `/conversations/${room}/executions/${queued.id}/control?runEpoch=1`, 200]);
assert.equal((await executions(room)).find(row => row.id === queued.id).status, 'cancelled');

// A running turn: the client names the lease it saw (the current epoch).
await mention('Second request');
const started = await request('/executions/claim', 'POST',
  {operationId: randomUUID(), executorId: 'worker-1'}, bot);
assert.equal(started.execution.status, 'running');
assert.equal(started.execution.epoch, 1);
const running = started.execution;
await client.stop(room, 'stop-running');
assert.deepEqual(controls().at(-1), ['POST', `/conversations/${room}/executions/${running.id}/control?runEpoch=1`, 200]);
assert.equal((await executions(room)).find(row => row.id === running.id).status, 'stopping');

// The runner learns the stop at its heartbeat, its finished answer is refused, and it ends the turn.
assert.deepEqual(await settle(running.id, {action: 'heartbeat'}), {stopping: true});
let refused;
try {
  await settle(running.id, {action: 'complete', content: [{type: 'text', text: 'late answer'}]});
} catch (error) { refused = error; }
assert.equal(refused?.status, 409);
assert.equal(refused?.code, 'EXECUTION_STOPPING');
await settle(running.id, {action: 'cancel'});
assert.equal((await executions(room)).find(row => row.id === running.id).status, 'cancelled');

// Only the two requests are in the group: neither stopped turn left an answer behind.
const page = await request(`/conversations/${room}/messages?limit=100`);
assert.equal(page.length, 2);

console.log(JSON.stringify({result: 'PASS', upstream: 'v0.1.150', httpRequests: wire.length,
  clientStopCalls: controls().length,
  queuedRunNamed: true, runningRunNamed: true, stoppingVisibleToRunner: true,
  lateAnswerRefused: true, cancelledAfterRunnerEnds: true,
  scope: 'unmodified mobile chat client stop path over loopback HTTPS against the real service; synthetic executor, no model'}));
