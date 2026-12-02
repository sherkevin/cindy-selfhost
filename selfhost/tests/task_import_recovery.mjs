import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { ensureImportSchema, runImport } from '../../apps/host/src/selfhost-web-import.mjs';
import { canonicalImportPackage } from '../../apps/host/src/selfhost-web-history.mjs';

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
const importPackage = (value, env = {}, targetRoom = room) => runImport({ databasePath: dbFile, accountId: account.actorId,
  actorName, package: value, target: { room: targetRoom, botId: bot, name: 'test' }, createPlan, env: { ...process.env, ...env } });
const hashFor = (value) => createHash('sha256').update(canonicalImportPackage(value)).digest('hex');
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
let workerSeq = 0;
function startWorker(value, env = {}) {
  const workerConfig = path.join(evidenceDir, 't16-worker-' + stamp + '-' + (workerSeq += 1) + '.json');
  fs.writeFileSync(workerConfig, JSON.stringify({ chatBase, db: dbFile, room, bot,
    account: account.actorId, actorName, package: value, token: account.token, env }));
  const workerScript = path.join(path.dirname(fileURLToPath(import.meta.url)), 'task_import_worker.mjs');
  const child = spawn(process.execPath, [workerScript],
    { env: { ...process.env, WORKER_CONFIG: workerConfig }, stdio: ['ignore', 'pipe', 'pipe'] });
  let stdout = '', stderr = '';
  child.stdout.on('data', (chunk) => { stdout += chunk; });
  child.stderr.on('data', (chunk) => { stderr += chunk; });
  const done = new Promise((resolve) => child.on('exit', (code, signal) => {
    let result = {};
    try { result = JSON.parse(stdout.trim().split('\n').at(-1) || '{}'); }
    catch { result = { error: 'bad worker output', stdout: stdout.slice(0, 300), stderr: stderr.slice(0, 300) }; }
    resolve({ code, signal, result, stdout, stderr });
  }));
  return { child, done };
}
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
const workers = [startWorker(d), startWorker(d)];
const finished = await Promise.all(workers.map((worker) => worker.done));
assert.deepEqual(finished.map((item) => item.code), [0, 0], finished);
assert.equal(finished.every((item) => !item.result.error), true, JSON.stringify(finished));
assert.equal(finished.some((item) => item.result.ok === true), true, JSON.stringify(finished));
assert.equal(finished.every((item) => item.result.ok === true
  || item.result.errorCode === 'IMPORT_IN_PROGRESS'), true, JSON.stringify(finished));
const firstTaskD = finished.find((item) => item.result.ok)?.result.taskId;
const adoptedD = await importPackage(d);
assert.equal(adoptedD.ok, true, JSON.stringify(adoptedD));
assert.equal(adoptedD.taskId, firstTaskD);
const hashD = hashFor(d);
const rowD = journal(hashD);
assert.equal(rowD.state, 'done');
const plansForD = (() => { const x = db(); try {
  return x.prepare('SELECT count(*) AS n FROM group_plans WHERE room=? AND source=?').get(room, rowD.source_id).n;
} finally { x.close(); } })();
assert.equal(plansForD, 1);
evidence.twoProcesses = { results: finished.map((item) => item.result), plans: plansForD };

// A slow first request must keep its lease: the second process sees in-progress and
// must not delete the first process's messages.
const e = makePackage('恢复测试E' + stamp);
const slow = startWorker(e, { CINDY_HOST_IMPORT_PAUSE_MS: '3000', CINDY_HOST_IMPORT_LEASE_MS: '10000' });
await sleep(450);
const hashE = hashFor(e);
const rowE = journal(hashE);
assert.equal(rowE.state, 'messages_committed');
assert.equal(Number(rowE.lease_until) > Date.now(), true);
const slowIds = JSON.parse(rowE.message_ids);
assert.equal(slowIds.every((id) => messageExists(id)), true);
const second = startWorker(e);
const [slowDone, secondDone] = await Promise.all([slow.done, second.done]);
assert.equal(slowDone.result.ok, true, JSON.stringify(slowDone));
assert.equal(secondDone.result.errorCode === 'IMPORT_IN_PROGRESS'
  || (secondDone.result.ok === true && secondDone.result.duplicate === true), true,
  JSON.stringify(secondDone));
assert.equal(slowIds.every((id) => messageExists(id)), true);
const adoptedE = await importPackage(e);
assert.equal(adoptedE.ok, true, JSON.stringify(adoptedE));
assert.equal(adoptedE.taskId, slowDone.result.taskId);
const rowEDone = journal(hashE);
assert.equal(rowEDone.state, 'done');
const plansForE = (() => { const x = db(); try {
  return x.prepare('SELECT count(*) AS n FROM group_plans WHERE room=? AND source=?').get(room, rowEDone.source_id).n;
} finally { x.close(); } })();
assert.equal(plansForE, 1);
evidence.slowRequestRace = { second: secondDone.result, plans: plansForE, messagesKept: true };

