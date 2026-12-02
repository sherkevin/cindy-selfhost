import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { runImport } from '../../apps/host/src/selfhost-web-import.mjs';

const chatBase = process.env.CHAT_BASE || 'http://127.0.0.1:34695';
const profile = process.env.PROFILE_DIR;
const dbFile = process.env.DB_FILE;
const room = process.env.ROOM_ID;
const bot = process.env.BOT_ID;
const config = JSON.parse(fs.readFileSync(path.join(profile, 'config.json'), 'utf8'));
const account = JSON.parse(fs.readFileSync(path.join(profile, 'account.json'), 'utf8'));
const actorName = 'Inbox3 owner';
const evidenceDir = process.env.EVIDENCE_DIR || os.tmpdir();
const createPlan = async (body) => {
  const res = await fetch(chatBase + '/v1/conversations/' + room + '/plans', {
    method: 'POST', headers: { 'content-type': 'application/json', authorization: 'Bearer ' + account.token },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw Object.assign(new Error(await res.text()), { status: res.status });
  return res.json();
};
const importPackage = (value, env = {}) => runImport({ databasePath: dbFile, accountId: account.actorId,
  actorName, package: value, target: { room, botId: bot, name: 'test' }, createPlan, env: { ...process.env, ...env } });
const makePackage = (title, extra = {}) => ({
  schema: 'cindy.web-task/1', version: 1, exportedAt: new Date().toISOString(),
  title, request: title + ' request', status: 'proposed', roomName: 'Project room', notes: 1,
  messageScope: 'attributed-plan-messages',
  steps: [{ position: 0, botName: 'Partner', task: title + ' step', status: 'pending' }],
  messages: [{ seq: 1, authorName: 'Original author', authorKind: 'user', text: title + ' source', createdAt: null, role: 'source' }],
  ...extra,
});
const db = () => new DatabaseSync(dbFile);
const journal = (hash) => { const d = db(); try { return d.prepare('SELECT * FROM web_task_imports WHERE content_hash=?').get(hash); } finally { d.close(); } };
const planCount = () => { const d = db(); try { return d.prepare('SELECT count(*) AS n FROM group_plans WHERE room=?').get(room).n; } finally { d.close(); } };
const messageCount = () => { const d = db(); try { return d.prepare('SELECT count(*) AS n FROM messages WHERE room=?').get(room).n; } finally { d.close(); } };
const messageExists = (id) => { const d = db(); try { return Boolean(d.prepare('SELECT 1 FROM messages WHERE room=? AND id=?').get(room, id)); } finally { d.close(); } };
const evidence = { schemaVersion: 1 };

const stamp = Date.now();
const a = makePackage('恢复测试A' + stamp);
const beforeA = planCount();
const okA = await importPackage(a);
assert.equal(okA.ok, true, JSON.stringify(okA));
const hashA = okA.operationId.slice(4);
assert.equal(planCount(), beforeA + 1);
assert.equal(journal(hashA).state, 'done');
evidence.normal = { taskId: okA.taskId, journal: 'done' };

const aEquivalent = JSON.parse(JSON.stringify({ messages: a.messages, steps: a.steps,
  title: '  ' + a.title + '  ', request: a.request + '  ', schema: a.schema, version: a.version,
  exportedAt: a.exportedAt, status: a.status, roomName: a.roomName, notes: a.notes,
  messageScope: a.messageScope }));
aEquivalent.messages[0].text = '  ' + aEquivalent.messages[0].text + '  ';
const beforeDup = planCount();
const dup = await importPackage(aEquivalent);
assert.equal(dup.ok, true, JSON.stringify(dup));
assert.equal(dup.duplicate, true);
assert.equal(dup.taskId, okA.taskId);
assert.equal(planCount(), beforeDup);
evidence.canonicalDuplicate = { sameTask: true, plans: beforeDup };

const b = makePackage('恢复测试B' + stamp);
const lost = await importPackage(b, { CINDY_HOST_IMPORT_LOSE_RESPONSE: '1' });
assert.equal(lost.errorCode, 'IMPORT_RESPONSE_LOST', JSON.stringify(lost));
const hashB = lost.operationId.slice(4);
assert.equal(journal(hashB).state, 'messages_committed');
const plansAfterLost = planCount();
const adopted = await importPackage(b);
assert.equal(adopted.ok, true, JSON.stringify(adopted));
assert.equal(adopted.taskId, lost.taskId);
assert.equal(planCount(), plansAfterLost);
assert.equal(journal(hashB).state, 'done');
evidence.lostResponse = { sameTask: true, plans: plansAfterLost };

const c = makePackage('恢复测试C' + stamp);
const failed = await importPackage(c, { CINDY_HOST_IMPORT_FAIL_PLAN: '1', CINDY_HOST_IMPORT_FAIL_CLEANUP: '1' });
assert.equal(failed.errorCode, 'IMPORT_CLEANUP_FAILED', JSON.stringify(failed));
const hashC = failed.operationId.slice(4);
const rowC = journal(hashC);
assert.equal(rowC.state, 'cleanup_needed');
const orphanIds = JSON.parse(rowC.message_ids);
assert.equal(orphanIds.length > 0, true);
assert.equal(orphanIds.every((id) => messageExists(id)), true);
const beforeRecovery = planCount();
const recovered = await importPackage(c, { CINDY_HOST_IMPORT_STALE_MS: '0' });
assert.equal(recovered.ok, true, JSON.stringify(recovered));
assert.equal(recovered.taskId.startsWith('web-plan:' + room + ':'), true);
assert.equal(orphanIds.every((id) => !messageExists(id)), true);
assert.equal(journal(hashC).state, 'done');
assert.equal(planCount(), beforeRecovery + 1);
evidence.cleanupFailureRecovery = { orphansRemoved: true, newTask: true };

const d = makePackage('恢复测试D' + stamp);
const workerConfig = path.join(evidenceDir, 't16-worker-' + stamp + '.json');
fs.writeFileSync(workerConfig, JSON.stringify({ chatBase, db: dbFile, room, bot,
  account: account.actorId, actorName, package: d, token: account.token, env: {} }));
const workerScript = path.join(path.dirname(fileURLToPath(import.meta.url)), 'task_import_worker.mjs');
const workers = [0, 1].map(() => spawnSync(process.execPath, [workerScript],
  { env: { ...process.env, WORKER_CONFIG: workerConfig }, encoding: 'utf8', timeout: 60000 }));
assert.deepEqual(workers.map((w) => w.status), [0, 0], workers.map((w) => [w.status, w.signal, w.error?.message, w.stderr?.slice(0, 300)]));
const results = workers.map((worker) => {
  try { return JSON.parse(worker.stdout.trim().split('\n').at(-1) || '{}'); }
  catch { return { error: 'bad worker output', stdout: worker.stdout?.slice(0, 300), stderr: worker.stderr?.slice(0, 300) }; }
});
assert.equal(results.every((r) => !r.error), true, JSON.stringify(results));
assert.equal(results.some((r) => r.ok === true || r.errorCode === 'IMPORT_IN_PROGRESS' || r.errorCode === 'IMPORT_CLEANUP_FAILED'), true, JSON.stringify(results));
const hashD = (await importPackage(d, { CINDY_HOST_IMPORT_STALE_MS: '0' })).operationId?.slice(4)
  || results.find((r) => r.operationId)?.operationId.slice(4);
const doneD = journal(hashD);
const plansForD = (() => { const x = db(); try {
  return x.prepare('SELECT count(*) AS n FROM group_plans WHERE room=? AND source=?').get(room, doneD?.source_id).n;
} finally { x.close(); } })();
assert.equal(plansForD, 1);
evidence.twoProcesses = { results, plans: plansForD };

const out = { ...evidence, passed: true };
fs.writeFileSync(path.join(evidenceDir, 't16-import-recovery.json'), JSON.stringify(out, null, 2));
console.log('RECOVERY-EVIDENCE ' + JSON.stringify(out));
