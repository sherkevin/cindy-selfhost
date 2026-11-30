import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js';

const [mode, roomId, taskId] = process.argv.slice(2);
const client = new Client({name: 'selfhost-integration-test', version: '1'});
const transport = new StdioClientTransport({
  command: process.execPath, args: [fileURLToPath(new URL('server.mjs', import.meta.url))],
  env: Object.fromEntries(['CINDY_SELFHOST_ORIGIN','CINDY_SELFHOST_PROJECT','CINDY_SELFHOST_GRANT_FILE']
    .map(key => [key, process.env[key]])),
});
async function call(name, args = {}) {
  const result = await client.callTool({name, arguments: args});
  assert(!result.isError, name + ': ' + result.content[0]?.text);
  return JSON.parse(result.content[0].text);
}
try {
  await client.connect(transport);
  assert.equal((await client.listTools()).tools.length, 11);
  if (mode === 'dispatch') {
    const {items} = await call('list_partners');
    const lead = items.find(item => item.name === 'Technical lead');
    const reviewer = items.find(item => item.name === 'Quality reviewer');
    const {roomId} = await call('create_group', {
      name: 'Fixture group', leaderId: lead.id, memberIds: [lead.id, reviewer.id], operationId: randomUUID(),
    });
    assert.equal((await call('list_groups')).items[0].roomId, roomId);
    const group = await call('get_group', {roomId});
    const assignment = {roomId, targetId: reviewer.id, text: 'Check the demonstration.', operationId: randomUUID()};
    const task = await call('dispatch_task', assignment);
    assert.deepEqual(await call('dispatch_task', assignment), task);
    const messages = await call('read_messages', {roomId});
    assert.equal(messages.items.length, 1);
    assert(!group.members.some(member => member.id === messages.items[0].authorId));
    assert.equal((await call('list_tasks', {roomId})).items[0].taskId, task.taskId);
    console.log(JSON.stringify({roomId, taskId: task.taskId, executionId: task.executionId, targetId: reviewer.id}));
  } else {
    assert.equal(mode, 'verify');
    assert.equal((await call('get_task', {roomId, taskId})).status, 'completed');
    const timeline = await call('read_messages', {roomId});
    assert.equal(timeline.items.at(-1).content[0].text, 'Fixture checked.');
    const review = await call('record_review', {
      roomId, taskId, operationId: randomUUID(), decision: 'accepted', note: 'Matched the test record.',
      evidenceMessageId: timeline.items.at(-1).id,
    });
    assert.equal(review.reviewerKind, 'service');
    assert.equal((await call('list_reviews', {roomId, taskId})).items[0].reviewId, review.reviewId);
    assert.equal((await call('list_executions', {roomId})).items.length, 1);
    console.log(JSON.stringify({result:'PASS', tools:11, clientRestarted:true, independentReview:'service'}));
  }
} finally {
  await client.close();
}
