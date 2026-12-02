import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { attributedMessages, buildExportPackage, buildSearchResponse, validateImportPackage, WEB_TASK_SCHEMA } from '../../apps/host/src/selfhost-web-history.mjs';

// One room with two tasks: ALPHA's source/note and BETA's source. An unrelated
// message mentioning BETA must not be attributed to ALPHA or returned as a task hit.
const room = { id: '11111111-1111-4111-8111-111111111111', name: 'Shared room',
  messages: [
    { id: 'm1', sequence: 1, authorKind: 'user', authorName: 'Owner', content: 'Task ALPHA source', createdAt: '2026-12-02T10:00:00.000Z' },
    { id: 'm2', sequence: 2, authorKind: 'user', authorName: 'Owner', content: 'ALPHA real note', createdAt: '2026-12-02T10:01:00.000Z' },
    { id: 'm3', sequence: 3, authorKind: 'user', authorName: 'Owner', content: 'Task BETA source', createdAt: '2026-12-02T10:02:00.000Z' },
    { id: 'm4', sequence: 4, authorKind: 'user', authorName: 'Owner', content: 'unrelated BETA chatter', createdAt: '2026-12-02T10:03:00.000Z' },
  ],
  plans: [
    { id: 'p1', request: 'Task ALPHA', status: 'running', sourceMessageId: 'm1', noteMessageIds: ['m2'],
      steps: [{ position: 0, botName: 'Partner', task: 'Do ALPHA', status: 'pending', resultMessageId: null }], request_text: 'Task ALPHA' },
    { id: 'p2', request: 'Task BETA', status: 'proposed', sourceMessageId: 'm3', noteMessageIds: [],
      steps: [{ position: 0, botName: 'Partner', task: 'Do BETA', status: 'pending', resultMessageId: null }], request_text: 'Task BETA' },
  ] };
const other = { id: '22222222-2222-4222-8222-222222222222', name: 'Other room',
  messages: [{ id: 'm5', sequence: 1, authorKind: 'user', authorName: 'Owner', content: 'Other BETA source', createdAt: '2026-12-02T11:00:00.000Z' }],
  plans: [{ id: 'p3', request: 'Other task', status: 'proposed', sourceMessageId: 'm5', noteMessageIds: [],
    steps: [{ position: 0, botName: 'Partner', task: 'Do other', status: 'pending' }], request_text: 'Other task' }] };
const groups = [room, other];
const rows = [
  { id: 'web-plan:' + room.id + ':p1', title: 'Task ALPHA', roomId: room.id, planId: 'p1', status: 'active', updatedAt: '2026-12-02T10:01:00.000Z', createdAt: '2026-12-02T10:00:00.000Z' },
  { id: 'web-plan:' + room.id + ':p2', title: 'Task BETA', roomId: room.id, planId: 'p2', status: 'active', updatedAt: '2026-12-02T10:02:00.000Z', createdAt: '2026-12-02T10:02:00.000Z' },
  { id: 'web-plan:' + other.id + ':p3', title: 'Other task', roomId: other.id, planId: 'p3', status: 'active', updatedAt: '2026-12-02T11:00:00.000Z', createdAt: '2026-12-02T11:00:00.000Z' },
];

assert.deepEqual(attributedMessages(room, room.plans[0]).map((m) => m.id), ['m1', 'm2']);
assert.deepEqual(attributedMessages(room, room.plans[1]).map((m) => m.id), ['m3']);

const alpha = buildSearchResponse({ groups, rows, query: 'ALPHA', limit: 10 });
assert.deepEqual(alpha.results.map((r) => r.session.id), [rows[0].id]);
assert.equal(alpha.results[0].matchKind, 'both');
assert.equal(alpha.results[0].session._count.messages, 2);
const beta = buildSearchResponse({ groups, rows, query: 'BETA', limit: 10 });
assert.deepEqual(beta.results.map((r) => r.session.id).sort(), [rows[1].id, rows[2].id].sort());
assert.equal(beta.results.some((r) => r.session.id === rows[0].id), false);
const chatter = buildSearchResponse({ groups, rows, query: 'chatter', limit: 10 });
assert.equal(chatter.results.length, 0);
const archived = buildSearchResponse({ groups, rows: [{ ...rows[0], status: 'archived' }, rows[1]], query: 'ALPHA', filters: { status: 'active' } });
assert.equal(archived.results.length, 0);
assert.equal(buildSearchResponse({ groups, rows, query: '   ' }).results.length, 0);

const pack = buildExportPackage({ task: rows[0], group: room });
assert.equal(pack.schema, WEB_TASK_SCHEMA);
assert.equal(pack.messageScope, 'attributed-plan-messages');
assert.deepEqual(pack.messages.map((m) => [m.seq, m.role, m.text]), [
  [1, 'source', 'Task ALPHA source'], [2, 'note', 'ALPHA real note']]);
assert.equal(pack.messages.some((m) => m.text.includes('BETA')), false);
assert.equal(JSON.stringify(pack).includes(room.id), false);
assert.equal(JSON.stringify(pack).includes('accessToken'), false);
assert.equal(pack.messages.every((m) => !('authorId' in m) && !('token' in m)), true);
assert.equal(validateImportPackage(pack), null);
assert.equal(validateImportPackage({ ...pack, schema: 'cindy.share/2' }), 'UNSUPPORTED_FORMAT');
assert.equal(validateImportPackage({ ...pack, extra: true }), 'INVALID_PACKAGE');
assert.equal(validateImportPackage({ ...pack, messages: [{ text: 'x', authorKind: 'user', authorName: 'A', role: 'evil' }] }), 'INVALID_PACKAGE');

// A message carrying a plan card for the exact plan id is attributable; another plan's card is not.
const cardRoom = { ...room, messages: [...room.messages,
  { id: 'm6', sequence: 5, authorKind: 'bot', authorName: 'Partner', content: 'ALPHA card', planId: 'p1' },
  { id: 'm7', sequence: 6, authorKind: 'bot', authorName: 'Partner', content: 'BETA card', planId: 'p2' }] };
assert.deepEqual(attributedMessages(cardRoom, cardRoom.plans[0]).map((m) => m.id), ['m1', 'm2', 'm6']);
assert.equal(attributedMessages(cardRoom, cardRoom.plans[0]).some((m) => m.id === 'm7'), false);

const evidence = { schemaVersion: 1, sameRoomAlphaOnly: true, sameRoomBetaOnly: true,
  unprovableChatterOmitted: true, crossGroupSeparate: true, exportOnlyOwned: true,
  exportRoles: pack.messages.map((m) => m.role), noActorIds: true, noTokens: true, validation: true, passed: true };
const out = path.join(process.env.EVIDENCE_DIR || os.tmpdir(), 'task-history-export.json');
fs.writeFileSync(out, JSON.stringify(evidence, null, 2));
console.log('HISTORY-EVIDENCE ' + JSON.stringify(evidence));
