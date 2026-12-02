import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { accountState, applyPatch, buildTasks, parseTaskId, rememberOperation, staleReplay, taskIdFor, validatePatch } from '../../apps/host/src/selfhost-web-inbox.mjs';

const room = { id: '11111111-1111-4111-8111-111111111111', name: 'Synthetic room' };
const planA = { id: 'plan-a', request: 'First synthetic task', status: 'proposed', kind: 'plan',
  sourceMessageId: 'source-a', sourceAvailable: true, noteMessageIds: [],
  steps: [{ position: 1, botName: 'Partner', task: 'Do A' }], currentStep: 1,
  createdAt: 1000, updatedAt: 2000 };
const planB = { id: 'plan-b', request: 'Second synthetic task', status: 'running', kind: 'plan',
  steps: [{ position: 1, botName: 'Partner', task: 'Do B' }], currentStep: 1,
  createdAt: 3000, updatedAt: 4000 };
const groups = [{ ...room, plans: [planA, planB] }];
const single = { id: '22222222-2222-4222-8222-222222222222', name: 'Single room',
  plans: [{ ...planA, latestNoteText: '真实计划补充', noteMessageIds: ['note-1'] }],
  lastMessage: { preview: 'unrelated-announcement', createdAt: '2026-12-02T11:59:00.000Z' } };
const now = Date.parse('2026-12-02T12:00:00.000Z');
const accountA = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const accountB = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
const state = { accounts: {} };
const a = accountState(state, accountA);
const b = accountState(state, accountB);

let rows = buildTasks({ groups, accountId: accountA, approvedModel: 'model-x', state: a, now });
assert.equal(rows.length, 2);
assert.equal(rows[0].id, taskIdFor(room.id, 'plan-a'));
assert.equal(rows[0].title, 'First synthetic task');
assert.equal(rows[0].userId, accountA);
assert.equal(rows[0].status, 'active');
assert.equal(rows[0].pinnedAt, null);
assert.equal(rows[0].snoozedUntil, null);
assert.equal(rows[0].model, 'model-x');
assert.equal(rows[0].sourceMessageId, 'source-a');
assert.equal(rows[0].sourceAvailable, true);
assert.equal(rows[0].noteCount, 0);

assert.equal(parseTaskId(rows[0].id).planId, 'plan-a');
assert.equal(parseTaskId('web-plan:nope'), null);
const singleRows = buildTasks({ groups: [single], accountId: accountA, approvedModel: 'model-x',
  state: { tasks: {} }, now });
assert.match(singleRows[0].preview, /真实计划补充/);
assert.doesNotMatch(singleRows[0].preview, /unrelated-announcement/);
assert.equal(validatePatch({ status: 'archived' }), null);
assert.equal(validatePatch({ status: 'deleted' }), 'INVALID_PARAMS');
assert.equal(validatePatch({ pinnedAt: -1 }), 'INVALID_PARAMS');
assert.equal(validatePatch({ snoozedUntil: '2020-01-01T00:00:00.000Z' }, now), 'INVALID_PARAMS');
assert.equal(validatePatch({ snoozedUntil: '2028-01-01T00:00:00.000Z' }, now), 'INVALID_PARAMS');
assert.equal(validatePatch({ snoozedUntil: '2026-12-02T15:00:00.000Z' }, now), null);

a.tasks[rows[0].id] = applyPatch({ task: rows[0], meta: {}, patch: { pinnedAt: '2026-12-02T12:30:00.000Z' }, now });
a.tasks[rows[1].id] = applyPatch({ task: rows[1], meta: {},
  patch: { snoozedUntil: '2026-12-02T15:00:00.000Z' }, now });
rows = buildTasks({ groups, accountId: accountA, approvedModel: 'model-x', state: a, now });
assert.equal(rows[0].pinnedAt, '2026-12-02T12:30:00.000Z');
assert.equal(rows[1].snoozedUntil, '2026-12-02T15:00:00.000Z');
assert.ok(rows[1].snoozedAt);

a.tasks[rows[1].id] = applyPatch({ task: rows[1], meta: a.tasks[rows[1].id],
  patch: { status: 'archived' }, now });
rows = buildTasks({ groups, accountId: accountA, approvedModel: 'model-x', state: a, now });
assert.equal(rows[1].status, 'archived');
assert.equal(rows[1].snoozedUntil, null);
assert.ok(rows[1].archivedAt);
const staleSnooze = applyPatch({ task: rows[1], meta: a.tasks[rows[1].id],
  patch: { snoozedUntil: '2026-12-02T15:00:00.000Z' }, now });
assert.equal(staleSnooze.status, 'archived');
assert.equal(staleSnooze.snoozedUntil, null);

// Another account has its own state and its own mutation never leaks into A.
assert.deepEqual(b.tasks, {});
const rowsB = buildTasks({ groups, accountId: accountB, approvedModel: 'model-x', state: b, now });
assert.equal(rowsB.every((row) => row.userId === accountB), true);
assert.equal(rowsB[0].pinnedAt, null);
assert.equal(rowsB[0].status, 'active');

// Archived tasks remain after their plan disappears; active ones do not.
const rowsGone = buildTasks({ groups: [{ ...room, plans: [] }], accountId: accountA, approvedModel: 'model-x', state: a, now });
assert.equal(rowsGone.length, 1);
assert.equal(rowsGone[0].status, 'archived');
assert.deepEqual(buildTasks({ groups: [], accountId: accountA, state: a, now }), []);

// During a running step, the server can append a note without bumping the plan revision.
const running = { ...rows[0], planStatus: 'running', planRevision: 3, latestPlanNote: 'note-1', pinnedAt: null };
const beforeNote = { planRevision: 3, latestPlanNote: 'note-1', status: running.status, snoozedUntil: running.snoozedUntil };
const later = { snoozedUntil: '2026-12-02T15:00:00.000Z' };
assert.equal(staleReplay(running, later, beforeNote), false);
assert.equal(staleReplay({ ...running, latestPlanNote: 'note-2' }, later, beforeNote), true);
assert.equal(staleReplay(running, { status: 'archived' }, beforeNote), true);

const archived = { status: 'archived', pinnedAt: null };
assert.equal(rememberOperation(a, 'op-1', rows[0].id, archived), 'new');
assert.equal(rememberOperation(a, 'op-1', rows[0].id, { pinnedAt: null, status: 'archived' }), 'duplicate');
assert.equal(rememberOperation(a, 'op-1', rows[0].id, { status: 'active' }), 'conflict');
assert.equal(rememberOperation(a, 'op-1', rows[1].id, archived), 'conflict');
assert.equal(rememberOperation(a, 'op-2', rows[1].id, archived), 'new');
const evidence = { schemaVersion: 1, tasks: 2, pin: true, snooze: true, archive: true,
  archivedSurvivesPlanRemoval: true, secondAccountIsolated: true, operationDeduped: true, passed: true };
const out = path.join(os.tmpdir(), 'task-preview-inbox-evidence.json');
fs.writeFileSync(out, JSON.stringify(evidence, null, 2));
console.log('INBOX-EVIDENCE ' + JSON.stringify(evidence));
