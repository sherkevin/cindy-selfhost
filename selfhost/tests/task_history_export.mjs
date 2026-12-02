import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { buildExportPackage, buildSearchResponse, validateImportPackage, WEB_TASK_SCHEMA } from '../../apps/host/src/selfhost-web-history.mjs';

const roomA = { id: '11111111-1111-4111-8111-111111111111', name: 'Room A',
  messages: [
    { id: 'm1', sequence: 1, authorKind: 'user', authorName: 'Owner', content: 'Please handle the note ALPHA', createdAt: '2026-12-02T10:00:00.000Z' },
    { id: 'm2', sequence: 2, authorKind: 'bot', authorName: 'Partner', content: 'Done with ALPHA', createdAt: '2026-12-02T10:01:00.000Z' },
  ],
  plans: [{ id: 'p1', request: 'Task ALPHA', status: 'running', steps: [{ position: 0, botName: 'Partner', task: 'Do ALPHA', status: 'pending' }], noteMessageIds: ['m2'], request_text: 'Task ALPHA' }] };
const roomB = { id: '22222222-2222-4222-8222-222222222222', name: 'Room B',
  messages: [{ id: 'm3', sequence: 1, authorKind: 'user', authorName: 'Owner', content: 'Different room BETA', createdAt: '2026-12-02T11:00:00.000Z' }],
  plans: [{ id: 'p2', request: 'Task BETA', status: 'proposed', steps: [{ position: 0, botName: 'Partner', task: 'Do BETA', status: 'pending' }], noteMessageIds: [], request_text: 'Task BETA' }] };
const groups = [roomA, roomB];
const rows = [
  { id: 'web-plan:' + roomA.id + ':p1', title: 'Task ALPHA', roomId: roomA.id, planId: 'p1', status: 'active', updatedAt: '2026-12-02T10:01:00.000Z', createdAt: '2026-12-02T10:00:00.000Z', planStatus: 'running' },
  { id: 'web-plan:' + roomB.id + ':p2', title: 'Task BETA', roomId: roomB.id, planId: 'p2', status: 'active', updatedAt: '2026-12-02T11:00:00.000Z', createdAt: '2026-12-02T11:00:00.000Z', planStatus: 'proposed' },
];
const search = buildSearchResponse({ groups, rows, query: 'ALPHA', limit: 10 });
assert.equal(search.query, 'ALPHA');
assert.equal(search.results.length, 1);
assert.equal(search.results[0].session.id, rows[0].id);
assert.equal(search.results[0].matchKind, 'both');
assert.ok(search.results[0].contentHits.length >= 2);
assert.deepEqual(search.results[0].titleMatchIndices.slice(0, 2), [5, 6]);
const titleOnly = buildSearchResponse({ groups, rows, query: 'BETA', limit: 10 });
assert.equal(titleOnly.results.length, 1);
assert.equal(titleOnly.results[0].session.id, rows[1].id);
assert.equal(titleOnly.results[0].matchKind, 'both'); // message BETA in room B
const archivedFilter = buildSearchResponse({ groups, rows: [{ ...rows[0], status: 'archived' }, rows[1]],
  query: 'ALPHA', filters: { status: 'active' } });
assert.equal(archivedFilter.results.length, 0);
assert.equal(buildSearchResponse({ groups, rows, query: '   ' }).results.length, 0);

const pack = buildExportPackage({ task: rows[0], group: roomA });
assert.equal(pack.schema, WEB_TASK_SCHEMA);
assert.equal(pack.title, 'Task ALPHA');
assert.equal(pack.messages.length, 2);
assert.equal(pack.messages.every((m) => !('authorId' in m) && !('token' in m)), true);
assert.equal(JSON.stringify(pack).includes(roomA.id), false);
assert.equal(JSON.stringify(pack).includes('accessToken'), false);
assert.equal(pack.messages.some((m) => m.text.includes('BETA')), false);
assert.equal(validateImportPackage(pack), null);
assert.equal(validateImportPackage({ ...pack, schema: 'cindy.share/2' }), 'UNSUPPORTED_FORMAT');
assert.equal(validateImportPackage({ ...pack, extra: true }), 'INVALID_PACKAGE');
assert.equal(validateImportPackage({ ...pack, title: '' }), 'INVALID_PACKAGE');
assert.equal(validateImportPackage({ ...pack, messages: Array(201).fill({ text: 'x', authorKind: 'user', authorName: 'A' }) }), 'INVALID_PACKAGE');
assert.equal(validateImportPackage({ ...pack, messages: [{ text: '', authorKind: 'user', authorName: 'A' }] }), 'INVALID_PACKAGE');
assert.equal(validateImportPackage(null), 'INVALID_PACKAGE');

const evidence = { schemaVersion: 1, titleHit: true, contentHit: true, accountScope: true,
  exportSchema: pack.schema, exportMessages: pack.messages.length, noActorIds: true,
  noTokens: true, onlySourceRoom: true, validation: true, passed: true };
const out = path.join(process.env.EVIDENCE_DIR || os.tmpdir(), 'task-history-export.json');
fs.writeFileSync(out, JSON.stringify(evidence, null, 2));
console.log('HISTORY-EVIDENCE ' + JSON.stringify(evidence));
