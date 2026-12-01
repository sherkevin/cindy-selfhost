// The unmodified v0.1.150 mobile chat client creates no plans itself, but it loads, starts,
// continues, edits, dismisses and stops the plans a group's organizer opened. This drives those
// own methods over loopback HTTPS against the real service and a synthetic step executor.
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {createRequire} from 'node:module';
const {createChatServerClient, chatGroupView} = createRequire(import.meta.url)(process.argv[2]);
const base = new URL(process.env.PLAN_TEST_BASE);
assert.equal(base.hostname, '127.0.0.1');
const token = process.env.PLAN_TEST_TOKEN, owner = process.env.PLAN_TEST_OWNER;
const botA = process.env.PLAN_TEST_BOT_A, botB = process.env.PLAN_TEST_BOT_B;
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
const plans = async () => request(`/conversations/${room}/plans`);
const executions = async () => request(`/conversations/${room}/executions`);
const planCalls = () => wire.filter(([method, path]) => /\/plans(\/[^/?]+)?(\?.*)?$/.test(path) && method !== 'POST');
const planPosts = () => wire.filter(([method, path]) => method === 'POST' && /\/plans(\/[^/]+)?$/.test(path));

const room = (await request('/conversations', 'POST', {
  operationId: randomUUID(), kind: 'group', name: 'Plan fixture', participants: [botA, botB],
})).id;
async function openPlan(text, steps) {
  const source = await request(`/conversations/${room}/messages`, 'POST', {
    operationId: randomUUID(), content: [{type: 'text', text}], mentions: [],
    deferExecution: true, mentionsAll: false, planningMode: 'explicit'});
  // Match the pinned desktop host: an arrangement is held before it creates a card.
  // No ordinary reply may be queued ahead of the planned turn, even in default all mode.
  assert.equal((await executions()).filter(row => row.source_message_id === source.id).length, 0);
  return request(`/conversations/${room}/plans`, 'POST', {
    operationId: randomUUID(), sourceMessageId: source.id, organizerId: steps[0].botId,
    request: text, steps});
}
async function claim(bot) {
  return (await request('/executions/claim', 'POST',
    {operationId: randomUUID(), executorId: `worker-${bot.slice(0, 8)}`}, bot)).execution;
}
async function complete(work, text) {
  await request(`/conversations/${room}/executions/${work.id}`, 'POST',
    {operationId: randomUUID(), executorId: `worker-${work.bot_id.slice(0, 8)}`, epoch: work.epoch,
     action: 'complete', content: [{type: 'text', text}]}, work.bot_id);
}

const client = createChatServerClient(request);
const steps = () => [{botId: botA, task: 'Build'}, {botId: botB, task: 'Review'}];

// The client reads the plan, the card on the request message and its management state.
let plan = await openPlan('Build it', steps());
let page = await client.load(room);
let group = chatGroupView(page, owner);

assert.equal(page.plans.length, 1);
assert.equal(page.plans[0].status, 'proposed');
const card = group.messages.find(message => message.planId === plan.id);
assert.equal(card?.kind, 'plan');
assert.equal(group.plans[0].canManage, true);
assert.equal(group.plans[0].canStop, true);
assert.deepEqual(group.plans[0].steps.map(step => step.botId), [botA, botB]);

// Start through the client's own action; the first step becomes an ordinary claimable execution.
await client.actPlan(room, page.plans[0], {action: 'start'}, randomUUID());
let running = (await plans())[0];
assert.equal(running.status, 'running');
assert.equal(running.current_step, 0);
let queued = (await executions())[0];
assert.equal(queued.plan_id, plan.id);
assert.equal(queued.plan_step, 0);
assert.equal(queued.bot_id, botA);
const first = await claim(botA);
assert.equal(first.plan_step, 0);
await complete(first, 'Built');
page = await client.load(room);
group = chatGroupView(page, owner);
assert.equal(page.plans[0].status, 'waiting');
assert.equal(page.plans[0].steps[0].status, 'done');
assert.equal(group.messages.length, 1 + 1); // request card and the step's answer

// Continue starts the second step; its own completion ends the plan.
await client.actPlan(room, page.plans[0], {action: 'continue'}, randomUUID());
const second = await claim(botB);
assert.equal(second.plan_step, 1);
await complete(second, 'Reviewed');
page = await client.load(room);
assert.equal(page.plans[0].status, 'done');
assert.equal(page.plans[0].steps[1].status, 'done');
assert.equal(chatGroupView(page, owner).openPlan, null);

// Edits the client offers before start: remove a step, hand another to a different companion.
const edit = await openPlan('Ship it', [{botId: botA, task: 'Build'}, {botId: botB, task: 'Review'}]);
page = await client.load(room);
let editable = page.plans.find(row => row.id === edit.id);
await client.actPlan(room, editable, {action: 'remove', position: 1}, randomUUID());
editable = (await plans()).find(row => row.id === edit.id);
assert.deepEqual(editable.steps.map(step => step.botId), [botA]);
await client.actPlan(room, editable, {action: 'reassign', position: 0, botId: botB}, randomUUID());
editable = (await plans()).find(row => row.id === edit.id);
assert.equal(editable.steps[0].botId, botB);
await client.actPlan(room, editable, {action: 'dismiss'}, randomUUID());
assert.equal((await plans()).find(row => row.id === edit.id).status, 'dismissed');

// Stop-all ends the account's open plan through its own stop path before touching executions.
const stoppable = await openPlan('Stop this', steps());
page = await client.load(room);
const target = page.plans.find(row => row.id === stoppable.id);
await client.actPlan(room, target, {action: 'start'}, randomUUID());
const runningWork = await claim(botA);
await client.stop(room, 'stop-all');
const stopped = (await plans()).find(row => row.id === stoppable.id);
assert.equal(stopped.status, 'stopped');
assert.equal((await executions()).find(row => row.id === runningWork.id).status, 'stopping');
await request(`/conversations/${room}/executions/${runningWork.id}`, 'POST',
  {operationId: randomUUID(), executorId: `worker-${botA.slice(0, 8)}`, epoch: runningWork.epoch,
   action: 'cancel'}, botA);
assert.equal((await executions()).find(row => row.id === runningWork.id).status, 'cancelled');

// A closed plan is still readable by id for its card, but it is no longer open.
const closed = await request(`/conversations/${room}/plans?ids=${stoppable.id}`);
assert.equal(closed[0].status, 'stopped');
assert.equal(planPosts().length >= 7, true);
console.log(JSON.stringify({result: 'PASS', upstream: 'v0.1.150', httpRequests: wire.length,
  planReads: planCalls().length, planPosts: planPosts().length,
  cardLinked: true, started: true, continued: true, completed: true,
  removed: true, reassigned: true, dismissed: true, stoppedByStopAll: true,
  scope: 'unmodified mobile chat client plan load and actions over loopback HTTPS; synthetic step executor, no model'}));
