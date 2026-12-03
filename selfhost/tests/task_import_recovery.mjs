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
const createPlan = async (body, planRoom = room) => {
  const res = await fetch(chatBase + '/v1/conversations/' + planRoom + '/plans', {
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
const journal = (hash, targetRoom = room) => { const d = db(); try { return d.prepare('SELECT * FROM web_task_imports WHERE target_room=? AND content_hash=? ORDER BY updated DESC').get(targetRoom, hash); } finally { d.close(); } };
const planCount = () => { const d = db(); try { return d.prepare('SELECT count(*) AS n FROM group_plans WHERE room=?').get(room).n; } finally { d.close(); } };
const messageCount = () => { const d = db(); try { return d.prepare('SELECT count(*) AS n FROM messages WHERE room=?').get(room).n; } finally { d.close(); } };
const messageExists = (id) => { const d = db(); try { return Boolean(d.prepare('SELECT 1 FROM messages WHERE room=? AND id=?').get(room, id)); } finally { d.close(); } };
const evidence = { schemaVersion: 1 };

const stamp = Date.now();
const a = makePackage('恢复测试A' + stamp);
const beforeA = planCount();
const okA = await importPackage(a);
assert.equal(okA.ok, true, JSON.stringify(okA));
const hashA = hashFor(a);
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
const hashB = hashFor(b);
assert.equal(journal(hashB).state, 'messages_committed');
const plansAfterLost = planCount();
const adopted = await importPackage(b);
assert.equal(adopted.ok, true, JSON.stringify(adopted));
assert.equal(adopted.taskId.startsWith('web-plan:' + room + ':'), true);
assert.equal('taskId' in lost, false);
assert.equal(planCount(), plansAfterLost);
const rowBDone = journal(hashB);
assert.equal(rowBDone.state, 'done');
assert.equal(adopted.taskId, 'web-plan:' + room + ':' + rowBDone.plan_id);
evidence.lostResponse = { noTaskIdInLostResponse: true, adoptedSamePlan: true, plans: plansAfterLost };

const c = makePackage('恢复测试C' + stamp);
const failed = await importPackage(c, { CINDY_HOST_IMPORT_FAIL_PLAN: '1', CINDY_HOST_IMPORT_FAIL_CLEANUP: '1' });
assert.equal(failed.errorCode, 'IMPORT_CLEANUP_FAILED', JSON.stringify(failed));
const hashC = hashFor(c);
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

const createGroup = async (name) => (await (await fetch(chatBase + '/v1/conversations', {
  method: 'POST', headers: { 'content-type': 'application/json', authorization: 'Bearer ' + account.token },
  body: JSON.stringify({ kind: 'group', operationId: 't16-group-' + name + '-' + stamp,
    name, participants: [bot] }) })).json());
const removeBot = async (targetRoom) => fetch(chatBase + '/v1/conversations/' + targetRoom + '/members', {
  method: 'POST', headers: { 'content-type': 'application/json', authorization: 'Bearer ' + account.token },
  body: JSON.stringify({ operationId: 't16-rm-' + targetRoom + '-' + stamp, actorId: bot, action: 'remove' }) });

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

// Fencing: a request frozen past its lease must not create a plan after another
// process has recovered and imported the same content.
const i = makePackage('恢复测试I' + stamp);
const frozen = startWorker(i, { CINDY_HOST_IMPORT_PAUSE_MS: '2500', CINDY_HOST_IMPORT_LEASE_MS: '200' });
await sleep(750);
const hashI = hashFor(i);
const rowI = journal(hashI);
assert.equal(rowI.state, 'messages_committed');
const frozenIds = JSON.parse(rowI.message_ids);
const takeover = await importPackage(i, { CINDY_HOST_IMPORT_STALE_MS: '0' });
assert.equal(takeover.ok, true, JSON.stringify(takeover));
const frozenDone = await frozen.done;
assert.equal(frozenDone.result.errorCode, 'IMPORT_FENCED', JSON.stringify(frozenDone));
assert.equal(frozenIds.every((id) => !messageExists(id)), true);
const rowIDone = journal(hashI);
assert.equal(rowIDone.state, 'done');
const plansForI = (() => { const x = db(); try {
  return x.prepare('SELECT count(*) AS n FROM group_plans WHERE room=? AND source=?').get(room, rowIDone.source_id).n;
} finally { x.close(); } })();
assert.equal(plansForI, 1);
evidence.fencing = { frozen: frozenDone.result, plans: plansForI, oldMessagesRemoved: true };

// Same content, a different explicitly authorized target room: no old-room task id
// may be returned; the new room gets its own task. A revoked old room must not leak.
const targetRoomB = (await createGroup('Cross target B ' + stamp)).id;
const g = makePackage('恢复测试G' + stamp);
const gA = await importPackage(g);
const gB = await importPackage(g, {}, targetRoomB);
assert.equal(gA.ok, true, JSON.stringify(gA));
assert.equal(gB.ok, true, JSON.stringify(gB));
assert.equal(gB.taskId.startsWith('web-plan:' + targetRoomB + ':'), true);
assert.notEqual(gB.taskId, gA.taskId);
const gBDup = await importPackage(g, {}, targetRoomB);
assert.equal(gBDup.ok, true, JSON.stringify(gBDup));
assert.equal(gBDup.taskId, gB.taskId);
const plansA = (() => { const x = db(); try {
  return x.prepare('SELECT count(*) AS n FROM group_plans WHERE room=? AND source=?')
    .get(room, journal(hashFor(g), room).source_id).n;
} finally { x.close(); } })();
const plansB = (() => { const x = db(); try {
  return x.prepare('SELECT count(*) AS n FROM group_plans WHERE room=? AND source=?')
    .get(targetRoomB, journal(hashFor(g), targetRoomB).source_id).n;
} finally { x.close(); } })();
assert.equal(plansA, 1);
assert.equal(plansB, 1);
evidence.crossTarget = { roomA: gA.taskId, roomB: gB.taskId, bothSeparate: true };

// The exact counterexample: old row in a room that later loses the bot; request for a
// new authorized room must create the new room's task, and retrying the revoked room
// must fail without returning or leaking the old room's task id.
const oldRoom = (await createGroup('Revoked old room ' + stamp)).id;
const newRoom = (await createGroup('Authorized new room ' + stamp)).id;
const h = makePackage('恢复测试H' + stamp);
const hOld = await importPackage(h, {}, oldRoom);
assert.equal(hOld.ok, true, JSON.stringify(hOld));
await removeBot(oldRoom);
const hNew = await importPackage(h, {}, newRoom);
assert.equal(hNew.ok, true, JSON.stringify(hNew));
assert.equal(hNew.taskId.startsWith('web-plan:' + newRoom + ':'), true);
assert.notEqual(hNew.taskId, hOld.taskId);
const hRevoked = await importPackage(h, {}, oldRoom);
assert.equal(hRevoked.ok, false, JSON.stringify(hRevoked));
assert.equal(hRevoked.errorCode, 'TARGET_REVOKED', JSON.stringify(hRevoked));
assert.equal('taskId' in hRevoked, false);
evidence.revokedOldRoom = { old: hOld.taskId, new: hNew.taskId, revokedError: hRevoked.errorCode };

// Revocation inside the plan await: the plan is legitimately created before the
// revocation; it must be preserved but its task id must not be returned. A lost plan
// response followed by a revocation behaves the same.
const duringRoom = (await createGroup('Revoke during plan ' + stamp)).id;
const j = makePackage('恢复测试J' + stamp);
const during = await runImport({ databasePath: dbFile, accountId: account.actorId,
  actorName, package: j, target: { room: duringRoom, botId: bot, name: 'during' },
  env: process.env,
  createPlan: async (body, planRoom) => {
    const plan = await createPlan(body, planRoom);
    await removeBot(planRoom);
    return plan;
  } });
assert.equal(during.ok, false, JSON.stringify(during));
assert.equal(during.errorCode, 'TARGET_REVOKED');
assert.equal('taskId' in during, false);
const duringPlans = (() => { const x = db(); try {
  return x.prepare('SELECT count(*) AS n FROM group_plans WHERE room=?').get(duringRoom).n;
} finally { x.close(); } })();
assert.equal(duringPlans >= 1, true);
assert.equal(journal(hashFor(j), duringRoom).state, 'done');
assert.equal((() => { const x = db(); try {
  return x.prepare('SELECT count(*) AS n FROM messages WHERE room=?').get(duringRoom).n;
} finally { x.close(); } })() >= 1, true);

const lateRoom = (await createGroup('Revoke late plan ' + stamp)).id;
const k = makePackage('恢复测试K' + stamp);
const late = await runImport({ databasePath: dbFile, accountId: account.actorId,
  actorName, package: k, target: { room: lateRoom, botId: bot, name: 'late' },
  env: process.env,
  createPlan: async (body, planRoom) => {
    await createPlan(body, planRoom);
    await removeBot(planRoom);
    throw new Error('simulated lost plan response');
  } });
assert.equal(late.ok, false, JSON.stringify(late));
assert.equal(late.errorCode, 'TARGET_REVOKED');
assert.equal('taskId' in late, false);
assert.equal((() => { const x = db(); try {
  return x.prepare('SELECT count(*) AS n FROM group_plans WHERE room=?').get(lateRoom).n;
} finally { x.close(); } })(), 1);
assert.equal(journal(hashFor(k), lateRoom).state, 'done');
evidence.revokeDuringPlan = { duringError: during.errorCode, lateError: late.errorCode,
  noTaskId: true, plansPreserved: true };

// Server-side plan source uniqueness (not a client fence) and source FK.
const serverRoom = (await createGroup('Server plan guard ' + stamp)).id;
let serverSource;
{ const x = db(); try {
  const now = new Date().toISOString();
  serverSource = crypto.randomUUID();
  x.prepare('INSERT INTO messages(room,id,seq,root,body) VALUES(?,?,?,NULL,?)').run(serverRoom,
    serverSource, 1, JSON.stringify({ author: { kind: 'human', name: actorName },
      authorId: account.actorId, content: [{ type: 'text', text: 'server source' }],
      createdAt: now, deleted: false, id: serverSource, mentions: [], reactions: [],
      replyCount: 0, revision: 1, seq: '1', threadRootId: null }));
} finally { x.close(); } }
const postPlan = (operationId) => fetch(chatBase + '/v1/conversations/' + serverRoom + '/plans', {
  method: 'POST', headers: { 'content-type': 'application/json', authorization: 'Bearer ' + account.token },
  body: JSON.stringify({ operationId, sourceMessageId: serverSource, organizerId: bot,
    request: 'server idempotency ' + stamp, steps: [{ botId: bot, task: 'one' }] }),
});
const planResponses = await Promise.all([postPlan('server-a-' + stamp), postPlan('server-b-' + stamp)]);
const okPlans = planResponses.filter((response) => response.ok).length;
assert.equal(okPlans, 1, planResponses.map((response) => response.status));
assert.equal((() => { const x = db(); try {
  return x.prepare('SELECT count(*) AS n FROM group_plans WHERE room=? AND source=?').get(serverRoom, serverSource).n;
} finally { x.close(); } })(), 1);
{ const x = new DatabaseSync(dbFile); try {
  x.exec('PRAGMA foreign_keys=ON');
  assert.throws(() => x.prepare('DELETE FROM messages WHERE id=?').run(serverSource), /FOREIGN KEY/);
  assert.equal(x.prepare('SELECT 1 FROM messages WHERE id=?').get(serverSource) != null, true);
} finally { x.close(); } }
evidence.serverPlanGuard = { onePlanForConcurrentRequests: true, sourceForeignKey: true };

// Old schema upgrade preserves rows and the new target-scoped uniqueness.
const oldSchemaFile = path.join(evidenceDir, 't18-old-schema-' + stamp + '.sqlite');
{ const x = new DatabaseSync(oldSchemaFile); try {
  x.exec(`CREATE TABLE web_task_imports (op_id TEXT PRIMARY KEY, account TEXT NOT NULL,
    target_room TEXT NOT NULL, content_hash TEXT NOT NULL, state TEXT NOT NULL,
    source_id TEXT, message_ids TEXT NOT NULL DEFAULT '[]', plan_id TEXT,
    created TEXT NOT NULL, updated TEXT NOT NULL, error TEXT,
    lease_until INTEGER NOT NULL DEFAULT 0, owner TEXT, UNIQUE(account, content_hash))`);
  const now = new Date().toISOString();
  x.prepare(`INSERT INTO web_task_imports
    (op_id,account,target_room,content_hash,state,created,updated,lease_until,owner)
    VALUES('imp-old','account-old','room-old','content-old','done',?,?,0,NULL)`).run(now, now);
  ensureImportSchema(x);
  assert.equal(x.prepare('SELECT count(*) AS n FROM web_task_imports').get().n, 1);
  const insert = x.prepare(`INSERT INTO web_task_imports
    (op_id,account,target_room,content_hash,state,created,updated,lease_until,owner)
    VALUES(?,?,?,?, 'done',?,?,0,NULL)`);
  insert.run('imp-new-room', 'account-old', 'room-new', 'content-old', now, now);
  assert.throws(() => insert.run('imp-same-room', 'account-old', 'room-old', 'content-old', now, now), /UNIQUE/);
  assert.equal(x.prepare('SELECT count(*) AS n FROM web_task_imports').get().n, 2);
} finally { x.close(); } }
evidence.oldSchemaMigration = { rowPreserved: true, targetScopedAfterUpgrade: true };

{ const x = db(); try {
  assert.equal(x.prepare('SELECT count(*) AS n FROM messages WHERE room=?').get(oldRoom).n >= 1, true);
  assert.equal(x.prepare('SELECT count(*) AS n FROM group_plans WHERE room=?').get(newRoom).n, 1);
} finally { x.close(); } }

// The journal key is account+target scoped: same content/op id can coexist across
// accounts and target rooms, while one account cannot duplicate the same target/content.
const schemaDbFile = path.join(evidenceDir, 't16-schema-' + stamp + '.sqlite');
{ const x = new DatabaseSync(schemaDbFile); try {
  ensureImportSchema(x);
  const insert = x.prepare(`INSERT INTO web_task_imports
    (op_id,account,target_room,content_hash,state,created,updated,lease_until,owner)
    VALUES(?,?,?,?,'done',?,?,0,NULL)`);
  const now = new Date().toISOString();
  insert.run('imp-a', 'account-1', 'room-1', 'content-1', now, now);
  insert.run('imp-a', 'account-2', 'room-1', 'content-1', now, now);
  insert.run('imp-b', 'account-1', 'room-2', 'content-1', now, now);
  assert.throws(() => insert.run('imp-c', 'account-1', 'room-1', 'content-1', now, now), /UNIQUE/);
  assert.equal(x.prepare('SELECT count(*) AS n FROM web_task_imports').get().n, 3);
} finally { x.close(); } }
evidence.accountTargetScopedKey = { sharedAcrossAccounts: true, sharedAcrossRooms: true, uniquePerTarget: true };

const out = { ...evidence, passed: true };
fs.writeFileSync(path.join(evidenceDir, 't16-import-recovery.json'), JSON.stringify(out, null, 2));
console.log('RECOVERY-EVIDENCE ' + JSON.stringify(out));
