/**
 * Task & partner preview: the Web adapter against a real self-hosted Chat Server.
 *
 * This is the runnable half of P07/S01/S03/S07/S09/B01 in this worktree. The Desktop renderer
 * needs an Electron/pnpm build (blocked here; see selfhost/docs/TASK-PREVIEW.zh-CN.md), so this
 * test drives the same adapter and HTTP routes the renderer uses:
 *
 *   account → partner (bot actor) → group ("project") → instruction → plan ("task")
 *   → execution claimed and completed by the partner → result message → history after restart.
 *
 * It needs only Node's built-in test runner/fetch and the Python venv with aiohttp:
 *
 *   <venv>/bin/python -m pip install -r selfhost/chat/requirements.txt
 *   node --test selfhost/tests/task_preview_group_actions.mjs
 *
 * Set CINDY_PYTHON to the interpreter (default python3) and CINDY_TEST_TMP to a scratch
 * directory (default: the sibling `tmp` under the isolated verification root).
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { groupAction } from '../../apps/host/src/selfhost-web-groups.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, '..', '..');
const python = process.env.CINDY_PYTHON || 'python3';
const tmpBase = process.env.CINDY_TEST_TMP || path.resolve(here, '..', '..', '..', '..', 'tmp');

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.unref();
    server.on('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address();
      server.close(() => resolve(port));
    });
  });
}

function initUser(db, name) {
  const result = spawnSync(python, [path.join(repo, 'selfhost/chat/server.py'), '--db', db, 'init-user', name], {
    encoding: 'utf8',
    env: { ...process.env, PYTHONPATH: path.join(repo, 'selfhost/chat') },
  });
  assert.equal(result.status, 0, result.stderr);
  return JSON.parse(result.stdout);
}

async function waitFor(url, deadline = Date.now() + 20_000) {
  for (;;) {
    try {
      const response = await fetch(url);
      if (response.ok) return response;
    } catch {
      // not listening yet
    }
    if (Date.now() > deadline) throw new Error(`Chat Server did not start: ${url}`);
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
}

async function startServer(db, port) {
  const child = spawn(python, [path.join(repo, 'selfhost/chat/server.py'), '--db', db, 'serve', '--port', String(port)], {
    stdio: ['ignore', 'pipe', 'pipe'],
    env: { ...process.env, PYTHONPATH: path.join(repo, 'selfhost/chat') },
  });
  let stderr = '';
  child.stderr.on('data', (chunk) => { stderr += chunk; });
  await waitFor(`http://127.0.0.1:${port}/api/auth/providers`);
  return {
    child,
    base: `http://127.0.0.1:${port}`,
    stop: () => new Promise((resolve) => {
      if (child.exitCode !== null) return resolve();
      child.once('exit', resolve);
      child.kill('SIGTERM');
    }),
    stderr: () => stderr,
  };
}

/** The Host's private `request(path, method, body)` shape, with the account bearer. */
function transport(base, token, actor) {
  return async (pathname, method = 'GET', body) => {
    const response = await fetch(new URL(pathname, base), {
      method,
      headers: {
        'content-type': 'application/json',
        authorization: `Bearer ${token}`,
        ...(actor ? { 'x-chat-actor': actor } : {}),
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    const payload = await response.json().catch(() => null);
    if (!response.ok) {
      throw Object.assign(new Error(payload?.error?.code || 'CHAT_REQUEST_FAILED'), {
        status: response.status,
        code: payload?.error?.code,
        details: payload?.error?.details,
      });
    }
    return payload;
  };
}

test('partner → group → instruction → plan task → result, with history after restart', async (t) => {
  fs.mkdirSync(tmpBase, { recursive: true });
  const dir = fs.mkdtempSync(path.join(tmpBase, 'task-preview-'));
  const db = path.join(dir, 'chat.sqlite');
  const owner = initUser(db, 'Preview owner');
  assert.ok(owner.actorId);
  const account = { id: owner.actorId, displayName: 'Preview owner' };

  let server = await startServer(db, await freePort());
  t.after(async () => {
    await server.stop();
    fs.rmSync(dir, { recursive: true, force: true });
  });
  const request = transport(server.base, owner.token);

  // --- Partner: create a named companion and give it a role/profile in the project ----------
  const partner = await request('/v1/actors', 'POST', {
    kind: 'bot', externalId: 'preview-partner', name: 'Preview partner',
    operationId: 'create-preview-partner',
  });
  assert.equal(partner.kind, 'bot');
  const profiled = await request(`/v1/actors/${partner.id}/profile`, 'POST', {
    name: 'Preview partner', avatar: 'cindy://avatar/preset/builder', avatarSource: null,
  });
  assert.equal(profiled.name, 'Preview partner');
  const owned = await groupAction('ownedBots', [], account, request);
  assert.equal(owned.ok, true);
  assert.deepEqual(owned.bots.map((bot) => bot.actorId), [partner.id]);

  // --- Project: create a group with the partner as a member -------------------------------
  const created = await groupAction('createGroup', [{
    name: 'Preview project', botIds: [partner.id], operationId: 'create-preview-project',
  }], account, request);
  assert.equal(created.ok, true, JSON.stringify(created));
  const groupId = created.groupId;

  const listed = await groupAction('groups', [], account, request);
  assert.equal(listed.ok, true);
  const summary = listed.groups.find((group) => group.id === groupId);
  assert.ok(summary, 'the new project appears in the partner list');
  assert.deepEqual(summary.members.map((member) => member.actorId), [owner.actorId, partner.id]);
  assert.equal(summary.members[1].actorKind, 'bot');
  assert.equal(summary.members[1].displayName, 'Preview partner');

  // --- Instruction: the person sends text that names the partner --------------------------
  const sent = await groupAction('send', [{
    groupId,
    text: 'Deliver the preview page and report the working directory.',
    clientId: 'preview-instruction-1',
    mentions: { botIds: [partner.id], all: false },
  }], account, request);
  assert.equal(sent.ok, true, JSON.stringify(sent));

  // The Chat Server queued one turn for the mentioned companion.
  const executions = await request(`/v1/conversations/${groupId}/executions`);
  assert.equal(executions.length, 1);
  assert.equal(executions[0].bot_id, partner.id);
  assert.equal(executions[0].status, 'queued');

  // Run control: the owner stops the queued turn (a queued row's next run is epoch + 1).
  const stopped = await groupAction('executionControl', [{
    groupId, executionId: executions[0].id, action: 'stop', runEpoch: executions[0].epoch + 1,
  }], account, request);
  assert.equal(stopped.ok, true, JSON.stringify(stopped));
  assert.equal(stopped.execution.status, 'cancelled');

  // --- Task: the organizer arranges the request into a named plan step --------------------
  const sourceMessageId = sent.messageId;
  const plan = await request(`/v1/conversations/${groupId}/plans`, 'POST', {
    operationId: 'create-preview-plan',
    sourceMessageId,
    organizerId: partner.id,
    request: 'Deliver the preview page and report the working directory.',
    steps: [{ botId: partner.id, task: 'Write the preview page in the project folder.' }],
  });
  assert.equal(plan.status, 'proposed');

  // The adapter projects the 安排卡 and the plan, so the renderer's task surfaces are not empty.
  let detail = await groupAction('group', [groupId], account, request);
  assert.equal(detail.ok, true);
  const planCardMessage = detail.group.messages.find((message) => message.planId === plan.id);
  assert.ok(planCardMessage, 'the plan card is projected with its planId');
  assert.equal(detail.group.plans.length, 1);
  assert.equal(detail.group.plans[0].id, plan.id);
  assert.equal(detail.group.plans[0].steps[0].botId, partner.id);
  assert.equal(detail.group.plans[0].steps[0].task, 'Write the preview page in the project folder.');
  assert.equal(detail.group.openPlan?.id, plan.id);
  assert.equal(detail.group.openPlan?.status, 'proposed');
  assert.equal(detail.group.openPlan?.stepCount, 1);

  // --- Progress: start the plan, claim the execution as the partner, complete it ----------
  const started = await groupAction('planAction', [{
    groupId, planId: plan.id, action: 'start',
  }], account, request);
  assert.equal(started.ok, true, JSON.stringify(started));
  assert.equal(started.plan.status, 'running');

  const running = await request(`/v1/conversations/${groupId}/executions`);
  const active = running.find((execution) => execution.plan_id === plan.id);
  assert.ok(active, 'starting the plan queued its first step');
  assert.equal(active.status, 'queued');

  // The partner's computer claims the turn (header names the bot; the account owns it).
  const botRequest = transport(server.base, owner.token, partner.id);
  const claimed = await botRequest('/v1/executions/claim', 'POST', {
    operationId: 'claim-preview-step', executorId: 'preview-computer', executionId: active.id,
  });
  assert.ok(claimed.execution, 'the partner claims its queued turn');
  assert.equal(claimed.execution.id, active.id);
  const epoch = claimed.execution.epoch;

  await botRequest(`/v1/conversations/${groupId}/executions/${active.id}`, 'POST', {
    operationId: 'complete-preview-step',
    action: 'complete',
    epoch,
    executorId: 'preview-computer',
    content: [{ type: 'text', text: 'Preview page written to the project folder.' }],
  });

  // --- Result + history: reload projects the result and keeps the plan's state ------------
  detail = await groupAction('group', [groupId], account, request);
  assert.equal(detail.ok, true);
  const result = detail.group.messages.find((message) => message.content === 'Preview page written to the project folder.');
  assert.ok(result, 'the partner result is in the project history');
  assert.equal(result.authorBotId, partner.id);
  assert.equal(result.authorKind, 'bot');
  assert.equal(detail.group.plans[0].status, 'done');
  assert.equal(detail.group.plans[0].currentStep, 0);

  // A page read must not duplicate or reorder the instruction/result pair.
  const newest = detail.group.messages.at(-1).sequence;
  const page = await groupAction('group', [groupId, { beforeSequence: newest + 1 }], account, request);
  assert.equal(page.ok, true);
  assert.deepEqual(page.group.messages.map((message) => message.id), detail.group.messages.map((message) => message.id));

  // --- Restart: the same database restores project, partner, plan and history ------------
  await server.stop();
  server = await startServer(db, await freePort());
  const restarted = transport(server.base, owner.token);
  const restored = await groupAction('group', [groupId], account, restarted);
  assert.equal(restored.ok, true);
  assert.equal(restored.group.name, 'Preview project');
  assert.equal(restored.group.members[1].displayName, 'Preview partner');
  assert.equal(restored.group.plans[0].id, plan.id);
  assert.equal(restored.group.plans[0].steps[0].task, 'Write the preview page in the project folder.');
  assert.ok(restored.group.messages.some((message) => message.id === result.id));
  assert.equal(restored.group.readSequence, detail.group.readSequence);
});

test('partner management, group settings and read state go through the Web adapter', async (t) => {
  fs.mkdirSync(tmpBase, { recursive: true });
  const dir = fs.mkdtempSync(path.join(tmpBase, 'task-preview-manage-'));
  const db = path.join(dir, 'chat.sqlite');
  const owner = initUser(db, 'Manage owner');
  const account = { id: owner.actorId, displayName: 'Manage owner' };
  let server = await startServer(db, await freePort());
  t.after(async () => {
    await server.stop();
    fs.rmSync(dir, { recursive: true, force: true });
  });
  const request = transport(server.base, owner.token);

  const first = await request('/v1/actors', 'POST', {
    kind: 'bot', externalId: 'manager-first', name: 'First partner', operationId: 'first',
  });
  // Partner creation/rename/archive through the renderer's localDb.bots surface.
  const createdPartner = await groupAction('createPartner', [{
    id: 'bot_preview_created', name: 'Created partner', description: 'Preview builder',
  }], account, request);
  assert.equal(createdPartner.ok, true, JSON.stringify(createdPartner));
  assert.equal(createdPartner.partner.name, 'Created partner');
  const gotPartner = await groupAction('getPartner', [createdPartner.partner.id], account, request);
  assert.equal(gotPartner.partner.id, createdPartner.partner.id);
  const renamedPartner = await groupAction('updatePartner', [{
    id: createdPartner.partner.id, name: 'Renamed partner',
  }], account, request);
  assert.equal(renamedPartner.partner.name, 'Renamed partner');
  const archivedPartner = await groupAction('updatePartner', [{
    id: createdPartner.partner.id, enabled: false,
  }], account, request);
  assert.equal(archivedPartner.partner.status, 'archived');
  assert.equal(archivedPartner.partner.enabled, false);
  const second = await request('/v1/actors', 'POST', {
    kind: 'bot', externalId: 'manager-second', name: 'Second partner', operationId: 'second',
  });
  const created = await groupAction('createGroup', [{
    name: 'Manage project', botIds: [first.id], operationId: 'manage-group',
  }], account, request);
  assert.equal(created.ok, true, JSON.stringify(created));
  const groupId = created.groupId;

  // Invite a second partner through the renderer's manage.member action.
  const invited = await groupAction('manage', [{
    groupId, action: { type: 'member', actorId: second.id, action: 'invite' },
  }], account, request);
  assert.equal(invited.ok, true, JSON.stringify(invited));
  let detail = await groupAction('group', [groupId], account, request);
  assert.deepEqual(detail.group.members.map((m) => m.actorId), [owner.actorId, first.id, second.id]);

  // Role management: give the first partner group admin.
  const roled = await groupAction('manage', [{
    groupId, action: { type: 'member', actorId: first.id, action: 'role', role: 'admin' },
  }], account, request);
  assert.equal(roled.ok, true, JSON.stringify(roled));
  detail = await groupAction('group', [groupId], account, request);
  assert.equal(detail.group.members.find((m) => m.actorId === first.id).role, 'admin');

  // Rename the project and its topic (manage.update, with the revision the renderer saw).
  const updated = await groupAction('manage', [{
    groupId,
    action: {
      type: 'update', name: 'Renamed project', topic: 'Preview task', description: '',
      expectedRevision: detail.group.revision,
    },
  }], account, request);
  assert.equal(updated.ok, true, JSON.stringify(updated));
  detail = await groupAction('group', [groupId], account, request);
  assert.equal(detail.group.name, 'Renamed project');
  assert.equal(detail.group.topic, 'Preview task');

  // A sent instruction marks the project read; the adapter reports the server cursor.
  const sent = await groupAction('send', [{
    groupId, text: 'Status check', clientId: 'manage-instruction',
    mentions: { botIds: [first.id], all: false },
  }], account, request);
  assert.equal(sent.ok, true, JSON.stringify(sent));
  const read = await groupAction('manage', [{
    groupId, action: { type: 'read', messageId: sent.messageId },
  }], account, request);
  assert.equal(read.ok, true, JSON.stringify(read));
  detail = await groupAction('group', [groupId], account, request);
  assert.ok(Number(detail.group.readSequence) >= Number(read.readSeq));

  // Per-group notification preference is part of the partner experience.
  const notified = await groupAction('manage', [{
    groupId, action: { type: 'notifications', mode: 'mentions' },
  }], account, request);
  assert.equal(notified.ok, true, JSON.stringify(notified));
  detail = await groupAction('group', [groupId], account, request);
  assert.equal(detail.group.notificationMode, 'mentions');

  // Capabilities the server does not implement fail with a stable code, never a silent success.
  const readers = await groupAction('manage', [{
    groupId, action: { type: 'avatar', actorId: first.id, avatar: { type: 'reset' } },
  }], account, request);
  assert.deepEqual(readers, { ok: false, errorCode: 'UNSUPPORTED_CAPABILITY' });

  await server.stop();
  server = await startServer(db, await freePort());
  const restored = await groupAction('group', [groupId], account, transport(server.base, owner.token));
  assert.equal(restored.group.name, 'Renamed project');
  assert.deepEqual(restored.group.members.map((m) => m.actorId), [owner.actorId, first.id, second.id]);
  assert.equal(restored.group.notificationMode, 'mentions');
});

test('the browser shim exposes the renderer channels for tasks and partners', () => {
  const shim = fs.readFileSync(path.join(repo, 'apps/web/shim.js'), 'utf8');
  for (const channel of [
    'maker.listBotGroups', 'maker.getBotGroup', 'maker.sendBotGroupMessage',
    'maker.createBotGroup', 'maker.updateBotGroup', 'maker.ownedBots',
    'maker.startBotGroupPlan', 'maker.dismissBotGroupPlan', 'maker.continueBotGroupPlan',
    'maker.retryBotGroupPlan', 'maker.editBotGroupPlanStep',
    'maker.chatServer.status', 'maker.chatServer.ownedBots', 'maker.chatServer.manage',
    'maker.chatServer.mask', 'maker.chatServer.mentions', 'maker.chatServer.thread',
    'maker.chatServer.followThread', 'maker.chatServer.reply', 'maker.chatServer.react',
    'maker.chatServer.reactors', 'maker.chatServer.readers', 'maker.chatServer.refreshProfile',
    'localDb.bots.list', 'localDb.bots.get', 'localDb.bots.create', 'localDb.bots.update',
  ]) {
    assert.ok(shim.includes(`'${channel}'`), `shim wires ${channel}`);
  }
  assert.match(shim, /call\('planAction'/);
  assert.match(shim, /call\('manage'/);
});
