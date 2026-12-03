import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { DatabaseSync } from 'node:sqlite';
import { buildExportPackage, validateImportPackage } from './selfhost-web-history.mjs';
import { runImport } from './selfhost-web-import.mjs';

const mediaId = '11111111-1111-4111-8111-111111111111';

function group() {
  return {
    id: '22222222-2222-4222-8222-222222222222',
    name: 'Attachments',
    messages: [{
      id: '33333333-3333-4333-8333-333333333333',
      sequence: 1,
      authorName: 'Owner',
      authorKind: 'user',
      content: 'S10 attachment source NOTE-A',
      createdAt: '2026-12-03T00:00:00.000Z',
      attachments: [{
        id: mediaId, name: 'note.txt', mimeType: 'text/plain', category: 'text', size: 4,
      }],
    }],
    plans: [{
      id: 'plan-1', sourceMessageId: '33333333-3333-4333-8333-333333333333',
      request: 'S10 attachment source NOTE-A', steps: [], noteMessageIds: [],
    }],
  };
}

test('export includes the attachment descriptor and media-only messages', () => {
  const pack = buildExportPackage({
    task: { id: 'web-plan:room:plan-1', planId: 'plan-1', title: 'S10 attachment source NOTE-A' },
    group: group(),
  });
  assert.equal(pack.messages.length, 1);
  assert.equal(pack.messages[0].role, 'source');
  assert.deepEqual(pack.messages[0].attachments, [{
    mediaId, name: 'note.txt', mimeType: 'text/plain', category: 'text', size: 4,
  }]);
});

test('import validation requires attachment bytes and a known category', () => {
  const pack = buildExportPackage({
    task: { id: 'web-plan:room:plan-1', planId: 'plan-1', title: 'S10 attachment source NOTE-A' },
    group: group(),
  });
  const withData = structuredClone(pack);
  withData.messages[0].attachments[0].data = 'bm90ZQ==';
  assert.equal(validateImportPackage(withData), null);
  const missing = structuredClone(withData);
  delete missing.messages[0].attachments[0].data;
  assert.equal(validateImportPackage(missing), 'INVALID_PACKAGE');
  const category = structuredClone(withData);
  category.messages[0].attachments[0].category = 'video';
  assert.equal(validateImportPackage(category), 'INVALID_PACKAGE');
});

test('runImport uploads bytes before the write transaction and keeps media blocks', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 's10-import-'));
  const database = new DatabaseSync(path.join(dir, 'chat.sqlite'));
  database.exec(`CREATE TABLE members(room TEXT, actor TEXT);
    CREATE TABLE control_rooms(room TEXT, project TEXT);
    CREATE TABLE control_bots(project TEXT, bot TEXT);
    CREATE TABLE messages(room TEXT, id TEXT, seq INTEGER, root TEXT, body TEXT);
    CREATE TABLE group_plans(id TEXT, status TEXT, room TEXT, source TEXT);`);
  database.prepare('INSERT INTO members VALUES(?,?)').run('room-1', 'owner');
  database.prepare('INSERT INTO members VALUES(?,?)').run('room-1', 'bot');
  database.close();
  const pack = buildExportPackage({
    task: { id: 'web-plan:room-1:plan-1', planId: 'plan-1', title: 'S10 attachment source NOTE-A' },
    group: group(),
  });
  pack.messages[0].attachments[0].data = Buffer.from('note').toString('base64');
  const uploads = [];
  const result = await runImport({
    databasePath: path.join(dir, 'chat.sqlite'),
    accountId: 'owner',
    actorName: 'Owner',
    package: pack,
    target: { room: 'room-1', botId: 'bot', name: 'Attachments' },
    createPlan: async () => ({ id: 'created-plan' }),
    uploadAttachment: async (attachment, messageIndex, attachmentIndex) => {
      uploads.push([attachment.name, messageIndex, attachmentIndex]);
      return mediaId;
    },
  });
  assert.equal(result.ok, true, JSON.stringify(result));
  assert.deepEqual(uploads, [['note.txt', 0, 0]]);
  const check = new DatabaseSync(path.join(dir, 'chat.sqlite'), { readOnly: true });
  const rows = check.prepare('SELECT body FROM messages ORDER BY seq').all();
  check.close();
  const imported = rows.map((row) => JSON.parse(row.body));
  assert.ok(imported.some((body) => body.content.some((block) => block.type === 'media'
    && block.mediaId === mediaId)));
  fs.rmSync(dir, { recursive: true, force: true });
});
