import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { DatabaseSync } from 'node:sqlite';
import { buildExportPackage, buildSearchResponse, validateImportPackage } from './selfhost-web-history.mjs';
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

function importFixture() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 's10-import-'));
  const file = path.join(dir, 'chat.sqlite');
  const database = new DatabaseSync(file);
  database.exec(`CREATE TABLE members(room TEXT, actor TEXT);
    CREATE TABLE control_rooms(room TEXT, project TEXT);
    CREATE TABLE control_bots(project TEXT, bot TEXT);
    CREATE TABLE messages(room TEXT, id TEXT, seq INTEGER, root TEXT, body TEXT);
    CREATE TABLE group_plans(id TEXT, status TEXT, room TEXT, source TEXT);
    CREATE TABLE chat_media(id TEXT PRIMARY KEY, room TEXT, actor TEXT, linked INTEGER, op TEXT);`);
  database.prepare('INSERT INTO members VALUES(?,?)').run('room-1', 'owner');
  database.prepare('INSERT INTO members VALUES(?,?)').run('room-1', 'bot');
  database.prepare('INSERT INTO chat_media VALUES(?,?,?,0,?)')
    .run(mediaId, 'room-1', 'owner', 'import-media:' + mediaId);
  database.close();
  const pack = buildExportPackage({
    task: { id: 'web-plan:room-1:plan-1', planId: 'plan-1', title: 'S10 attachment source NOTE-A' },
    group: group(),
  });
  pack.messages[0].attachments[0].data = Buffer.from('note').toString('base64');
  return { dir, file, pack };
}

function linkedCount(file) {
  const database = new DatabaseSync(file, { readOnly: true });
  try { return database.prepare('SELECT linked FROM chat_media WHERE id=?').get(mediaId)?.linked; }
  finally { database.close(); }
}

test('runImport uploads before the transaction and links after the plan', async () => {
  const { dir, file, pack } = importFixture();
  const uploads = [];
  const links = [];
  const result = await runImport({
    databasePath: file, accountId: 'owner', actorName: 'Owner', package: pack,
    target: { room: 'room-1', botId: 'bot', name: 'Attachments' },
    createPlan: async () => ({ id: 'created-plan' }),
    uploadAttachment: async (attachment, messageIndex, attachmentIndex) => {
      uploads.push([attachment.name, messageIndex, attachmentIndex]);
      return mediaId;
    },
    linkAttachment: async (id) => { links.push(id); await setLinked(file, id); },
  });
  assert.equal(result.ok, true, JSON.stringify(result));
  assert.deepEqual(uploads, [['note.txt', 0, 0]]);
  assert.deepEqual(links, [mediaId]);
  assert.equal(linkedCount(file), 1);
  const check = new DatabaseSync(file, { readOnly: true });
  const rows = check.prepare('SELECT body FROM messages ORDER BY seq').all();
  check.close();
  const imported = rows.map((row) => JSON.parse(row.body));
  assert.ok(imported.some((body) => body.content.some((block) => block.type === 'media'
    && block.mediaId === mediaId)));
  fs.rmSync(dir, { recursive: true, force: true });
});

async function setLinked(file, id) {
  const database = new DatabaseSync(file);
  database.prepare('UPDATE chat_media SET linked=1 WHERE id=?').run(id);
  database.close();
}

test('a link failure leaves no linked media and a duplicate retry repairs it', async () => {
  const { dir, file, pack } = importFixture();
  const createPlanSecond = async () => {
    const database = new DatabaseSync(file);
    const row = database.prepare('SELECT id FROM messages ORDER BY seq LIMIT 1').get();
    database.prepare("INSERT INTO group_plans VALUES('plan-1','proposed','room-1',?)").run(row.id);
    database.close();
    return { id: 'plan-1' };
  };
  const first = await runImport({
    databasePath: file, accountId: 'owner', actorName: 'Owner', package: pack,
    target: { room: 'room-1', botId: 'bot', name: 'Attachments' },
    createPlan: createPlanSecond,
    uploadAttachment: async () => mediaId,
    linkAttachment: async () => { throw new Error('injected link failure'); },
  });
  assert.equal(first.ok, false);
  assert.equal(first.errorCode, 'IMPORT_LINK_FAILED');
  assert.equal(linkedCount(file), 0);
  const retry = await runImport({
    databasePath: file, accountId: 'owner', actorName: 'Owner', package: pack,
    target: { room: 'room-1', botId: 'bot', name: 'Attachments' },
    createPlan: async () => ({ id: 'plan-1' }),
    uploadAttachment: async () => mediaId,
    linkAttachment: async (id) => { await setLinked(file, id); },
  });
  assert.equal(retry.ok, true, JSON.stringify(retry));
  assert.equal(retry.duplicate, true);
  assert.equal(linkedCount(file), 1);
  fs.rmSync(dir, { recursive: true, force: true });
});

