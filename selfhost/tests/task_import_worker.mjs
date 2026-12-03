// Worker for the cross-process import race test. Prints one JSON result.
import fs from 'node:fs';
import { DatabaseSync } from 'node:sqlite';
import { runImport } from '../../apps/host/src/selfhost-web-import.mjs';
const cfg = JSON.parse(fs.readFileSync(process.env.WORKER_CONFIG, 'utf8'));
const createPlan = async (body, planRoom = cfg.room) => {
  const res = await fetch(cfg.chatBase + '/v1/conversations/' + planRoom + '/plans', {
    method: 'POST', headers: { 'content-type': 'application/json', authorization: 'Bearer ' + cfg.token },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw Object.assign(new Error(await res.text()), { status: res.status });
  return res.json();
};
const result = await runImport({ databasePath: cfg.db, accountId: cfg.account,
  actorName: cfg.actorName, package: cfg.package,
  target: { room: cfg.room, botId: cfg.bot, name: 'worker' }, createPlan,
  env: { ...process.env, ...(cfg.env || {}) } });
console.log(JSON.stringify(result));
