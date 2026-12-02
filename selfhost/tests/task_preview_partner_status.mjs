import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { computePartnerExecutions, GRANT_QUERY_SQL, procStartTime } from '../../apps/host/src/selfhost-web-partner-status.mjs';

const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'task-preview-status-'));
const configPath = path.join(folder, 'runner.json');
const tokenPath = path.join(folder, 'partner.token');
fs.writeFileSync(configPath, '{"actor_id":"bot-a","model":"approved-model"}\n', { mode: 0o600 });
fs.writeFileSync(tokenPath, 'synthetic\n', { mode: 0o600 });
const child = spawn('/bin/sh', ['-c', 'sleep 60', 'runner', '--config', configPath, '--token-file', tokenPath], {
  stdio: 'ignore',
});
await new Promise((resolve) => setTimeout(resolve, 120));
const startTime = procStartTime(child.pid);
assert.ok(startTime, 'fake runner should have a start time');

const accountId = 'owner-account';
const actor = { id: 'bot-a', kind: 'bot', name: 'Partner A' };
const secondActor = { id: 'bot-b', kind: 'bot', name: 'Partner B' };
const projectId = 'project-1';
const model = 'approved-model';
const grant = {
  grantId: 'grant-1', projectId, botId: actor.id, active: true,
  expiresAt: Math.floor(Date.now() / 1000) + 3600, ownerAccountId: accountId,
  actorKind: 'bot', approved: true,
};
const link = {
  actorId: actor.id, ownerAccountId: accountId, projectId, partnerName: actor.name,
  runnerIndex: 2, model, grantId: grant.grantId, grantExpiresAt: grant.expiresAt,
  configPath,
};
const runner = {
  pid: child.pid, startTime, runnerIndex: 2, model, grantId: grant.grantId, configPath,
};
const nowSeconds = Math.floor(Date.now() / 1000);

function run({ links = [link], statuses = { runners: { [actor.id]: runner } }, grants = [grant],
              actors = [actor, secondActor], expectedProjectId = projectId,
              approvedModel = model } = {}) {
  return computePartnerExecutions({
    actors, links: { links }, statuses, accountId, expectedProjectId, approvedModel,
    profile: '/synthetic/profile', nowSeconds,
    queryGrant: (id) => {
      if (id === 'grant-error') throw new Error('db unavailable');
      return grants.find((item) => item.grantId === id) ?? null;
    },
  }).executions;
}

const checks = {};
const expect = (name, mutation, state, reason) => {
  const executions = run(mutation);
  const entry = executions[actor.id];
  assert.equal(entry.state, state, `${name}: ${JSON.stringify(entry)}`);
  if (reason) assert.equal(entry.reason, reason, `${name}: ${JSON.stringify(entry)}`);
  if (state !== 'runnable') assert.notEqual(entry.state, 'runnable', name);
  checks[name] = { state, reason: entry.reason ?? null };
};

expect('runnable', {}, 'runnable');
expect('no-link', { links: [] }, 'needs-config', 'operator-link-required');
expect('legacy-link', { links: [{ ...link, grantId: null, configPath: null }] },
  'needs-config', 'legacy-link-reconfirm');
expect('project-mismatch', { expectedProjectId: 'other-project' }, 'needs-config', 'project-mismatch');
expect('model-mismatch', { approvedModel: 'other-model' }, 'model-mismatch', 'approved-model-mismatch');
expect('grant-query-failure', { links: [{ ...link, grantId: 'grant-error' }] },
  'needs-config', 'grant-check-unavailable');
expect('grant-missing', { links: [{ ...link, grantId: 'grant-missing' }] },
  'needs-config', 'grant-missing');
expect('revoked', { grants: [{ ...grant, active: false }] }, 'revoked', 'grant-revoked');
expect('expired', { grants: [{ ...grant, expiresAt: nowSeconds - 1 }] }, 'expired', 'grant-expired');
expect('account-scope', { grants: [{ ...grant, ownerAccountId: 'other-account' }] },
  'needs-config', 'account-scope-mismatch');
expect('grant-bot', { grants: [{ ...grant, botId: 'other-bot' }] }, 'needs-config', 'grant-bot-mismatch');
expect('grant-unapproved', { grants: [{ ...grant, approved: false }] }, 'needs-config', 'grant-unapproved');
expect('no-process', { statuses: { runners: {} } }, 'runner-offline', 'process-not-running');
expect('wrong-start-time', { statuses: { runners: { [actor.id]: { ...runner, startTime: '0' } } } },
  'runner-offline', 'process-identity-unverified');
expect('wrong-cmdline', { links: [{ ...link, configPath: configPath + '.other' }] },
  'runner-offline', 'process-identity-unverified');
expect('record-mismatch', { statuses: { runners: { [actor.id]: { ...runner, model: 'other-model' } } } },
  'runner-offline', 'runner-record-mismatch');
expect('grant-index-mismatch', { statuses: { runners: { [actor.id]: { ...runner, runnerIndex: 3 } } } },
  'runner-offline', 'runner-record-mismatch');

const isolation = run();
assert.equal(isolation[secondActor.id].state, 'needs-config');
assert.equal(isolation[secondActor.id].reason, 'operator-link-required');
checks.secondAccount = { state: 'needs-config', reason: 'operator-link-required' };

child.kill('SIGKILL');
if (child.exitCode === null) await new Promise((resolve) => child.once('exit', resolve));
const dead = run();
assert.equal(dead[actor.id].state, 'runner-offline');
assert.equal(dead[actor.id].reason, 'process-not-running');
checks.deadProcess = { state: 'runner-offline', reason: 'process-not-running' };

// The exact read-only grant query used by the Host against a synthetic DB.
const db = new DatabaseSync(':memory:');
db.exec(`CREATE TABLE control_projects(id TEXT PRIMARY KEY, owner TEXT);
  CREATE TABLE actors(id TEXT PRIMARY KEY, kind TEXT);
  CREATE TABLE control_bots(project TEXT, bot TEXT, PRIMARY KEY(project,bot));
  CREATE TABLE runner_grants(id TEXT PRIMARY KEY, project TEXT, bot TEXT, token_hash TEXT, expires INTEGER);`);
db.exec("INSERT INTO control_projects VALUES('project-1','owner-account')");
db.exec("INSERT INTO actors VALUES('bot-a','bot')");
db.exec("INSERT INTO control_bots VALUES('project-1','bot-a')");
db.exec("INSERT INTO runner_grants VALUES('grant-1','project-1','bot-a','hash',9999999999)");
const sqlRow = db.prepare(GRANT_QUERY_SQL).get('grant-1');
assert.equal(sqlRow.grantId, 'grant-1');
assert.equal(sqlRow.projectId, 'project-1');
assert.equal(sqlRow.botId, 'bot-a');
assert.equal(sqlRow.ownerAccountId, 'owner-account');
assert.equal(sqlRow.actorKind, 'bot');
assert.equal(Boolean(sqlRow.active), true);
assert.equal(Boolean(sqlRow.approved), true);
checks.grantSql = { projectId: sqlRow.projectId, active: Boolean(sqlRow.active),
  approved: Boolean(sqlRow.approved) };

const evidence = { schemaVersion: 1, checks, passed: true };
fs.writeFileSync(path.join(folder, 'partner-status.json'), JSON.stringify(evidence, null, 2));
console.log('STATUS-EVIDENCE ' + JSON.stringify(evidence));
fs.rmSync(folder, { recursive: true, force: true });