// A crashed slow request: the lease expires; recovery removes its messages and a new
// import succeeds once.
const f = makePackage('恢复测试F' + stamp);
const crash = startWorker(f, { CINDY_HOST_IMPORT_PAUSE_MS: '5000', CINDY_HOST_IMPORT_LEASE_MS: '300' });
await sleep(700);
const hashF = hashFor(f);
const rowF = journal(hashF);
assert.equal(rowF.state, 'messages_committed');
const crashedIds = JSON.parse(rowF.message_ids);
crash.child.kill('SIGKILL');
await crash.done;
await sleep(450);
const recoveredF = await importPackage(f, { CINDY_HOST_IMPORT_STALE_MS: '0' });
assert.equal(recoveredF.ok, true, JSON.stringify(recoveredF));
assert.equal(crashedIds.every((id) => !messageExists(id)), true);
const rowFDone = journal(hashF);
assert.equal(rowFDone.state, 'done');
const plansForF = (() => { const x = db(); try {
  return x.prepare('SELECT count(*) AS n FROM group_plans WHERE room=? AND source=?').get(room, rowFDone.source_id).n;
} finally { x.close(); } })();
assert.equal(plansForF, 1);
evidence.crashLeaseRecovery = { orphansRemoved: true, plans: plansForF };

// Same content, a different requested target after completion must return the plan's
// room, never the new requested room's task id.
const g = makePackage('恢复测试G' + stamp);
const gDone = await importPackage(g);
const otherRoom = process.env.ROOM_B;
const cross = await importPackage(g, {}, otherRoom);
assert.equal(cross.ok, true, JSON.stringify(cross));
assert.equal(cross.duplicate, true);
assert.equal(cross.taskId, gDone.taskId);
assert.equal(cross.taskId.startsWith('web-plan:' + otherRoom + ':'), false);
evidence.crossTarget = { requested: otherRoom, returned: cross.taskId };

// The journal key is account-scoped: same content/op id in two accounts must not
// collide, while one account cannot duplicate the same content.
const schemaDbFile = path.join(evidenceDir, 't16-schema-' + stamp + '.sqlite');
{ const x = new DatabaseSync(schemaDbFile); try {
  ensureImportSchema(x);
  const insert = x.prepare(`INSERT INTO web_task_imports
    (op_id,account,target_room,content_hash,state,created,updated,lease_until,owner)
    VALUES(?,?,?,?,'done',?,?,0,NULL)`);
  insert.run('imp-same', 'account-1', 'room-1', 'content-1', new Date().toISOString(), new Date().toISOString());
  insert.run('imp-same', 'account-2', 'room-1', 'content-1', new Date().toISOString(), new Date().toISOString());
  assert.throws(() => insert.run('imp-other', 'account-1', 'room-1', 'content-1',
    new Date().toISOString(), new Date().toISOString()), /UNIQUE/);
  assert.equal(x.prepare('SELECT count(*) AS n FROM web_task_imports').get().n, 2);
} finally { x.close(); } }
evidence.accountScopedKey = { sharedOpAcrossAccounts: true, uniqueContentPerAccount: true };

// Revoked target: removing the bot from a fresh group must fail before any write.
const revokedRoom = await (await fetch(chatBase + '/v1/conversations', { method: 'POST',
  headers: { 'content-type': 'application/json', authorization: 'Bearer ' + account.token },
  body: JSON.stringify({ kind: 'group', operationId: 't16-revoke-' + stamp,
    name: 'Revoked import target', participants: [bot] }) })).json();
await fetch(chatBase + '/v1/conversations/' + revokedRoom.id + '/members', { method: 'POST',
  headers: { 'content-type': 'application/json', authorization: 'Bearer ' + account.token },
  body: JSON.stringify({ operationId: 't16-revoke-rm-' + stamp, actorId: bot, action: 'remove' }) });
const h = makePackage('恢复测试H' + stamp);
const revoked = await importPackage(h, {}, revokedRoom.id);
assert.equal(revoked.errorCode, 'TARGET_REVOKED', JSON.stringify(revoked));
{ const x = db(); try {
  assert.equal(x.prepare('SELECT count(*) AS n FROM messages WHERE room=?').get(revokedRoom.id).n, 0);
  assert.equal(x.prepare('SELECT count(*) AS n FROM group_plans WHERE room=?').get(revokedRoom.id).n, 0);
} finally { x.close(); } }
evidence.revokedTarget = { errorCode: revoked.errorCode, messages: 0, plans: 0 };

const out = { ...evidence, passed: true };
fs.writeFileSync(path.join(evidenceDir, 't16-import-recovery.json'), JSON.stringify(out, null, 2));
console.log('RECOVERY-EVIDENCE ' + JSON.stringify(out));