test('plan failure compensates messages and leaves media unlinked', async () => {
  const { dir, file, pack } = importFixture();
  const result = await runImport({
    databasePath: file, accountId: 'owner', actorName: 'Owner', package: pack,
    target: { room: 'room-1', botId: 'bot', name: 'Attachments' },
    createPlan: async () => { throw new Error('injected plan failure'); },
    uploadAttachment: async () => mediaId,
    linkAttachment: async () => { throw new Error('must not link'); },
    env: { ...process.env, CINDY_HOST_IMPORT_FAIL_PLAN: '1' },
  });
  assert.equal(result.ok, false);
  assert.equal(linkedCount(file), 0);
  const check = new DatabaseSync(file, { readOnly: true });
  assert.equal(check.prepare('SELECT count(*) AS n FROM messages').get().n, 0);
  check.close();
  fs.rmSync(dir, { recursive: true, force: true });
});

test('revocation before the plan commits leaves media unlinked', async () => {
  const { dir, file, pack } = importFixture();
  const result = await runImport({
    databasePath: file, accountId: 'owner', actorName: 'Owner', package: pack,
    target: { room: 'room-1', botId: 'bot', name: 'Attachments' },
    createPlan: async () => ({ id: 'created-plan' }),
    uploadAttachment: async () => {
      const database = new DatabaseSync(file);
      database.prepare('DELETE FROM members WHERE room=? AND actor=?').run('room-1', 'bot');
      database.close();
      return mediaId;
    },
    linkAttachment: async () => { throw new Error('must not link'); },
  });
  assert.equal(result.ok, false);
  assert.equal(result.errorCode, 'TARGET_REVOKED');
  assert.equal(linkedCount(file), 0);
  fs.rmSync(dir, { recursive: true, force: true });
});

test('revocation after the last link cannot return the old task id', async () => {
  const { dir, file, pack } = importFixture();
  const result = await runImport({
    databasePath: file, accountId: 'owner', actorName: 'Owner', package: pack,
    target: { room: 'room-1', botId: 'bot', name: 'Attachments' },
    createPlan: async () => ({ id: 'created-plan' }),
    uploadAttachment: async () => mediaId,
    linkAttachment: async (id) => { await setLinked(file, id); },
    afterLink: async () => {
      const database = new DatabaseSync(file);
      database.prepare('DELETE FROM members WHERE room=? AND actor=?').run('room-1', 'bot');
      database.close();
    },
  });
  assert.equal(result.ok, false);
  assert.equal(result.errorCode, 'TARGET_REVOKED');
  assert.equal(result.taskId, undefined);
  const check = new DatabaseSync(file, { readOnly: true });
  const bodies = check.prepare('SELECT body FROM messages WHERE room=?').all('room-1').map((row) => row.body);
  const linked = check.prepare('SELECT id FROM chat_media WHERE linked=1').all();
  check.close();
  assert.equal(linked.length, 1);
  assert.ok(bodies.some((body) => body.includes(mediaId)));
  fs.rmSync(dir, { recursive: true, force: true });
});

test('existing-plan duplicate also rechecks after its link and returns no task id', async () => {
  const { dir, file, pack } = importFixture();
  const createPlan = async () => {
    const database = new DatabaseSync(file);
    const source = database.prepare('SELECT id FROM messages ORDER BY seq LIMIT 1').get();
    database.prepare("INSERT INTO group_plans VALUES('plan-existing','proposed','room-1',?)").run(source.id);
    database.close();
    return { id: 'plan-existing' };
  };
  const first = await runImport({
    databasePath: file, accountId: 'owner', actorName: 'Owner', package: pack,
    target: { room: 'room-1', botId: 'bot', name: 'Attachments' },
    createPlan,
    uploadAttachment: async () => mediaId,
    linkAttachment: async (id) => { await setLinked(file, id); },
  });
  assert.equal(first.ok, true, JSON.stringify(first));
  const second = await runImport({
    databasePath: file, accountId: 'owner', actorName: 'Owner', package: pack,
    target: { room: 'room-1', botId: 'bot', name: 'Attachments' },
    createPlan,
    uploadAttachment: async () => mediaId,
    linkAttachment: async (id) => { await setLinked(file, id); },
    afterLink: async () => {
      const database = new DatabaseSync(file);
      database.prepare('DELETE FROM members WHERE room=? AND actor=?').run('room-1', 'bot');
      database.close();
    },
  });
  assert.equal(second.ok, false);
  assert.equal(second.errorCode, 'TARGET_REVOKED');
  assert.equal(second.taskId, undefined);
  assert.equal(linkedCount(file), 1);
  fs.rmSync(dir, { recursive: true, force: true });
});

test('late-plan adoption rechecks after its link and returns no task id', async () => {
  const { dir, file, pack } = importFixture();
  const result = await runImport({
    databasePath: file, accountId: 'owner', actorName: 'Owner', package: pack,
    target: { room: 'room-1', botId: 'bot', name: 'Attachments' },
    createPlan: async () => { throw new Error('injected plan failure'); },
    beforeCompensation: async () => {
      const database = new DatabaseSync(file);
      const source = database.prepare("SELECT id FROM messages WHERE room=? ORDER BY seq LIMIT 1")
        .get('room-1');
      database.prepare("INSERT OR IGNORE INTO group_plans VALUES('late-plan','proposed','room-1',?)")
        .run(source.id);
      database.close();
    },
    uploadAttachment: async () => mediaId,
    linkAttachment: async (id) => { await setLinked(file, id); },
    afterLink: async () => {
      const database = new DatabaseSync(file);
      database.prepare('DELETE FROM members WHERE room=? AND actor=?').run('room-1', 'bot');
      database.close();
    },
  });
  assert.equal(result.ok, false);
  assert.equal(result.errorCode, 'TARGET_REVOKED');
  assert.equal(result.taskId, undefined);
  assert.equal(linkedCount(file), 1);
  fs.rmSync(dir, { recursive: true, force: true });
});

test('search scopes by session ids and directories and keeps project identity', () => {
  const groups = ['Alpha', 'Beta'].map((id) => ({
    id, plans: [{ id: 'p-' + id, sourceMessageId: 'src-' + id }],
    messages: [{ id: 'src-' + id, content: 'D07 common ' + id }],
  }));
  const rows = groups.map(({ id }) => ({
    roomId: id, id: 'web-plan:' + id + ':p-' + id, planId: 'p-' + id,
    title: 'D07 ' + id + ' task', workingDir: '/test/' + id, projectDir: '/test/' + id,
    workspaceKind: 'project', projectName: id, status: 'active',
  }));
  const search = (filters) => buildSearchResponse({ groups, rows, query: 'D07', filters })
    .results.map((result) => result.session);
  assert.deepEqual(search({}).map((row) => row.id),
    ['web-plan:Alpha:p-Alpha', 'web-plan:Beta:p-Beta']);
  assert.deepEqual(search({ sessionIds: [rows[0].id] }).map((row) => row.id),
    ['web-plan:Alpha:p-Alpha']);
  assert.deepEqual(search({ workingDirs: [rows[1].workingDir] }).map((row) => row.id),
    ['web-plan:Beta:p-Beta']);
  assert.deepEqual(search({ sessionIds: [] }), []);
  assert.deepEqual(search({ sessionIds: [rows[0].id], workingDirs: [rows[1].workingDir] }), []);
  assert.equal(search({ workingDirs: [rows[0].workingDir] })[0].projectDir, '/test/Alpha');
  assert.equal(search({})[0].workspaceKind, 'project');
});
